import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from app.contracts import ExecutionResult, ExecutionStatus
from app.native_capability_host import NativeCapabilityHost


def task(skill='douyin.compass_selection'):
    return {'task_id': str(uuid4()), 'skill_id': skill, 'input': {'operation': 'categories'},
        'lease_until': (datetime.now(UTC) + timedelta(seconds=180)).isoformat(),
        'local_shops': [{'local_shop_id': 'a', 'platform': 'douyin', 'platform_shop_id': '1'}],
        'assets': [], 'result_delivery': 'operations_direct', 'direct_attempt': 1}


class Runtime:
    def __init__(self):
        self.started, self.release = asyncio.Event(), asyncio.Event()
        self.validated = None
    def refresh(self): pass
    def descriptors(self):
        return [SimpleNamespace(skill_id='douyin.compass_selection', version='1.1.0'),
                SimpleNamespace(skill_id='douyin.category_schema', version='2.0.3')]
    def validate_entry(self, *args): self.validated = args
    async def execute(self, value):
        self.started.set()
        await self.release.wait()
        return ExecutionResult(status=ExecutionStatus.SUCCESS, result={'kind': value.skill_id})


class Updater:
    async def sync_when_idle(self, _client, *, idle, validate_entry):
        assert idle and callable(validate_entry)


def test_host_lists_only_declared_operations_and_uses_verified_runtime():
    async def run():
        runtime = Runtime()
        host = NativeCapabilityHost(runtime, Updater(), object())
        assert await host.handle({'id': 'a', 'action': 'sync'}) == {'id': 'a', 'ok': True}
        assert (await host.handle({'id': 'b', 'action': 'list'}))['skills'] == [
            {'skill_id': 'douyin.compass_selection', 'version': '1.1.0'}]
        request = {'id': 'c', 'action': 'run', 'task': task()}
        running = asyncio.create_task(host.handle(request))
        await runtime.started.wait()
        assert (await host.handle({'id': 'd', 'action': 'sync'}))['error'] == 'CAPABILITY_HOST_BUSY'
        runtime.release.set()
        response = await running
        terminal = json.loads(base64.b64decode(response['body_base64']))
        assert response['ok'] and terminal['result']['kind'] == 'douyin.compass_selection'
        assert host.running == 0
    asyncio.run(run())


def test_host_rejects_foreign_skills_and_never_echoes_invalid_payload():
    async def run():
        host = NativeCapabilityHost(Runtime(), Updater(), object())
        foreign = await host.handle({'id': 'a', 'action': 'run', 'task': task('douyin.category_schema')})
        assert foreign['ok'] is False and 'task' not in foreign
        malformed = await host.handle({'id': 'b', 'action': 'run', 'task': {'token': 'test-secret'}})
        assert malformed['ok'] is False and 'test-secret' not in str(malformed)
        assert (await host.handle({'id': '../escape', 'action': 'list'}))['id'] is None
    asyncio.run(run())


def test_marketing_is_available_only_through_the_verified_host():
    async def run():
        runtime = Runtime()
        runtime.release.set()
        runtime.descriptors = lambda: [SimpleNamespace(skill_id='douyin.marketing', version='1.0.0')]
        host = NativeCapabilityHost(runtime, Updater(), object())
        assert (await host.handle({'id': 'list', 'action': 'list'}))['skills'] == [
            {'skill_id': 'douyin.marketing', 'version': '1.0.0'}]
        reply = await host.handle({'id': 'run', 'action': 'run', 'task': task('douyin.marketing')})
        assert reply['ok'] and json.loads(base64.b64decode(reply['body_base64']))['result']['kind'] == 'douyin.marketing'
    asyncio.run(run())


def test_five_tasks_can_run_in_parallel_and_sync_waits_for_all():
    async def run():
        runtime = Runtime()
        host = NativeCapabilityHost(runtime, Updater(), object())
        jobs = [asyncio.create_task(host.handle({'id': str(i), 'action': 'run', 'task': task()})) for i in range(5)]
        await runtime.started.wait()
        await asyncio.sleep(0)
        assert host.running == 5
        extra = await host.handle({'id': 'extra', 'action': 'run', 'task': task()})
        assert extra['error'] == 'CAPABILITY_HOST_BUSY'
        assert (await host.handle({'id': 'sync', 'action': 'sync'}))['error'] == 'CAPABILITY_HOST_BUSY'
        runtime.release.set()
        assert all(result['ok'] for result in await asyncio.gather(*jobs))
        assert (await host.handle({'id': 'sync2', 'action': 'sync'}))['ok']
    asyncio.run(run())


def test_local_health_checks_only_the_requested_matching_snapshot():
    async def run():
        shop = SimpleNamespace(local_shop_id='a', platform_shop_id='1', session_revision='a' * 64,
                               session_stored=True)
        other = SimpleNamespace(local_shop_id='b', platform_shop_id='2', session_revision='b' * 64,
                                session_stored=True)
        class Bridge:
            async def list_shops(self): return SimpleNamespace(installation_id=uuid4(), shops=[shop, other])
        class Health:
            def set_installation(self, _): pass
            def due(self, _shops, *, excluded_platform_ids):
                assert excluded_platform_ids == frozenset({'2'})
                return shop
            async def check(self, found): assert found is shop
            def report(self, _shop): return {'sessionStatus': 'valid', 'sessionCheckedAt': '2026-12-02T00:00:00Z',
                'compassSessionStatus': None, 'compassSessionCheckedAt': None}
        host = NativeCapabilityHost(Runtime(), Updater(), object(), Bridge(), Health())
        requested = {'local_shop_id': 'a', 'platform_shop_id': '1', 'revision': 'a' * 64}
        reply = await host.handle({'id': 'health', 'action': 'health', 'task': requested})
        assert reply['ok'] and reply['observation']['sessionStatus'] == 'valid'
        assert reply['observation']['compassSessionStatus'] is None
        mismatch = await host.handle({'id': 'stale', 'action': 'health', 'task': {**requested, 'revision': 'c' * 64}})
        assert not mismatch['ok']
    asyncio.run(run())


def test_timeout_selection_gives_warehouse_writes_audit_headroom():
    from app.contracts import WorkerTask
    from app.native_capability_host import _timeout_seconds

    def make(skill, operation):
        return WorkerTask.model_validate({**task(skill), 'input': {'operation': operation}})

    assert _timeout_seconds(make('douyin.merchant_products', 'online')) == 35 * 60
    assert _timeout_seconds(make('douyin.merchant_products', 'offline')) == 35 * 60
    assert _timeout_seconds(make('douyin.merchant_products', 'list')) == 120
    assert _timeout_seconds(make('douyin.marketing', 'add')) == 300
    assert _timeout_seconds(make('douyin.compass_selection', 'basic')) == 120
