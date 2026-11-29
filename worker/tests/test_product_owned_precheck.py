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
from app.worker import Worker


def test_direct_task_signs_and_returns_without_central_task_calls(tmp_path):
    device, task_id = uuid4(), uuid4()
    settings = WorkerSettings(server_url="https://central.test", device_id=device,
        device_token="ccw_" + "x" * 64, product_precheck_origin="https://product.test", runtime_root=tmp_path)
    seen = []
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
        if request.url.path.endswith("/sign"):
            body = json.loads(request.content)
            assert body == {"user_agent": "fixture", "ms_token": "synthetic-ms", "verify_fp": "synthetic-fp"}
            assert b"private-cookie" not in request.content
            return httpx.Response(200, json={"url": "https://example.test", "body": "{}"})
        if request.url.path.endswith("/renew"):
            return httpx.Response(200, json={"lease_until": (datetime.now(UTC) + timedelta(minutes=2)).isoformat()})
        return httpx.Response(200, json={"task_id": str(task_id), "accepted": True})
    def central(_):
        raise AssertionError("direct execution must not call a central task endpoint")
    async def scenario():
        async with httpx.AsyncClient(base_url="https://central.test", transport=httpx.MockTransport(central)) as c, \
                   httpx.AsyncClient(base_url="https://product.test", transport=httpx.MockTransport(product)) as p:
            api = WorkerApiClient(settings, client=c, product_client=p)
            task = await api.claim_product_direct()
            assert task.task_id == task_id and task.direct_attempt == 1
            await api.sign_precheck(task_id, cookie="other=private-cookie; msToken=synthetic-ms; s_v_web_id=synthetic-fp",
                                    user_agent="fixture")
            await api.renew(task_id)
            await api.deliver_product_direct(task_id, attempt=1, status="success", result={"ok": True},
                                             error_code=None, error_message=None)
    asyncio.run(scenario())
    assert len(seen) == 4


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
                              product_precheck_origin="https://product.test", runtime_root=tmp_path)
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
        if request.url.path.endswith("/sign"):
            assert json.loads(request.content) == {"user_agent": "synthetic-agent", "ms_token": "synthetic-ms"}
            body = {"context": {"category_id": "123"}, "model": {"title": {"value": "fixture"}}}
            return httpx.Response(200, json={"url": "https://fxg.jinritemai.com/product/tproduct/getSchema?appid=1&a_bogus=synthetic",
                                            "body": json.dumps(body)})
        assert request.url.path.endswith("/result")
        results.append(json.loads(request.content))
        return httpx.Response(200, json={"task_id": str(task_id), "accepted": True})
    def platform(request):
        assert "synthetic-private-cookie" in request.headers["cookie"]
        return httpx.Response(200, json={"code": 0, "data": {"model": {"category_properties": {"items": []}}}})

    async def scenario():
        async with httpx.AsyncClient(base_url="https://central.test", transport=httpx.MockTransport(central)) as c, \
                   httpx.AsyncClient(base_url="https://product.test", transport=httpx.MockTransport(product)) as p:
            api = WorkerApiClient(settings, client=c, product_client=p)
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
    assert calls == ["/api/v1/direct-precheck-worker/claim", f"/api/v1/direct-precheck-worker/{task_id}/sign",
                     f"/api/v1/direct-precheck-worker/{task_id}/result"]
