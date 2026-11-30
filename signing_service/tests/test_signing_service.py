import asyncio
import base64
import hashlib
from uuid import UUID

import httpx

from signing_service.api import create_app
from signing_service.auth import DeviceAuthorizer


DEVICE = UUID("11111111-1111-4111-8111-111111111111")
TOKEN = "test_device_token_" + "x" * 40


def headers(device=DEVICE, token=TOKEN):
    return {"Authorization": "Bearer " + token, "X-Device-ID": str(device)}


def payload():
    return {"query": "appid=1&name=%E5%8E%A8%E6%88%BF", "user_agent": "synthetic agent",
            "body_base64": base64.b64encode('{"title":"示例"}'.encode()).decode(),
            "aid": 4272, "page_id": 6241}


def test_preserves_exact_query_and_body_without_exposing_them():
    observed = []

    def identity(request):
        assert request.headers["authorization"] == "Bearer " + TOKEN
        return httpx.Response(200, headers={'cache-control': 'no-store'}, json={"device_id": str(DEVICE), "device_enabled": True})

    def signer(query, user_agent, **kwargs):
        observed.append((query, user_agent, kwargs))
        return "synthetic-signature"

    async def run():
        auth = DeviceAuthorizer("https://identity.test", transport=httpx.MockTransport(identity))
        app = create_app(auth, signer)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/v1/sign", headers=headers(), json=payload())
        await auth.close()
        assert response.status_code == 200
        assert response.json() == {"signature": "synthetic-signature"}
        assert response.headers["cache-control"] == "no-store"
        assert observed == [(payload()["query"], "synthetic agent", {
            "body": '{"title":"示例"}'.encode(), "aid": 4272, "page_id": 6241})]
    asyncio.run(run())


def test_rejects_invalid_identity_and_never_echoes_sensitive_input():
    async def run():
        def identity(request):
            return httpx.Response(200, headers={'cache-control': 'no-store'}, json={"device_id": str(DEVICE), "device_enabled": True})
        auth = DeviceAuthorizer("https://identity.test", transport=httpx.MockTransport(identity))
        app = create_app(auth)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.post("/v1/sign", json=payload())).status_code == 401
            other = UUID("22222222-2222-4222-8222-222222222222")
            assert (await client.post("/v1/sign", headers=headers(other), json=payload())).status_code == 403
            bad = {**payload(), "query": "?msToken=synthetic-secret"}
            response = await client.post("/v1/sign", headers=headers(), json=bad)
            assert response.status_code == 422
            assert "synthetic-secret" not in response.text
            assert (await client.post("/v1/sign", headers=headers(), json={**payload(), "cookie": "secret"})).status_code == 422
        await auth.close()
    asyncio.run(run())


def test_identity_outage_is_temporary_and_never_cached_as_rejection():
    attempts = []

    def identity(_request):
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(503)
        return httpx.Response(200, headers={'cache-control': 'no-store'}, json={"device_id": str(DEVICE), "device_enabled": True})

    async def run():
        auth = DeviceAuthorizer("https://identity.test", transport=httpx.MockTransport(identity))
        app = create_app(auth, lambda *_a, **_k: "ok")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.post("/v1/sign", headers=headers(), json=payload())).status_code == 503
            assert (await client.post("/v1/sign", headers=headers(), json=payload())).status_code == 200
            assert (await client.post("/v1/sign", headers=headers(), json=payload())).status_code == 200
        await auth.close()
        assert len(attempts) == 2
    asyncio.run(run())


def test_seventy_five_parallel_real_signatures_for_five_devices():
    devices = [UUID(int=(UUID("11111111-1111-4111-8111-111111111110").int + n)) for n in range(5)]
    tokens = ["test_device_" + str(n) + "_" + "x" * 40 for n in range(5)]
    token_to_device = dict(zip(tokens, devices, strict=True))
    calls = []

    def identity(request):
        token = request.headers["authorization"].removeprefix("Bearer ")
        calls.append(hashlib.sha256(token.encode()).digest())
        return httpx.Response(200, headers={'cache-control': 'no-store'}, json={"device_id": str(token_to_device[token]), "device_enabled": True})

    async def run():
        auth = DeviceAuthorizer("https://identity.test", transport=httpx.MockTransport(identity))
        app = create_app(auth)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=30) as client:
            jobs = [client.post("/v1/sign", headers=headers(devices[i % 5], tokens[i % 5]), json=payload())
                    for i in range(75)]
            responses = await asyncio.gather(*jobs)
        await auth.close()
        assert len(responses) == 75
        assert all(response.status_code == 200 and response.json().get("signature") for response in responses)
        assert len(calls) == 5
    asyncio.run(run())
