import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx

from app.client import WorkerApiClient
from app.config import WorkerSettings
from app.result_outbox import TerminalDelivery
from app.contracts import WorkerTask
from app.worker import Worker


def test_operations_direct_claim_renew_and_result_do_not_call_center_tasks(tmp_path):
    device, task_id = uuid4(), uuid4()
    settings = WorkerSettings(server_url='https://central.test', device_id=device,
        device_token='ccw_' + 'x' * 64, operations_direct_origin='https://ops.test/operations', runtime_root=tmp_path)
    paths = []

    def center(_request):
        raise AssertionError('direct Operations execution must not use center tasks')

    def operations(request):
        paths.append(request.url.path)
        assert request.headers['x-device-id'] == str(device)
        if request.url.path.endswith('/claim'):
            return httpx.Response(200, json={'task_id': str(task_id), 'skill_id': 'douyin.compass_selection',
                'input': {'operation': 'categories'}, 'lease_until': (datetime.now(UTC) + timedelta(minutes=3)).isoformat(),
                'local_shops': [{'local_shop_id': 'local', 'platform': 'douyin', 'platform_shop_id': '123'}],
                'assets': [], 'result_delivery': 'operations_direct', 'direct_attempt': 2})
        assert request.headers['x-operations-attempt'] == '2'
        if request.url.path.endswith('/renew'):
            return httpx.Response(200, json={})
        return httpx.Response(200, json={'task_id': str(task_id), 'accepted': True,
                                        'payload_sha256': hashlib.sha256(request.content).hexdigest()})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(center)) as c, \
                   httpx.AsyncClient(transport=httpx.MockTransport(operations)) as o:
            api = WorkerApiClient(settings, client=c, operations_direct_client=o)
            task = await api.claim_operations_direct()
            assert task is not None and task.task_id == task_id
            await api.renew(task_id)
            await api.deliver_operations_direct(task_id, attempt=2, status='success', result={'ok': True},
                                                error_code=None, error_message=None)
    asyncio.run(scenario())
    assert [path.rsplit('/', 1)[-1] for path in paths] == ['claim', 'renew', 'result']


def test_operations_result_retries_without_blocking_product_receipt(tmp_path):
    device, task_id, product_id = uuid4(), uuid4(), uuid4()
    settings = WorkerSettings(server_url='https://central.test', device_id=device,
        device_token='ccw_' + 'x' * 64, operations_direct_origin='https://ops.test/operations',
        product_precheck_origin='https://product.test', runtime_root=tmp_path)
    operations_attempts, product_receipts = [], []

    def operations(request):
        operations_attempts.append(request)
        if len(operations_attempts) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={'task_id': str(task_id), 'accepted': True,
                                        'payload_sha256': hashlib.sha256(request.content).hexdigest()})

    def product(request):
        product_receipts.append(request)
        return httpx.Response(200, json={'task_id': str(product_id), 'accepted': True})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(operations)) as o, \
                   httpx.AsyncClient(base_url='https://product.test', transport=httpx.MockTransport(product)) as p:
            api = WorkerApiClient(settings, product_client=p, operations_direct_client=o)
            worker = Worker(settings, api, executor=None)
            worker.operations_direct_outbox.store(TerminalDelivery(task_id=task_id, skill_id='douyin.compass_selection',
                result_delivery='operations_direct', direct_attempt=1, status='success', result={'ok': True}))
            worker.direct_precheck_outbox.store(TerminalDelivery(task_id=product_id, skill_id='douyin.category_schema',
                result_delivery='product_direct', direct_attempt=1, status='success', result={'ok': True}))
            assert not await worker._deliver_pending_terminals()
            assert worker.direct_precheck_outbox.pending() == []
            assert len(worker.operations_direct_outbox.pending()) == 1
            restarted = Worker(settings, api, executor=None)
            assert await restarted._deliver_pending_terminals()
            assert restarted.operations_direct_outbox.pending() == []
            await api.close()
    asyncio.run(scenario())
    assert len(operations_attempts) == 2 and len(product_receipts) == 1


def test_product_and_operations_claims_are_fair_and_keep_separate_limits(tmp_path):
    def task(kind):
        return WorkerTask(task_id=uuid4(), skill_id=('douyin.category_schema' if kind == 'product'
            else 'douyin.compass_selection'), input={'operation': 'rank'},
            local_shops=[{'local_shop_id': kind, 'platform': 'douyin', 'platform_shop_id': kind}],
            result_delivery='product_direct' if kind == 'product' else 'operations_direct',
            direct_attempt=1, lease_until=datetime.now(UTC) + timedelta(minutes=3))

    class Client:
        async def claim_product_direct(self): return task('product')
        async def claim_operations_direct(self): return task('operations')
        async def claim_parallel(self, _kind): return None

    async def scenario():
        settings = WorkerSettings(server_url='https://central.test', device_id=uuid4(),
                                  device_token='synthetic', runtime_root=tmp_path)
        worker = Worker(settings, Client(), executor=None)
        kinds = [(await worker._claim_parallel(prechecks=1, selections=1)).result_delivery for _ in range(6)]
        assert kinds == ['product_direct', 'operations_direct'] * 3
        assert (await worker._claim_parallel(prechecks=15, selections=1)).result_delivery == 'operations_direct'
        assert (await worker._claim_parallel(prechecks=1, selections=5)).result_delivery == 'product_direct'
        assert await worker._claim_parallel(prechecks=15, selections=5) is None
    asyncio.run(scenario())


def test_claim_declares_merchant_products_v2_and_accepts_warehouse_task(tmp_path):
    device, task_id = uuid4(), uuid4()
    settings = WorkerSettings(server_url='https://central.test', device_id=device,
        device_token='ccw_' + 'x' * 64, operations_direct_origin='https://ops.test/operations',
        runtime_root=tmp_path)
    seen = []

    def operations(request):
        seen.append(request)
        assert request.headers['x-operations-capability'] == 'douyin.merchant_products'
        assert request.headers['x-operations-capability-version'] == '2'
        return httpx.Response(200, json={'task_id': str(task_id),
            'skill_id': 'douyin.merchant_products',
            'input': {'correlation_id': str(uuid4()), 'operation': 'online', 'product_id': '1001'},
            'lease_until': (datetime.now(UTC) + timedelta(minutes=3)).isoformat(),
            'local_shops': [{'local_shop_id': 'local', 'platform': 'douyin', 'platform_shop_id': '123'}],
            'assets': [], 'result_delivery': 'operations_direct', 'direct_attempt': 1})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(operations)) as o:
            api = WorkerApiClient(settings, operations_direct_client=o)
            task = await api.claim_operations_direct()
            assert task is not None and task.input['operation'] == 'online'
            await api.close()
    asyncio.run(scenario())
    assert len(seen) == 1


def test_claim_falls_back_headerless_when_server_rejects_capability(tmp_path):
    device, task_id = uuid4(), uuid4()
    settings = WorkerSettings(server_url='https://central.test', device_id=device,
        device_token='ccw_' + 'x' * 64, operations_direct_origin='https://ops.test/operations',
        runtime_root=tmp_path)
    seen = []

    def operations(request):
        seen.append(request.headers.get('x-operations-capability'))
        if 'x-operations-capability' in request.headers:
            return httpx.Response(422, json={'detail': '执行端能力无效'})
        return httpx.Response(200, json={'task_id': str(task_id),
            'skill_id': 'douyin.compass_selection', 'input': {'operation': 'categories'},
            'lease_until': (datetime.now(UTC) + timedelta(minutes=3)).isoformat(),
            'local_shops': [{'local_shop_id': 'local', 'platform': 'douyin', 'platform_shop_id': '123'}],
            'assets': [], 'result_delivery': 'operations_direct', 'direct_attempt': 1})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(operations)) as o:
            api = WorkerApiClient(settings, operations_direct_client=o)
            task = await api.claim_operations_direct()
            assert task is not None and task.skill_id == 'douyin.compass_selection'
            await api.close()
    asyncio.run(scenario())
    assert seen == ['douyin.merchant_products', None]
