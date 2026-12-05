from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.main import create_app
from app.modules.access.auth import get_human_principal
from app.modules.access.contracts import ActorContext, HumanPrincipal
from app.modules.access.dependencies import get_actor_context
from app.modules.ai_management.api import get_ai_management_service
from app.modules.ai_management.service import AiManagementService


BASE = "/api/v1/ai-management/roles"
REV = "b" * 64
ID = "ai-" + "a" * 32
WORK = "wf_" + "a" * 32
REQUEST = "req_" + "a" * 32


def app_client(upstream, *, super_account=True, token=False, configured=True):
    uid = uuid4()
    principal = HumanPrincipal(uid, "fixture", api_token_id=uuid4() if token else None)
    actor = ActorContext(uid, "fixture", None, None, "fixture", "all", is_super_account=super_account)
    config = Settings(runtime_environment="test", ai_directory_origin="https://fixture.test",
                      ai_directory_token=SecretStr("synthetic-service-key") if configured else None)
    app = create_app()
    app.dependency_overrides.update({
        get_human_principal: lambda: principal,
        get_actor_context: lambda: actor,
        get_ai_management_service: lambda: AiManagementService(config, transport=httpx.MockTransport(upstream)),
    })
    return TestClient(app)


def test_redacts_upstream_payloads_and_keeps_one_chat_target():
    calls = []

    def upstream(request):
        assert request.headers["Authorization"] == "Bearer synthetic-service-key"
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/roles"):
            return httpx.Response(200, json={"roles": [{
                "id": ID, "revision": REV, "window": 7, "name": "选品 AI", "accountName": "",
                "remark": "", "description": "fixture", "systems": "", "enabled": True,
                "api_key": "not-for-clients", "cookies": "not-for-clients",
                "work": {"state": "running", "updatedAt": 1, "body": "not-for-clients"},
            }]})
        if request.url.path.endswith("/history"):
            assert request.url.params["revision"] == REV
            assert request.url.params["before_seq"] == "21"
            return httpx.Response(200, json={"messages": [{"seq": 20, "role": "assistant", "text": "fixture reply"}],
                                             "next_before": 20, "has_more": True, "session_id": "not-for-clients"})
        return httpx.Response(202 if request.method == "POST" else 200,
                              json={"id": WORK, "status": "running", "session_id": "not-for-clients"})

    client = app_client(upstream)
    reports = [
        client.get(BASE),
        client.get(f"{BASE}/7/history", params={"revision": REV, "before_seq": 21}),
        client.post(f"{BASE}/7/messages", headers={"Origin": "http://testserver"},
                    json={"revision": REV, "request_id": REQUEST, "message": "fixture"}),
        client.get(f"{BASE}/7/messages/{WORK}", params={"revision": REV}),
    ]
    assert [item.status_code for item in reports] == [200, 200, 202, 200]
    assert reports[0].json()["connected"] is True
    assert reports[1].json()["messages"][0]["text"] == "fixture reply"
    assert all(item.headers["Cache-Control"] == "no-store" and "not-for-clients" not in item.text for item in reports)
    assert calls == [
        ("GET", "/api/admin/overview/roles"),
        ("GET", "/api/admin/overview/roles/7/history"),
        ("POST", "/api/admin/overview/roles/7/messages"),
        ("GET", f"/api/admin/overview/roles/7/messages/{WORK}"),
    ]


def test_privilege_and_origin_checks_precede_forwarding():
    def must_not_call(_):
        raise AssertionError("unexpected call")

    for client in [app_client(must_not_call, super_account=False), app_client(must_not_call, token=True)]:
        assert client.get(BASE).status_code == 403
    admin = app_client(must_not_call)
    command = {"revision": REV, "request_id": REQUEST, "message": "fixture"}
    url = f"{BASE}/7/messages"
    for origin in ["https://other.test", "https://[", "https://testserver@other.test"]:
        assert admin.post(url, headers={"Origin": origin}, json=command).status_code == 403
    assert admin.post(url, headers={"Origin": "http://testserver", "Sec-Fetch-Site": "cross-site"}, json=command).status_code == 403
    assert admin.post(url, json=command).status_code == 403
    assert admin.post(url, headers={"Origin": "http://testserver"}, json={**command, "revision": "wrong"}).status_code == 422
    assert app_client(must_not_call, configured=False).get(BASE).json() == {"connected": False, "roles": []}


def test_upstream_binding_change_and_an_outage_are_distinct():
    def upstream(request):
        if request.url.path.endswith("/roles"):
            return httpx.Response(502, text="private diagnostics")
        return httpx.Response(409, json={"error": {"code": "account_changed", "message": "private diagnostics"}})

    client = app_client(upstream)
    unavailable = client.get(BASE)
    changed = client.get(f"{BASE}/7/history", params={"revision": REV})
    assert unavailable.status_code == 503
    assert changed.status_code == 409
    assert "private diagnostics" not in unavailable.text + changed.text
