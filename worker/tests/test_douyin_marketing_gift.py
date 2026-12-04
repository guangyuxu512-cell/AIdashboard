import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import httpx
from pydantic import SecretStr

from app.capability_host import CapabilityHost
from app.capability_runtime import _load_entry
from app.contracts import ExecutionStatus, LocalShopContext, WorkerTask


ENTRY = Path(__file__).resolve().parents[1] / 'capabilities/douyin_marketing/capability.py'
spec = importlib.util.spec_from_file_location('gift_marketing_test', ENTRY)
capability = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capability)


def task(operation='add', **values):
    defaults = {'activity_id': '456', 'gift_products': [{'product_id': '1002', 'amount_yuan': 2}]} if operation == 'add' else {}
    return WorkerTask(task_id=uuid4(), skill_id=capability.SKILL_ID,
        input={'correlation_id': str(uuid4()), 'operation': operation, 'promotion_type': 'newcomer_gift', **defaults, **values},
        lease_until=datetime.now(UTC) + timedelta(seconds=180), result_delivery='operations_direct', direct_attempt=1,
        local_shops=[LocalShopContext(local_shop_id='local-a', platform='douyin', platform_shop_id='123')])


class Host:
    def __init__(self):
        self.current = {'basic_rule': {'activity_id': '777', 'activity_name': '新人礼金',
            'activity_start_time': 1, 'activity_end_time': 2000000000, 'deduction_discount_type': 0,
            'renew_switch_on': True}, 'participate_type': 1, 'apply_products': [
                {'product_id': '1001', 'product_name': '原商品', 'img_url': 'https://example.test/1',
                 'allowance_info': {'coupon_value': 100, 'coupon_count': 0}},
                {'product_id': '1002', 'product_name': '原商品二', 'allowance_info': {'coupon_value': 100, 'coupon_count': 0}}]}
        self.calls = []
        self.warning = False
        self.conflict = False
        self.changed = False
        self.timeout = False
        self.corrupt = False
        self.incomplete = False
        self.mutate_after_write = None

    async def read_session(self, local, platform):
        assert (local, platform) == ('local-a', '123')
        return object()

    async def verify_marketing_identity(self, _session, platform):
        return platform == '123'

    async def marketing_request(self, _session, operation, data):
        self.calls.append((operation, deepcopy(data)))
        if operation in {'gift_record', 'gift_list'}:
            return 200, {'code': 0, 'data': {'total': 1, 'records': [{'apply_id': '456',
                'apply_name': '新人礼金', 'activity_start_time': 1, 'activity_end_time': 2000000000,
                'status': 3, 'product_num': len(self.current['apply_products']) + int(self.incomplete)}]}}
        if operation == 'gift_detail':
            result = deepcopy(self.current)
            if self.changed and sum(op == 'gift_detail' for op, _ in self.calls) > 1:
                result['basic_rule']['activity_name'] = '并发修改'
            return 200, {'code': 0, 'data': result}
        if operation == 'gift_product':
            return 200, {'code': 0, 'data': {'products': [{'product_id': data['product_id'],
                'product_name': '新商品', 'img_url': 'https://example.test/2', 'status': not self.conflict}]}}
        if operation == 'gift_check':
            return 200, {'code': 0, 'data': {'price_warning': {'reason': 'review'} if self.warning else None}}
        if operation == 'gift_update':
            if self.timeout:
                raise RuntimeError('MARKETING_RESULT_UNKNOWN')
            old = {str(row['product_id']): row for row in self.current['apply_products']}
            items = []
            for value in data['product_deductions']:
                item = deepcopy(old.get(str(value['product_id']), {'product_id': value['product_id'],
                    'product_name': value.get('name', ''), 'allowance_info': {'coupon_count': 0}}))
                item['allowance_info']['coupon_value'] = value['shop_deduction_credit']
                items.append(item)
            self.current['apply_products'] = items[1:] if self.corrupt else items
            if self.mutate_after_write == 'shop_deduction':
                self.current['shop_deduction'] = 999
            if self.mutate_after_write == 'full_shop_black_products':
                self.current['full_shop_black_products'] = []
            return 200, {'code': 0, 'data': {}}
        raise AssertionError('unexpected endpoint')


def execute(host, value=None):
    return asyncio.run(capability.execute(host, value or task()))


def test_gift_list_and_detail_return_real_ids_and_amounts():
    host = Host()
    listed = execute(host, task('list'))
    assert listed.status == ExecutionStatus.SUCCESS
    assert listed.result['data']['items'][0]['activity_id'] == '456'
    detail = execute(host, task('list', activity_id='456'))
    assert detail.status == ExecutionStatus.SUCCESS
    assert detail.result['data']['items'][0] == {'product_id': '1001', 'amount_yuan': 1, 'amount_fen': 100}


def test_gift_detail_returns_bounded_page_for_large_activities():
    host = Host()
    host.current['apply_products'] = [
        {'product_id': str(1000 + index), 'allowance_info': {'coupon_value': 100, 'coupon_count': 0}}
        for index in range(105)
    ]
    result = execute(host, task('list', activity_id='456', page=2, page_size=50))
    assert result.status == ExecutionStatus.SUCCESS
    data = result.result['data']
    assert (data['page'], data['page_size'], data['total'], len(data['items'])) == (2, 50, 105, 50)
    assert data['items'][0]['product_id'] == '1050'
    assert data['items'][-1]['product_id'] == '1099'


def test_add_and_change_amount_keep_other_products_and_send_one_write():
    host = Host()
    value = task(gift_products=[{'product_id': '1002', 'amount_yuan': 2},
                                {'product_id': '1003', 'amount_yuan': 5}])
    result = execute(host, value)
    assert result.status == ExecutionStatus.SUCCESS
    data = result.result['data']
    assert data['updated_product_ids'] == ['1002'] and data['added_product_ids'] == ['1003']
    assert data['preserved_originals'] and (data['before_count'], data['after_count']) == (2, 3)
    saved = {row['product_id']: row['allowance_info']['coupon_value'] for row in host.current['apply_products']}
    assert saved == {'1001': 100, '1002': 200, '1003': 500}
    assert [op for op, _ in host.calls].count('gift_update') == 1


def test_same_gift_amount_is_a_read_only_success():
    host = Host()
    result = execute(host, task(gift_products=[{'product_id': '1001', 'amount_yuan': 1}]))
    assert result.status == ExecutionStatus.SUCCESS and result.result['data']['already_product_ids'] == ['1001']
    assert 'gift_update' not in [op for op, _ in host.calls]


@pytest.mark.parametrize('value', [1.1, 2.0, '2', True, 0, -1])
def test_only_positive_integer_yuan_is_accepted(value):
    host = Host()
    result = execute(host, task(gift_products=[{'product_id': '1002', 'amount_yuan': value}]))
    assert result.error_code == 'MARKETING_VALIDATION_FAILED' and not host.calls


def test_gift_duplicate_and_incomplete_list_are_rejected():
    host = Host()
    result = execute(host, task(gift_products=[{'product_id': '1002', 'amount_yuan': 1},
                                               {'product_id': '1002', 'amount_yuan': 2}]))
    assert result.error_code == 'MARKETING_VALIDATION_FAILED' and not host.calls
    host = Host()
    host.incomplete = True
    assert execute(host).error_code == 'ACTIVITY_MISMATCH'
    assert 'gift_update' not in [op for op, _ in host.calls]


def test_gift_conflict_warning_and_concurrent_change_never_write():
    for attr, value, code in [('conflict', task(gift_products=[{'product_id': '1003', 'amount_yuan': 2}]), 'PRODUCT_INELIGIBLE'),
                              ('warning', task(), 'PREFLIGHT_REJECTED'), ('changed', task(), 'ACTIVITY_CHANGED')]:
        host = Host()
        setattr(host, attr, True)
        assert execute(host, value).error_code == code
        assert 'gift_update' not in [op for op, _ in host.calls]


def test_gift_unknown_write_or_lost_original_never_retries_or_claims_success():
    for attr in ('timeout', 'corrupt'):
        host = Host()
        setattr(host, attr, True)
        result = execute(host)
        assert result.error_code == 'MARKETING_RESULT_UNKNOWN'
        assert [op for op, _ in host.calls].count('gift_update') == 1


@pytest.mark.parametrize('field,original', [
    ('shop_deduction', 100),
    ('full_shop_black_products', [{'product_id': '9001'}]),
])
def test_changed_activity_controls_after_write_are_unknown(field, original):
    host = Host()
    host.current[field] = deepcopy(original)
    host.mutate_after_write = field
    result = execute(host)
    assert result.error_code == 'MARKETING_RESULT_UNKNOWN'
    assert [op for op, _ in host.calls].count('gift_update') == 1


def test_invalid_excluded_products_fail_before_write():
    for value in ({'product_id': '9001'}, [{'product_id': 'invalid'}], ['9001', '9001']):
        host = Host()
        host.current['full_shop_black_products'] = value
        result = execute(host)
        assert result.error_code == 'PLATFORM_READ_FAILED'
        assert 'gift_update' not in [op for op, _ in host.calls]


def test_signed_gift_entry_uses_real_host_and_returns_no_credentials():
    state = Host().current
    requests, signed = [], []
    class Bridge:
        async def read_session(self, _local, _platform):
            return SimpleNamespace(user_agent='synthetic-agent', cookies=[
                SimpleNamespace(name='sessionid', value=SecretStr('synthetic-session'), domain='.jinritemai.com', path='/'),
                SimpleNamespace(name='s_v_web_id', value=SecretStr('synthetic-fingerprint'), domain='.jinritemai.com', path='/')])
    class Signer:
        async def sign_raw(self, query, _agent, **kwargs):
            signed.append((query, kwargs['body']))
            return 'synthetic-signature'
    def platform(request):
        requests.append(request)
        path = request.url.path
        if path == '/common/index/index':
            return httpx.Response(200, json={'code': 0, 'data': {'id': 123}})
        if path.endswith('/list_record'):
            return httpx.Response(200, json={'code': 0, 'data': {'records': [{'apply_id': '456',
                'product_num': len(state['apply_products'])}], 'total': 1}})
        if path.endswith('/get_record_detail'):
            return httpx.Response(200, json={'code': 0, 'data': deepcopy(state)})
        if path.endswith('/check_deduction_create'):
            return httpx.Response(200, json={'code': 0, 'data': {'price_warning': None}})
        if path.endswith('/edit_apply'):
            updates = json.loads(request.content)['product_deductions']
            values = {str(item['product_id']): item['shop_deduction_credit'] for item in updates}
            for row in state['apply_products']:
                row['allowance_info']['coupon_value'] = values[str(row['product_id'])]
            return httpx.Response(200, json={'code': 0, 'data': {}})
        raise AssertionError('unexpected platform route')
    host = CapabilityHost(uuid4(), Signer(), Bridge(), transport=httpx.MockTransport(platform))
    entry = _load_entry(capability.SKILL_ID, ENTRY.read_bytes())
    result = asyncio.run(entry.execute(host, task()))
    assert result.status == ExecutionStatus.SUCCESS and result.result['data']['updated_product_ids'] == ['1002']
    writes = [request for request in requests if request.method == 'POST']
    assert len(writes) == 2 and sum(r.url.path.endswith('/edit_apply') for r in writes) == 1
    assert all(any(body == request.content for _query, body in signed) for request in writes)
    serialized = json.dumps(result.model_dump(mode='json'), ensure_ascii=False)
    assert all(secret not in serialized for secret in ('synthetic-session', 'synthetic-fingerprint', 'synthetic-signature'))
