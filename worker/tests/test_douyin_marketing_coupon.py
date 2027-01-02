"""Run the signed entry with simulated platform replies, including lost commits."""
import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from app.capability_runtime import _load_entry
from app.contracts import LocalShopContext, WorkerTask
from app.douyin_marketing_transport import exchange

ENTRY = Path(__file__).resolve().parents[1] / 'capabilities/douyin_marketing/capability.py'
skill = _load_entry('douyin.marketing', ENTRY.read_bytes())
TERMS = dict(name='测试', kind='threshold', thresholdFen=9900, creditFen=100, claimStart=100, claimEnd=200,
             useStart=120, useEnd=300, totalAmount=6, maxApplyTimes=1)
KEY = '1234567890123456789'


class Platform:
    def __init__(self):
        self.writes = []
        self.rules = {}
        self.ids = []
        self.shop = '123'
        self.lose = self.drop = self.refuse = self.warning = self.mutate = False

    async def read_session(self, local, shop):
        return shop

    async def verify_marketing_identity(self, session, shop):
        return session == shop == '123'

    async def marketing_request(self, session, op, payload):
        data = {}
        if op == 'coupon_list':
            items = [dict(self.rules, coupon_meta_id=KEY, status=3, goods_count=0),
                     dict(self.rules, coupon_meta_id='7', status=3, support_type=5)]
            return 200, dict(code=0, data=items, total=len(items))
        if op == 'coupon_detail':
            assert payload == {'coupon_meta_id': KEY}
            data = dict(self.rules, shop_id=self.shop, coupon_meta_id=KEY, status=3,
                        renew_result=dict(renew_switch_on=self.rules['renew_switch_on']),
                        goods=[{'product_id': pid} for pid in self.ids], use_channel_products=False)
        if op == 'coupon_available':
            data = [dict(product_id=payload['product_id'], allow=True, channel_type=0, channel_id='0')]
        if op == 'coupon_validate':
            data = {'activity_check_info': None}
        if op == 'coupon_check':
            data = {'price_warning': [1] if self.warning else None}
        if op in ('coupon_append', 'coupon_create'):
            self.writes.append(deepcopy(payload))
            if self.refuse:
                return 200, {'code': 520200021}
            if op == 'coupon_append':
                assert payload['action'] == 3 and payload['coupon_meta_id'] == KEY
            else:
                assert 'action' not in payload
            self.rules = dict(payload)
            self.ids = ([] if self.drop else self.ids) + payload['goods']
            if self.mutate:
                self.rules['expire_time'] += 1
            if self.lose:
                raise OSError('lost reply')
            data = {'coupon_meta_id': KEY}
        return 200, dict(code=0, data=data)


def run(host, operation, **kw):
    payload = dict(correlation_id=str(uuid4()), operation=operation, promotion_type='product_coupon', **kw)
    task = WorkerTask(task_id=uuid4(), skill_id=skill.SKILL_ID, input=payload, direct_attempt=1,
                      lease_until=datetime.now(UTC) + timedelta(seconds=180), result_delivery='operations_direct',
                      local_shops=[LocalShopContext(local_shop_id='local-a', platform='douyin', platform_shop_id='123')])
    return asyncio.run(skill.execute(host, task))


@pytest.mark.parametrize('kind,code,terms', [
    ('discount', 41, dict(discountTenths=95)), ('threshold', 43, dict(thresholdFen=9900, creditFen=100)),
    ('instant', 42, dict(creditFen=200))])
def test_create_read_append_and_reuse(kind, code, terms):
    host = Platform()
    rule = dict(TERMS, thresholdFen=None, creditFen=None, kind=kind)
    rule.update(terms)
    first = run(host, 'create', coupon=rule, product_ids=['10'])
    assert first.result['data']['activity_id'] == KEY
    assert host.writes[0]['favoured_type'] == code
    assert len(run(host, 'list').result['data']['items']) == 1
    host.ids += [str(100 + i) for i in range(59)]
    detail = run(host, 'list', activity_id=KEY).result['data']
    assert detail['total'] == 60 and len(detail['items']) == 20
    host.lose = True
    result = run(host, 'add', activity_id=KEY, product_ids=['10', '11', '12'])
    assert result.result['data']['after_count'] == 62
    assert host.writes[-1]['goods'] == ['11', '12']
    assert run(host, 'add', activity_id=KEY, product_ids=['11']).result['data']['added_product_ids'] == []
    assert len(host.writes) == 2


@pytest.mark.parametrize('issue', ['drop', 'mutate', 'shop', 'warning', 'refuse'])
def test_readback_is_required_and_submissions_are_not_retried(issue, monkeypatch):
    monkeypatch.setattr(skill, '_RETRY_DELAYS', ())
    host = Platform()
    run(host, 'create', coupon=TERMS, product_ids=['10'])
    setattr(host, issue, '333' if issue == 'shop' else True)
    result = run(host, 'add', activity_id=KEY, product_ids=['11'])
    assert len(host.writes) == (1 if issue in ('shop', 'warning') else 2)
    if issue in ('drop', 'mutate'):
        assert result.error_code == 'MARKETING_RESULT_UNKNOWN'
        digest = result.error_message.split('[v1:')[1][:64]
        assert run(host, 'verify', check_operation='add', preserved_sha256=digest,
                   activity_id=KEY, product_ids=['11']).error_code == 'ACTIVITY_MISMATCH'
    else:
        assert result.error_code == ('SHOP_MISMATCH' if issue == 'shop' else 'PREFLIGHT_REJECTED')


def test_lost_create_and_zero_writes_on_invalid_parameters():
    host = Platform()
    host.lose = True
    assert run(host, 'create', coupon=TERMS, product_ids=['10']).error_code == 'MARKETING_RESULT_UNKNOWN'
    assert run(host, 'create', coupon=dict(TERMS, discountTenths=50),
               product_ids=['10']).error_code == 'MARKETING_VALIDATION_FAILED'
    assert run(host, 'remove', activity_id=KEY, product_ids=['10']).error_code == 'MARKETING_VALIDATION_FAILED'
    assert len(host.writes) == 1


def test_no_cancel_or_arbitrary_paths():
    for operation, data in [('coupon_detail', {'coupon_meta_id': '1/../../foo'}),
                            ('coupon_append', {'coupon_meta_id': KEY, 'action': 2})]:
        with pytest.raises(ValueError):
            asyncio.run(exchange(None, None, operation, data))
