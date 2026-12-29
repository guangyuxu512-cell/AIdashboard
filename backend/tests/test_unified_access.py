import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.main import create_app
from app.modules.human_auth.models import HumanSession
from app.modules.human_auth.service import HumanAuthService
from app.modules.token_management.api import get_token_management_service
from app.modules.token_management.unified import effective, value_for
from app.modules.users.models import User


def grant(*rights, scope=None):
    return {"permissions": list(rights), "scope": scope}


def test_parent_shrink_intersects_each_area_independently():
    parent = SimpleNamespace(enabled=True, delegate=True, revoked_at=None, expires_at=None,
                             grants={"listing": grant("task.read", scope=["new", "kept"])})
    child = {"operations": grant("collection.read"), "listing": grant("task.read", "task.create", scope=["old", "kept"])}
    assert effective(child, parent) == {"listing": grant("task.read", scope=["kept"])}
    parent.enabled = False
    assert not effective(child, parent)
    parent.enabled, parent.expires_at = True, datetime.now(UTC) - timedelta(seconds=1)
    assert not effective(child, parent)


def test_key_format_and_namespace():
    one, two = uuid4(), uuid4()
    secret = secrets.token_hex(32)
    assert len(value_for(one, secret)) == 48
    assert value_for(one, secret) != value_for(two, secret)


ADMIN = "/api/v1/token-management/unified"
SUB = "/api/v1/ai/children"
ME = "/api/v1/ai/me"


@pytest.fixture
def environment(monkeypatch):
    url = os.environ.get("UNIFIED_TEST_URL")
    if not url:
        pytest.skip("explicit isolated PostgreSQL is required")
    target = make_url(url)
    assert os.environ.get("BACKEND_DATABASE_URL") == url
    assert target.host == "127.0.0.1" and target.database in {
        "control_center_feat_unified", "control_center_integration", "control_center_feat_unified_restore", "control_center_ci",
    }
    monkeypatch.setenv("BACKEND_DATABASE_URL", url)
    monkeypatch.setenv("BACKEND_API_TOKEN_RECOVERY_KEY", secrets.token_hex(32))
    get_settings.cache_clear()
    engine = create_engine(target)
    raw = secrets.token_urlsafe(35)
    with Session(engine) as db:
        owner = db.scalar(select(User).where(User.is_super_account.is_(True)))
        if not owner:
            owner = User(display_name="隔离管理员", enabled=True, is_super_account=True)
            db.add(owner)
            db.flush()
        db.add(HumanSession(user_id=owner.user_id, token_hash=HumanAuthService.hash_token(raw),
                            expires_at=datetime.now(UTC) + timedelta(hours=1)))
        db.commit()
    app = create_app()
    available = {
        "operations": ["collection.read", "collection.submit", "collection.worker", "token.create"],
        "product": ["product.read", "group.read"],
        "listing": ["window.read", "task.read"],
    }

    class Bridge:
        async def forward(self, service, method, path, body):
            assert method == "GET" and not body
            data = {"items": [{"id": v, "canGrant": True} for v in available[service]], "groupIds": None}
            if path == "listing/admin/windows":
                data = {"windows": [{"windowId": v * 32} for v in "ab"]}
            if path == "api/v1/product-groups":
                data = {"groups": [{"groupId": group}]}
            return Response(json.dumps(data), media_type="application/json")

    group = str(uuid4())
    app.dependency_overrides[get_token_management_service] = Bridge
    with TestClient(app) as client:
        client.cookies.set("siyu_human_session", raw)
        client.headers["Origin"] = "http://testserver"
        yield client, group
    engine.dispose()
    get_settings.cache_clear()


def auth(reply):
    assert reply.status_code == 201
    return {"Authorization": "Bearer " + reply.json()["value"]}


def command(name, grants, delegate=False):
    return {"name": name, "requestId": uuid4().hex, "grants": grants, "delegate": delegate}


@pytest.mark.integration
def test_shared_issue_edit_authority_boundaries_and_old_key(environment):
    client, group = environment
    grants = {"centre": grant("GET /api/v1/devices"),
              "operations": grant("collection.read", "collection.submit"),
              "product": grant("product.read", scope=[group]),
              "listing": grant("window.read", scope=["a" * 32])}
    old = auth(client.post("/api/v1/api-tokens", json={"name": "既有", "permissions": grants["centre"]["permissions"]}))
    assert client.get("/api/v1/devices", headers=old).status_code == 200
    cmd = command("大总管", grants, True)
    issued = client.post(ADMIN, json=cmd)
    manager = auth(issued)
    record = issued.json()["record"]
    assert manager == auth(client.post(ADMIN, json=cmd))
    assert client.post(ADMIN, json={**cmd, "name": "异内容"}).status_code == 409
    assert client.get(ADMIN, headers=manager).status_code == 403
    assert client.get(ME).status_code == 401
    assert client.get("/api/v1/ai", headers=manager).status_code == 200
    assert client.get("/api/v1/devices", headers=manager).status_code == 200
    assert client.get("/api/v1/tasks", headers=manager).status_code == 403
    for area in grants:
        response = client.get(ME, params={"service": area}, headers=manager)
        assert response.status_code == 200 and response.json()["scope"] == grants[area]["scope"]
    for scope in (None, ["b" * 32]):
        assert client.post(SUB, headers=manager, json=command("越界", {
            "listing": grant("window.read", scope=scope)})).status_code == 403
    for right in ("collection.worker", "token.create"):
        assert client.post(ADMIN, json=command("越权", {"operations": grant(right)})).status_code == 403
    assert client.post(ADMIN, json=command("旧通道", {"collector": grant("task.read")})).status_code == 422
    assert client.post(SUB, headers=manager, json=command("再分", grants, True)).status_code == 403
    child_cmd = command("下属", grants)
    reply = client.post(SUB, json=child_cmd, headers=manager)
    child = auth(reply)
    entry = reply.json()["record"]
    assert client.get(SUB, headers=child).status_code == 403
    sibling = auth(client.post(ADMIN, json=command("另一总管", grants, True)))
    assert client.post(SUB, headers=sibling, json=child_cmd).status_code == 409
    endpoint = f"{SUB}/{entry['id']}/reveal?revision={entry['revision']}"
    assert client.post(endpoint, headers=sibling).status_code == 404
    assert client.post(endpoint, headers=manager).json()["value"] == reply.json()["value"]
    assert "value" not in client.get(SUB, headers=manager).json()["items"][0]
    url = ADMIN + "/" + record["id"]
    change = dict(name="改权", revision=record["revision"], grants={"operations": grant("collection.read")}, delegate=True)
    updated = client.patch(url, json=change)
    assert updated.status_code == 200
    assert client.patch(url, json=change).status_code == 409
    assert client.get(ME, headers=child).json()["grants"] == change["grants"]
    assert client.get(ME + "?service=listing", headers=child).status_code == 403
    revision = updated.json()["revision"]
    for action, status in [("pause", 401), ("resume", 200), ("revoke", 401)]:
        changed = client.post(url + "/" + action, params={"revision": revision})
        assert changed.status_code == 200
        revision = changed.json()["revision"]
        assert client.get(ME, headers=child).status_code == status
    assert client.get("/api/v1/devices", headers=old).status_code == 200
