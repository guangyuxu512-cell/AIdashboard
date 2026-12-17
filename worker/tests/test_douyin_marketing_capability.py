import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
from pydantic import SecretStr

from app.capability_host import CapabilityHost
from app.capability_runtime import _load_entry
from app.contracts import ExecutionStatus, LocalShopContext, WorkerTask


ENTRY = Path(__file__).resolve().parents[1] / 'capabilities/douyin_marketing/capability.py'
spec = importlib.util.spec_from_file_location('marketing_test', ENTRY)
capability = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capability)


def task(operation='add', **extra):
    values = {'activity_id': '456', 'discount_tenths': 45, 'product_ids': ['1002']} if operation == 'add' else {}
    return WorkerTask(task_id=uuid4(), skill_id=capability.SKILL_ID,
        input={'correlation_id': str(uuid4()), 'operation': operation, **values, **extra},
        lease_until=datetime.now(UTC) + timedelta(seconds=180), result_delivery='operations_direct',
        direct_attempt=1, local_shops=[LocalShopContext(local_shop_id='local-a', platform='douyin', platform_shop_id='123')])


def activity():
    return {'activity_id': '456', 'activity_type': 2, 'activity_name': '测试折扣', 'start_time': 1,
            'end_time': 2000000000, 'discount_type': 1, 'enable_use_coupon': True,
            'discounts': [{'condition_type': 1, 'condition_value': 1, 'discount_type': 1, 'discount': '45'}],
            'activity_products': [{'product_id': '1001', 'activity_skus': None, 'name': '原商品'}]}


class Host:
    def __init__(self):
        self.current = activity()
        self.calls = []
        self.warning = False
        self.conflict = False
        self.changed = False
        self.timeout = False
        self.remove_existing = False

    async def read_session(self, local, platform):
        assert (local, platform) == ('local-a', '123')
        return object()

    async def verify_marketing_identity(self, _session, platform):
        return platform == '123'

    async def marketing_request(self, _session, operation, data):
        self.calls.append((operation, deepcopy(data)))
        if operation == 'list':
            summary = {key: value for key, value in self.current.items() if key != 'activity_products'}
            summary['activity_status'] = 1
            return 200, {'code': 0, 'data': {'data': [summary], 'total': 1, 'page': 1, 'size': 20}}
        if operation == 'detail':
            result = deepcopy(self.current)
            if self.changed and sum(1 for op, _ in self.calls if op == 'detail') > 1:
                result['activity_name'] = '活动已被修改'
            return 200, {'code': 0, 'data': {'full_discount_activity': result}}
        if operation == 'product':
            return 200, {'code': 0, 'data': {'data': [{'product_id': data['product_id'], 'allow': not self.conflict,
                'in_campaign': self.conflict, 'name': '新增商品', 'img': 'https://example.test/x'}]}}
        if operation == 'check':
            return 200, {'code': 0, 'data': {'price_warning': {'message': 'review'} if self.warning else None}}
        if operation == 'update':
            if self.timeout:
                raise RuntimeError('MARKETING_RESULT_UNKNOWN')
            self.current = deepcopy(data['full_discount_activity'])
            if self.remove_existing:
                self.current['activity_products'] = self.current['activity_products'][1:]
            return 200, {'code': 0, 'data': {}}
        raise AssertionError('unexpected endpoint')


def execute(host, value=None):
    return asyncio.run(capability.execute(host, value or task()))


def test_list_preserves_pagination_and_reports_unknown_product_count():
    host = Host()
    result = execute(host, task('list'))
    assert result.status == ExecutionStatus.SUCCESS
    data = result.result['data']
    assert data['total'] == 1 and data['page'] == 1 and data['page_size'] == 20
    assert data['items'][0]['discount_tenths'] == 45 and data['items'][0]['product_count'] is None
    assert [op for op, _ in host.calls] == ['list']


def test_add_preserves_original_product_and_only_updates_once():
    host = Host()
    result = execute(host)
    assert result.status == ExecutionStatus.SUCCESS
    data = result.result['data']
    assert (data['before_count'], data['after_count'], data['added_product_ids']) == (1, 2, ['1002'])
    assert data['preserved_originals'] and set(p['product_id'] for p in host.current['activity_products']) == {'1001', '1002'}
    assert [op for op, _ in host.calls].count('update') == 1


def test_existing_product_is_idempotent_without_a_platform_write():
    host = Host()
    result = execute(host, task(product_ids=['1001']))
    assert result.status == ExecutionStatus.SUCCESS and result.result['data']['already_product_ids'] == ['1001']
    assert [op for op, _ in host.calls] == ['detail']


def test_conflicting_activity_and_preflight_warning_never_update():
    for attr, code in [('conflict', 'PRODUCT_INELIGIBLE'), ('warning', 'PREFLIGHT_REJECTED'),
                       ('changed', 'ACTIVITY_CHANGED')]:
        host = Host()
        setattr(host, attr, True)
        assert execute(host).error_code == code
        assert 'update' not in [op for op, _ in host.calls]


def test_unknown_write_and_missing_original_never_claim_success_or_retry():
    for attr in ('timeout', 'remove_existing'):
        host = Host()
        setattr(host, attr, True)
        result = execute(host)
        assert result.status == ExecutionStatus.FAILED and result.error_code == 'MARKETING_RESULT_UNKNOWN'
        assert [op for op, _ in host.calls].count('update') == 1


def test_invalid_discount_and_duplicate_ids_are_rejected_before_session_access():
    for value in (task(discount_tenths=46), task(product_ids=['1002', '1002'])):
        host = Host()
        result = execute(host, value)
        assert result.status == ExecutionStatus.FAILED and 'update' not in [op for op, _ in host.calls]


def test_signed_entry_uses_existing_transport_and_returns_no_credentials():
    current = activity()
    current['activity_products'][0]['product_id'] = '3857148253653041001'
    candidate = '3857148253653041002'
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
        if path.endswith('/get_full_discount_activity'):
            return httpx.Response(200, json={'code': 0, 'data': {'full_discount_activity': deepcopy(current)}})
        if path.endswith('/query_product'):
            return httpx.Response(200, json={'code': 0, 'data': {'data': [
                {'product_id': int(candidate), 'allow': True, 'in_campaign': 0, 'name': '新商品'}]}})
        if path.endswith('/check_full_discount_activity'):
            return httpx.Response(200, json={'code': 0, 'data': {'price_warning': None}})
        if path.endswith('/update_full_discount_activity'):
            current.clear()
            current.update(json.loads(request.content)['full_discount_activity'])
            return httpx.Response(200, json={'code': 0, 'data': {}})
        raise AssertionError('unexpected platform route')
    host = CapabilityHost(uuid4(), Signer(), Bridge(), transport=httpx.MockTransport(platform))
    entry = _load_entry(capability.SKILL_ID, ENTRY.read_bytes())
    result = asyncio.run(entry.execute(host, task(product_ids=[candidate])))
    assert result.status == ExecutionStatus.SUCCESS and result.result['data']['added_product_ids'] == [candidate]
    posts = [request for request in requests if request.method == 'POST']
    assert len(posts) == 2 and sum(request.url.path.endswith('/update_full_discount_activity') for request in posts) == 1
    assert all(any(body == request.content for _query, body in signed) for request in posts)
    serialized = json.dumps(result.model_dump(mode='json'), ensure_ascii=False)
    assert all(value not in serialized for value in ('synthetic-session', 'synthetic-fingerprint', 'synthetic-signature'))


def test_full_discount_reboot_verifies_rule_and_target_without_writes():
    host = Host()
    params = task('verify', activity_id='456', check_operation='add', product_ids=['1001'], discount_tenths=45)
    assert execute(host, params).result['data']['product_ids'] == ['1001']
    host.current['discounts'][0]['discount'] = 46
    assert execute(host, params).error_code == 'ACTIVITY_MISMATCH'
    assert [call[0] for call in host.calls] == ['detail', 'detail']
    assert execute(host, task(check_operation='add')).error_code == 'MARKETING_VALIDATION_FAILED'
    assert len(host.calls) == 2


def test_lost_original_is_still_blocked_when_requested_product_is_present(monkeypatch):
    host = Host()
    original = deepcopy(host.current['activity_products'][0])
    host.remove_existing = True
    monkeypatch.setattr(capability, '_RETRY_DELAYS', ())
    failure = execute(host)
    assert failure.error_code == 'MARKETING_RESULT_UNKNOWN'
    digest = failure.error_message.split('[v1:')[1].rstrip(']')
    check = task('verify', check_operation='add', activity_id='456', discount_tenths=45,
                 product_ids=['1002'], preserved_sha256=digest)
    assert execute(host, check).error_code == 'ACTIVITY_MISMATCH'
    host.current['activity_products'].append(original)
    assert execute(host, check).result['data']['preserved_sha256'] == digest
    assert [op for op, _ in host.calls].count('update') == 1
