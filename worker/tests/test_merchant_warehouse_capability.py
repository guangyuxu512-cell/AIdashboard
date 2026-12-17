import asyncio
from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
from pydantic import SecretStr
import pytest

from app.capability_host import CapabilityHost
from app.contracts import ExecutionStatus, LocalShopContext, WorkerTask


ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / 'capabilities/douyin_merchant_products/capability.py'
spec = importlib.util.spec_from_file_location('merchant_warehouse_test', ENTRY)
capability = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capability)

PID = '3857131281888445699'


def task(operation, **changes):
    return WorkerTask(task_id=uuid4(), skill_id=capability.SKILL_ID,
        input={'correlation_id': str(uuid4()), 'operation': operation,
               'product_id': PID, 'poll_interval_seconds': 0, **changes},
        lease_until=datetime.now(UTC) + timedelta(seconds=60),
        result_delivery='operations_direct', direct_attempt=1,
        local_shops=[LocalShopContext(local_shop_id='local-a', platform='douyin',
                                      platform_shop_id='10125689')])


class Bridge:
    async def read_session(self, local_id, platform_id):
        assert (local_id, platform_id) == ('local-a', '10125689')
        return SimpleNamespace(user_agent='synthetic-agent', cookies=[
            SimpleNamespace(name='sessionid', value=SecretStr('synthetic-cookie'),
                            domain='.jinritemai.com', path='/'),
            SimpleNamespace(name='s_v_web_id', value=SecretStr('synthetic-fingerprint'),
                            domain='.jinritemai.com', path='/'),
        ])


class Signer:
    def __init__(self):
        self.calls = []

    async def sign_raw(self, query, user_agent, **kwargs):
        self.calls.append((query, user_agent, kwargs))
        return 'synthetic-signature'


class Platform:
    """Stateful fake warehouse: status 1=offline, 0=on sale, audit pending flag."""

    def __init__(self, status=1):
        self.status = status
        self.audit = 0
        self.unpass = 0
        self.requests = []
        self.fail = {}          # path suffix -> (http_status, payload)
        self.raise_on = {}      # path suffix -> exception factory, applied after commit hook
        self.on_launch = None   # callable(platform) run when launchProduct arrives
        self.on_offline = None
        self.audit_polls_left = 0  # list polls to stay in audit before going on sale
        self.offline_sticks = True

    def counts(self):
        return {'audit': self.audit, 'draft': 1, 'forbidden': 0,
                'onsale': 741 + (1 if self.status == 0 else 0),
                'sell_out_new': 0, 'unpass': self.unpass, 'unpass_new': 0}

    def row(self):
        ops = [{'key': key} for key in
               (['edit', 'online', 'delete'] if self.status == 1 else ['edit'])]
        return {'product_id': int(PID), 'shop_id': 10125689, 'status': self.status,
                'tab': '已下架' if self.status == 1 else '售卖中', 'operations': ops}

    def handler(self, request):
        self.requests.append(request)
        path = request.url.path.rsplit('/', 1)[-1]
        if path in self.fail:
            status, payload = self.fail[path]
            return httpx.Response(status, json=payload)
        if path == 'list':
            tab = parse_qs(request.url.query.decode())['tab'][0]
            if self.audit and self.audit_polls_left == 0 and tab == 'all':
                self.audit, self.status = 0, 0
            elif self.audit and tab == 'all':
                self.audit_polls_left -= 1
            rows = [self.row()] if tab == 'all' or (tab == 'offline') == (self.status == 1) else []
            return httpx.Response(200, json={'code': 0, 'total': len(rows), 'data': rows})
        if path == 'aggsProductCount':
            return httpx.Response(200, json={'code': 0, 'data': self.counts()})
        if path == 'canOnline':
            return httpx.Response(200, json={'code': 0, 'data': {}})
        if path == 'launchProduct':
            if self.on_launch:
                self.on_launch(self)
            else:
                self.audit = 1
            if path in self.raise_on:
                raise self.raise_on[path]()
            return httpx.Response(200, json={'code': 0, 'data': True})
        if path == 'product_guide':
            return httpx.Response(200, json={'code': 0, 'data': {'offline_guide': {}}})
        if path == 'batchOffline':
            if self.on_offline:
                self.on_offline(self)
            elif self.offline_sticks:
                self.status = 1
            if path in self.raise_on:
                raise self.raise_on[path]()
            return httpx.Response(200, json={'code': 0, 'data': [
                {'product_id': PID, 'code': 0, 'msg': 'success'}]})
        raise AssertionError(f'unexpected path {path}')

    def paths(self):
        return [request.url.path.rsplit('/', 1)[-1] for request in self.requests]


def run(platform, operation, **changes):
    signer = Signer()
    host = CapabilityHost(uuid4(), signer, Bridge(),
                          transport=httpx.MockTransport(platform.handler))
    result = asyncio.run(capability.execute(host, task(operation, **changes)))
    return result, signer


def test_online_success_polls_audit_to_onsale_with_probe_request_shapes():
    platform = Platform(status=1)
    platform.audit_polls_left = 1
    result, signer = run(platform, 'online')
    assert result.status == ExecutionStatus.SUCCESS
    # Strict Operations receipt: exactly five top-level fields, four in data.
    assert set(result.result) == {'kind', 'operation', 'platform_shop_id', 'product_id', 'data'}
    assert result.result['kind'] == 'douyin.merchant_products'
    assert result.result['operation'] == 'online'
    assert result.result['platform_shop_id'] == '10125689'
    assert result.result['product_id'] == PID
    assert result.result['data'] == {'product_id': PID, 'outcome': 'applied',
                                     'before_status': 1, 'after_status': 0}
    assert platform.paths().count('launchProduct') == 1
    bodies = {request.url.path.rsplit('/', 1)[-1]: json.loads(request.content)
              for request in platform.requests if request.method == 'POST'}
    operation_id = bodies['launchProduct']['operation_id']
    assert operation_id.startswith('single_online_')
    assert bodies['canOnline'] == {'product_ids': [PID], 'channel_type': '10',
                                   'operation_id': operation_id}
    assert bodies['launchProduct'] == {'product_id': PID, 'overwrite_pay_type': False,
                                       'channel_type': '10',
                                       'operation_id': operation_id}
    for request in platform.requests:
        query = parse_qs(request.url.query.decode(), keep_blank_values=True)
        assert query['_bid'] == ['ffa_goods'] and query['appid'] == ['1']
        assert query['verifyFp'] == ['synthetic-fingerprint']
        assert '__token' not in query and '_lid' not in query
        assert request.headers['referer'] == 'https://fxg.jinritemai.com/ffa/g/list'
        assert request.headers['x-tt-from-appid'] == 'ffa-goods'
    assert all(call[2]['aid'] == 4272 and call[2]['page_id'] == 6241 for call in signer.calls)
    assert 'synthetic-cookie' not in json.dumps(result.result)


def test_offline_success_with_form_body_and_product_readback():
    platform = Platform(status=0)
    result, _signer = run(platform, 'offline')
    assert result.status == ExecutionStatus.SUCCESS
    assert set(result.result) == {'kind', 'operation', 'platform_shop_id', 'product_id', 'data'}
    assert result.result['operation'] == 'offline' and result.result['product_id'] == PID
    assert result.result['data'] == {'product_id': PID, 'outcome': 'applied',
                                     'before_status': 0, 'after_status': 1}
    offline = next(r for r in platform.requests if r.url.path.endswith('batchOffline'))
    assert offline.headers['content-type'] == 'application/x-www-form-urlencoded'
    form = parse_qs(offline.content.decode())
    assert form['product_ids[]'] == [PID] and form['channel_type'] == ['10']
    assert form['operation_id'][0].startswith('single_offline_')
    guide = next(r for r in platform.requests if r.url.path.endswith('product_guide'))
    assert json.loads(guide.content) == {'main_product_ids': [PID]}
    assert platform.paths()[-2:] == ['batchOffline', 'list']


@pytest.mark.parametrize(('operation', 'status'), [('online', 0), ('offline', 1)])
def test_already_in_target_state_is_idempotent_success_without_write(operation, status):
    platform = Platform(status=status)
    result, _signer = run(platform, operation)
    assert result.status == ExecutionStatus.SUCCESS
    assert result.result['data'] == {'product_id': PID, 'outcome': 'already',
                                     'before_status': status, 'after_status': status}
    assert not {'canOnline', 'launchProduct', 'product_guide', 'batchOffline'} & set(platform.paths())


def test_online_without_online_operation_is_state_mismatch():
    platform = Platform(status=1)
    original = platform.row
    platform.row = lambda: {**original(), 'operations': [{'key': 'edit'}]}
    result, _signer = run(platform, 'online')
    assert result.error_code == 'PRODUCT_INELIGIBLE'
    assert 'launchProduct' not in platform.paths()


@pytest.mark.parametrize(('operation', 'status', 'path'), [
    ('online', 1, 'canOnline'), ('offline', 0, 'product_guide')])
def test_preflight_rejection_never_writes(operation, status, path):
    platform = Platform(status=status)
    platform.fail[path] = (200, {'code': 1001, 'msg': '不可操作'})
    result, _signer = run(platform, operation)
    assert result.error_code == 'PREFLIGHT_REJECTED'
    assert 'launchProduct' not in platform.paths() and 'batchOffline' not in platform.paths()


def test_audit_timeout_reports_without_resubmitting():
    platform = Platform(status=1)
    platform.audit_polls_left = 10 ** 9
    result, _signer = run(platform, 'online', audit_timeout_seconds=0)
    assert result.error_code == 'WAREHOUSE_AUDIT_TIMEOUT'
    assert platform.paths().count('launchProduct') == 1


def test_another_products_rejection_does_not_determine_this_audit():
    platform = Platform(status=1)
    platform.on_launch = lambda p: setattr(p, 'unpass', 1)
    result, _signer = run(platform, 'online', audit_timeout_seconds=0)
    assert result.error_code == 'WAREHOUSE_AUDIT_TIMEOUT'
    assert platform.paths().count('launchProduct') == 1


def test_offline_readback_mismatch_locks_product():
    platform = Platform(status=0)
    platform.offline_sticks = False
    result, _signer = run(platform, 'offline')
    assert result.error_code == 'WAREHOUSE_READBACK_MISMATCH'
    assert platform.paths().count('batchOffline') == 1


def test_login_expired_is_distinguished():
    platform = Platform(status=1)
    platform.fail['list'] = (200, {'code': 1, 'msg': '请先登录'})
    result, _signer = run(platform, 'online')
    assert result.error_code == 'SESSION_INVALID'
    assert platform.paths() == ['list']


def test_write_transport_error_adjudicated_by_readback_success():
    platform = Platform(status=1)
    platform.raise_on['launchProduct'] = lambda: httpx.ConnectError('dropped')
    result, _signer = run(platform, 'online')
    assert result.status == ExecutionStatus.SUCCESS
    assert platform.paths().count('launchProduct') == 1


def test_write_transport_error_unadjudicable_is_unknown_not_retried():
    platform = Platform(status=0)
    platform.offline_sticks = False
    platform.raise_on['batchOffline'] = lambda: httpx.ConnectError('dropped')
    result, _signer = run(platform, 'offline')
    assert result.error_code == 'WAREHOUSE_RESULT_UNKNOWN'
    assert platform.paths().count('batchOffline') == 1


def test_delete_is_rejected_before_any_platform_request():
    platform = Platform(status=1)
    result, signer = run(platform, 'delete')
    assert result.error_code == 'WAREHOUSE_DELETE_NOT_ENABLED'
    assert platform.requests == [] and signer.calls == []


def test_warehouse_input_requires_product_id():
    platform = Platform(status=1)
    result, _signer = run(platform, 'online', product_id='')
    assert result.error_code == 'SKILL_INPUT_INVALID'
    assert platform.requests == []


def test_host_warehouse_whitelist_rejects_arbitrary_routes_and_fields():
    platform = Platform(status=1)
    host = CapabilityHost(uuid4(), Signer(), Bridge(),
                          transport=httpx.MockTransport(platform.handler))

    async def attempt():
        session = await host.read_session('local-a', '10125689')
        for route, data in [('wh_delete', {'product_id': PID}),
                            ('wh_launch', {'product_id': PID, 'operation_id': 'x'}),
                            ('wh_guide', {'product_id': PID, 'url': 'https://example.test'}),
                            ('wh_list', {'product_id': PID, 'tab': 'deleted'}),
                            ('wh_count', {'product_id': PID})]:
            with pytest.raises(ValueError):
                await host.warehouse_request(session, route, data)

    asyncio.run(attempt())
    assert platform.requests == []


def test_product_not_found_releases_without_write():
    platform = Platform(status=1)
    original = platform.handler

    def handler(request):
        if request.url.path.endswith('/list'):
            platform.requests.append(request)
            return httpx.Response(200, json={'code': 0, 'total': 0, 'data': []})
        return original(request)

    platform.handler = handler
    result, _signer = run(platform, 'online')
    assert result.error_code == 'PRODUCT_NOT_FOUND'
    assert result.result is None
    assert 'launchProduct' not in platform.paths()


@pytest.mark.parametrize(('operation', 'status'), [('online', 2), ('offline', 3)])
def test_non_target_non_source_status_is_ineligible(operation, status):
    platform = Platform(status=status)
    result, _signer = run(platform, operation)
    assert result.error_code == 'PRODUCT_INELIGIBLE'
    assert not {'canOnline', 'launchProduct', 'product_guide', 'batchOffline'} & set(platform.paths())


def test_row_from_another_shop_is_shop_mismatch():
    platform = Platform(status=1)
    original = platform.row
    platform.row = lambda: {**original(), 'shop_id': 999}
    result, _signer = run(platform, 'online')
    assert result.error_code == 'SHOP_MISMATCH'
    assert 'launchProduct' not in platform.paths()


def test_read_failure_and_signer_failure_use_whitelist_codes():
    platform = Platform(status=1)
    platform.fail['list'] = (500, {'code': 1, 'msg': 'boom'})
    result, _signer = run(platform, 'online')
    assert result.error_code == 'PLATFORM_READ_FAILED'

    class BrokenSigner(Signer):
        async def sign_raw(self, query, user_agent, **kwargs):
            error = RuntimeError('signer down')
            error.code = 'SIGNER_AUTH_FAILED'
            raise error

    platform = Platform(status=1)
    host = CapabilityHost(uuid4(), BrokenSigner(), Bridge(),
                          transport=httpx.MockTransport(platform.handler))
    result = asyncio.run(capability.execute(host, task('online')))
    assert result.error_code == 'SIGNER_UNAVAILABLE'
    assert platform.requests == []


def test_session_bridge_failure_maps_to_whitelist_codes():
    class BrokenBridge:
        def __init__(self, code):
            self.code = code

        async def read_session(self, local_id, platform_id):
            error = RuntimeError(self.code)
            error.code = self.code
            raise error

    for bridge_code, expected in [('RPA_NOT_READY', 'SESSION_INVALID'),
                                  ('RPA_SHOP_IDENTITY_MISMATCH', 'SHOP_MISMATCH')]:
        platform = Platform(status=1)
        host = CapabilityHost(uuid4(), Signer(), BrokenBridge(bridge_code),
                              transport=httpx.MockTransport(platform.handler))
        result = asyncio.run(capability.execute(host, task('offline')))
        assert result.error_code == expected
        assert platform.requests == []


def test_sync_id_defaults_to_correlation_and_list_input_still_accepted():
    correlation = str(uuid4())
    params = capability.ProductPageInput.model_validate(
        {'correlation_id': correlation, 'operation': 'online', 'product_id': PID})
    assert params.sync_id == correlation
    sync = str(uuid4())
    params = capability.ProductPageInput.model_validate(
        {'correlation_id': correlation, 'sync_id': sync, 'operation': 'list'})
    assert params.sync_id == sync


@pytest.mark.parametrize(('operation', 'status', 'write'), [
    ('online', 1, 'launchProduct'), ('offline', 0, 'batchOffline')])
def test_readback_never_accepts_another_shops_product(operation, status, write):
    platform = Platform(status=status)
    current = platform.row
    platform.row = lambda: {**current(), 'shop_id': 999 if write in platform.paths() else 10125689}
    result, _ = run(platform, operation)
    assert result.error_code == 'WAREHOUSE_READBACK_MISMATCH'
    assert platform.paths().count(write) == 1


@pytest.mark.parametrize(('operation', 'status', 'write'), [
    ('online', 1, 'launchProduct'), ('offline', 0, 'batchOffline')])
@pytest.mark.parametrize('recover', [True, False])
def test_post_write_signer_outage_only_retries_readback(monkeypatch, operation, status, write, recover):
    platform = Platform(status=status)
    monkeypatch.setattr(capability, '_RETRY_DELAYS', (0, 0))

    class UnstableSigner(Signer):
        checks = 0

        async def sign_raw(self, query, user_agent, **kwargs):
            if write in platform.paths():
                self.checks += 1
                if not recover or self.checks < 3:
                    error = RuntimeError('offline')
                    error.code = 'SIGNER_UNAVAILABLE'
                    raise error
            return await super().sign_raw(query, user_agent, **kwargs)

    signer = UnstableSigner()
    host = CapabilityHost(uuid4(), signer, Bridge(), transport=httpx.MockTransport(platform.handler))
    result = asyncio.run(capability.execute(host, task(operation)))
    assert platform.paths().count(write) == 1 and signer.checks == 3
    if recover:
        assert result.status == ExecutionStatus.SUCCESS
    else:
        assert result.error_code == 'WAREHOUSE_READBACK_MISMATCH'


def test_warehouse_transient_preflight_then_stale_readback(monkeypatch):
    platform = Platform(status=1)
    platform.audit_polls_left = 1
    monkeypatch.setattr(capability, '_RETRY_DELAYS', (0, 0))
    handler = platform.handler
    attempts = []

    def request(req):
        if req.url.path.endswith('canOnline'):
            attempts.append(req.content)
            if len(attempts) == 1:
                return httpx.Response(503)
        return handler(req)

    platform.handler = request
    result, _ = run(platform, 'online')
    assert result.status == ExecutionStatus.SUCCESS
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert platform.paths().count('launchProduct') == 1


def test_whole_shop_counts_cannot_veto_one_item():
    platform = Platform(status=0)
    platform.fail['aggsProductCount'] = (503, {})
    result, _ = run(platform, 'offline')
    assert result.status == ExecutionStatus.SUCCESS
    assert 'aggsProductCount' not in platform.paths()


def test_verify_reboot_reads_target_only_and_reports_actual_status():
    for status in (0, 1):
        platform = Platform(status=status)
        result, _ = run(platform, 'verify')
        assert result.status == ExecutionStatus.SUCCESS
        assert result.result['operation'] == 'verify' and result.result['product_id'] == PID
        assert result.result['data']['status'] == status
        assert platform.paths() == ['list']


def test_verify_needs_unique_shop_evidence_and_never_writes():
    for unexpected in ({'shop_id': None}, {'shop_id': 123}, {'status': True}, {'product_id': '999'}):
        platform = Platform(status=1)
        row = platform.row()
        platform.row = lambda: {**row, **unexpected}
        result, _ = run(platform, 'verify')
        assert result.error_code == 'WAREHOUSE_READBACK_MISMATCH'
        assert platform.paths() == ['list']
