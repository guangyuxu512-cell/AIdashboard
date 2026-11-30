import asyncio
import base64
import hashlib
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
import zipfile

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.capability_host import CapabilityHost
from app.capability_runtime import CapabilityRuntime
from app.capability_updates import CapabilityUpdater
from app.client import WorkerApiClient
from app.config import WorkerSettings
from app.result_outbox import TerminalDelivery
from app.rpa_session_bridge import LocalSession
from app.runtime_events import RuntimeEventBuffer, RuntimeEventBus
from app.contracts import RuntimeEventType
from app.worker import Worker, _DIRECT_PRECHECK_BURST


def test_direct_task_signs_and_returns_without_central_task_calls(tmp_path):
    device, task_id = uuid4(), uuid4()
    settings = WorkerSettings(server_url="https://central.test", device_id=device,
        device_token="ccw_" + "x" * 64, product_precheck_origin="https://product.test",
        signing_service_origin="https://signer.test/signing", runtime_root=tmp_path)
    seen, sign_requests = [], []
    def product(request):
        seen.append(request.url.path)
        assert request.headers["x-device-id"] == str(device)
        if request.url.path.endswith("/claim"):
            return httpx.Response(200, json={"task_id": str(task_id), "skill_id": "douyin.category_schema",
                "input": {"category_id": "123", "title": "fixture", "local_shop_id": "local", "platform_shop_id": "123"},
                "lease_until": (datetime.now(UTC) + timedelta(minutes=2)).isoformat(),
                "local_shops": [{"local_shop_id": "local", "platform": "douyin", "platform_shop_id": "123"}],
                "assets": [], "result_delivery": "product_direct", "direct_attempt": 1})
        assert request.headers["x-precheck-attempt"] == "1"
        if request.url.path.endswith("/renew"):
            return httpx.Response(200, json={"lease_until": (datetime.now(UTC) + timedelta(minutes=2)).isoformat()})
        return httpx.Response(200, json={"task_id": str(task_id), "accepted": True})
    def central(_):
        raise AssertionError("direct execution must not call a central task endpoint")
    def signer(request):
        sign_requests.append(request)
        body = json.loads(request.content)
        assert request.url.path == '/signing/v1/sign'
        assert body['user_agent'] == 'fixture' and body['aid'] == 4272 and body['page_id'] == 6241
        assert 'synthetic-ms' in body['query'] and 'synthetic-fp' in body['query']
        assert b'private-cookie' not in request.content
        assert json.loads(base64.b64decode(body['body_base64']))['context']['category_id'] == '123'
        return httpx.Response(200, json={'signature': 'synthetic-signature'})
    async def scenario():
        async with httpx.AsyncClient(base_url="https://central.test", transport=httpx.MockTransport(central)) as c, \
                   httpx.AsyncClient(base_url="https://product.test", transport=httpx.MockTransport(product)) as p, \
                   httpx.AsyncClient(transport=httpx.MockTransport(signer)) as s:
            api = WorkerApiClient(settings, client=c, product_client=p, signing_client=s)
            task = await api.claim_product_direct()
            assert task.task_id == task_id and task.direct_attempt == 1
            await api.sign_precheck(task_id, cookie="other=private-cookie; msToken=synthetic-ms; s_v_web_id=synthetic-fp",
                                    user_agent="fixture")
            await api.renew(task_id)
            await api.deliver_product_direct(task_id, attempt=1, status="success", result={"ok": True},
                                             error_code=None, error_message=None)
    asyncio.run(scenario())
    assert len(seen) == 3 and len(sign_requests) == 1


def test_direct_result_survives_product_outage_and_is_replayed_without_central(tmp_path):
    device, task_id = uuid4(), uuid4()
    settings = WorkerSettings(server_url="https://central.test", device_id=device,
        device_token="ccw_" + "x" * 64, product_precheck_origin="https://product.test", runtime_root=tmp_path)
    attempts = []
    def product(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(503)
        assert request.headers["x-precheck-attempt"] == "2"
        return httpx.Response(200, json={"task_id": str(task_id), "accepted": True})
    def central(_):
        raise AssertionError("direct result must not call center")
    async def scenario():
        async with httpx.AsyncClient(base_url="https://central.test", transport=httpx.MockTransport(central)) as c, \
                   httpx.AsyncClient(base_url="https://product.test", transport=httpx.MockTransport(product)) as p:
            api = WorkerApiClient(settings, client=c, product_client=p)
            worker = Worker(settings, api, executor=None)
            worker.direct_precheck_outbox.store(TerminalDelivery(task_id=task_id, skill_id="douyin.category_schema",
                result_delivery="product_direct", direct_attempt=2, status="success", result={"ok": True}))
            assert not await worker._deliver_pending_terminals()
            restarted = Worker(settings, api, executor=None)
            assert await restarted._deliver_pending_terminals()
            assert restarted.direct_precheck_outbox.pending() == []
    asyncio.run(scenario())
    assert len(attempts) == 2


def test_direct_events_are_local_and_do_not_fill_central_buffer():
    task_id = uuid4()
    bus, buffer = RuntimeEventBus(), RuntimeEventBuffer(10)
    bus.subscribe(buffer.append)
    buffer.set_local_only(task_id, True)
    bus.emit(task_id, RuntimeEventType.LOG, "fixture")
    assert len(buffer) == 0
    buffer.set_local_only(task_id, False)
    bus.emit(task_id, RuntimeEventType.LOG, "fixture")
    assert len(buffer) == 1


def test_signed_category_capability_executes_and_returns_directly(tmp_path):
    """Exercise the real capability, local session bridge, signer and outbox paths."""
    device, task_id = uuid4(), uuid4()
    token = "ccw_" + "x" * 64
    settings = WorkerSettings(server_url="https://central.test", device_id=device, device_token=token,
                              product_precheck_origin="https://product.test",
                              signing_service_origin="https://signer.test/signing", runtime_root=tmp_path)
    source = (Path(__file__).resolve().parents[1] / "capabilities/douyin_category_schema/capability.py").read_bytes()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("capability.py", source)
    blob = archive.getvalue()
    digest = hashlib.sha256(blob).hexdigest()
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    manifest = json.dumps({"schema_version": 1, "sequence": 1, "packages": [{
        "skill_id": "douyin.category_schema", "version": "2.0.3", "entrypoint": "capability.py",
        "host_api_version": 1, "sha256": digest, "size": len(blob)}]}, separators=(",", ":")).encode()
    class Issuer:
        async def fetch_capability_manifest(self):
            return {"manifest": base64.b64encode(manifest).decode(),
                    "signature": base64.b64encode(key.sign(manifest)).decode()}
        async def download_capability_package(self, value, *, max_size):
            assert value == digest
            return blob
    class Rpa:
        async def read_session(self, local, platform):
            return LocalSession(localShopId=local, platformShopId=platform, platform="douyin",
                userAgent="synthetic-agent", cookies=[
                    {"name": "session", "value": "synthetic-private-cookie", "domain": ".jinritemai.com", "path": "/"},
                    {"name": "msToken", "value": "synthetic-ms", "domain": ".jinritemai.com", "path": "/"}])
    calls, results = [], []
    def central(request):
        assert request.url.path == "/api/v1/worker/heartbeat"
        return httpx.Response(200, json={})
    def product(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/claim"):
            return httpx.Response(200, json={"task_id": str(task_id), "skill_id": "douyin.category_schema",
                "input": {"category_id": "123", "title": "fixture", "local_shop_id": "local", "platform_shop_id": "shop"},
                "lease_until": (datetime.now(UTC) + timedelta(minutes=2)).isoformat(),
                "local_shops": [{"local_shop_id": "local", "platform": "douyin", "platform_shop_id": "shop"}],
                "assets": [], "result_delivery": "product_direct", "direct_attempt": 1})
        assert request.url.path.endswith("/result")
        results.append(json.loads(request.content))
        return httpx.Response(200, json={"task_id": str(task_id), "accepted": True})
    def platform(request):
        assert "synthetic-private-cookie" in request.headers["cookie"]
        assert request.url.params['a_bogus'] == 'synthetic'
        assert json.loads(request.content)['context']['category_id'] == '123'
        return httpx.Response(200, json={"code": 0, "data": {"model": {"category_properties": {"items": []},
            "spec_detail": {"additions": {}, "items": [{"required": True, "additions": {
                "cp_id": 4704, "name": "尺码大小", "ui_type": "cascader_multi_select", "property_values": [
                    {"cp_id": 4704, "cpv_id": 38314, "value": "均码", "is_leaf": True}]}}]}}}})

    def signer(request):
        body = json.loads(request.content)
        assert body['user_agent'] == 'synthetic-agent' and 'synthetic-ms' in body['query']
        assert b'synthetic-private-cookie' not in request.content
        return httpx.Response(200, json={'signature': 'synthetic'})

    async def scenario():
        async with httpx.AsyncClient(base_url="https://central.test", transport=httpx.MockTransport(central)) as c, \
                   httpx.AsyncClient(base_url="https://product.test", transport=httpx.MockTransport(product)) as p, \
                   httpx.AsyncClient(transport=httpx.MockTransport(signer)) as s:
            api = WorkerApiClient(settings, client=c, product_client=p, signing_client=s)
            updater = CapabilityUpdater((tmp_path / "capabilities").resolve(), public, 1)
            runtime = CapabilityRuntime(updater, CapabilityHost(device, api, Rpa(), transport=httpx.MockTransport(platform)))
            assert await updater.sync_when_idle(Issuer(), idle=True, validate_entry=runtime.validate_entry)
            runtime.refresh()
            worker = Worker(settings, api, executor=None, capability_runtime=runtime)
            task = await api.claim_product_direct()
            await worker._execute_claimed_task(task)
            assert worker.direct_precheck_outbox.pending() == []
    asyncio.run(scenario())
    assert len(results) == 1 and results[0]["status"] == "success"
    assert results[0]["result"]["category_id"] == "123"
    assert results[0]["result"]["sku_rules"]["items"][0]["additions"]["property_values"][0]["cpv_id"] == 38314
    assert calls == ["/api/v1/direct-precheck-worker/claim", f"/api/v1/direct-precheck-worker/{task_id}/result"]


def test_pending_direct_result_prevents_new_direct_claims(tmp_path):
    task_id = uuid4()
    settings = WorkerSettings(server_url="https://central.test", device_id=uuid4(), device_token="synthetic", runtime_root=tmp_path)
    class Client:
        async def claim_product_direct(self):
            raise AssertionError("must deliver saved result before new direct claims")
    worker = Worker(settings, Client(), executor=None)
    worker.direct_precheck_outbox.store(TerminalDelivery(task_id=task_id, skill_id="douyin.category_schema",
        result_delivery="product_direct", direct_attempt=1, status="success", result={"ok": True}))
    assert asyncio.run(worker._claim_product_direct()) is None


def test_base_update_waits_for_direct_result_delivery(tmp_path):
    settings = WorkerSettings(server_url="https://central.test", device_id=uuid4(), device_token="synthetic", runtime_root=tmp_path)
    class Updater:
        async def stage_when_idle(self, *args, **kwargs):
            raise AssertionError("must deliver saved result before updating")
    worker = Worker(settings, client=None, executor=None, base_updater=Updater())
    worker.direct_precheck_outbox.store(TerminalDelivery(task_id=uuid4(), skill_id="douyin.category_schema",
        result_delivery="product_direct", direct_attempt=1, status="success", result={"ok": True}))
    assert worker._direct_results_pending()
    assert not asyncio.run(worker._update_base_if_idle())


def test_direct_claim_burst_is_bounded_to_allow_exclusive_work(tmp_path):
    settings = WorkerSettings(server_url="https://central.test", device_id=uuid4(), device_token="synthetic", runtime_root=tmp_path)
    class Client:
        def __init__(self): self.calls = 0
        async def claim_product_direct(self):
            self.calls += 1
            return object()
    client = Client()
    worker = Worker(settings, client, executor=None)
    async def scenario():
        for _ in range(_DIRECT_PRECHECK_BURST):
            assert await worker._claim_product_direct() is not None
        assert await worker._claim_product_direct() is None
    asyncio.run(scenario())
    assert client.calls == _DIRECT_PRECHECK_BURST


def test_exclusive_center_task_runs_between_direct_batches(tmp_path):
    from collections import deque
    from app.contracts import ExecutionResult, ExecutionStatus, WorkerTask

    async def scenario():
        device = uuid4()
        first_ready, second_ready, final_ready, first_release, first_hold, early_slot, second_release, exclusive_done, stop = (asyncio.Event() for _ in range(9))
        active, started = set(), []
        tasks = deque(WorkerTask(task_id=uuid4(), skill_id="douyin.category_schema",
            input={"category_id": "123", "title": "fixture", "local_shop_id": f"local-{i // 3 % 5}",
                   "platform_shop_id": f"shop-{i // 3 % 5}"},
            local_shops=[{"local_shop_id": f"local-{i // 3 % 5}", "platform": "douyin",
                          "platform_shop_id": f"shop-{i // 3 % 5}"}],
            lease_until=datetime.now(UTC) + timedelta(minutes=5), result_delivery="product_direct", direct_attempt=1)
            for i in range(_DIRECT_PRECHECK_BURST + 1))
        exclusive = WorkerTask(task_id=uuid4(), skill_id="system.example", input={},
                               lease_until=datetime.now(UTC) + timedelta(minutes=5))

        class Runtime:
            class updater:
                @staticmethod
                async def sync_when_idle(*args, **kwargs): return False
            def descriptors(self): return ()
            def validate_entry(self, *args): pass
            def refresh(self): pass
            def has_skill(self, skill): return skill == "douyin.category_schema"
            async def execute(self, task):
                active.add(task.task_id)
                started.append(task.task_id)
                index = len(started)
                if index == 15: first_ready.set()
                if index == 29: second_ready.set()
                if index == 30: final_ready.set()
                await (first_hold if index == 1 else first_release if index <= 15 else
                       early_slot if index == 16 else second_release).wait()
                active.remove(task.task_id)
                return ExecutionResult(status=ExecutionStatus.SUCCESS, result={"ok": True})

        class Client:
            def __init__(self): self.exclusive_sent = False
            async def heartbeat(self, **kwargs): pass
            async def report_skill_capabilities(self, snapshot): pass
            async def claim(self):
                if started and not self.exclusive_sent:
                    self.exclusive_sent = True
                    return exclusive
                return None
            async def claim_product_direct(self): return tasks.popleft() if tasks else None
            async def claim_parallel(self, kind): return None
            async def deliver_product_direct(self, *args, **kwargs): pass
            async def complete(self, task_id, result): pass
            async def renew(self, task_id): pass
            async def close(self): pass
            def release_direct_task(self, task_id): pass

        class Executor:
            def can_claim(self): return True
            async def execute(self, task):
                assert task.task_id == exclusive.task_id and not active and len(started) == 30
                exclusive_done.set()
                return ExecutionResult(status=ExecutionStatus.SUCCESS, result={})

        settings = WorkerSettings(server_url="https://central.test", device_id=device, device_token="synthetic",
                                  runtime_root=tmp_path, poll_interval_seconds=0.2)
        worker = Worker(settings, Client(), Executor(), capability_runtime=Runtime())
        run = asyncio.create_task(worker.run(stop))
        try:
            await asyncio.wait_for(first_ready.wait(), 10)
            first_release.set()
            await asyncio.wait_for(second_ready.wait(), 10)
            early_slot.set()
            await asyncio.wait_for(final_ready.wait(), 10)
            first_hold.set()
            second_release.set()
            await asyncio.wait_for(exclusive_done.wait(), 10)
        finally:
            first_release.set(); first_hold.set(); early_slot.set(); second_release.set(); stop.set()
            await asyncio.wait_for(run, 10)
        assert len(started) == 30 and len(tasks) == 1

    asyncio.run(scenario())
