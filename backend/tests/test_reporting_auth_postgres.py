"""Real Token Manager authentication across two isolated PostgreSQL databases."""
import os
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url, select, text
from sqlalchemy.orm import Session

from app.main import create_app
from app.modules.human_auth.models import HumanSession
from app.modules.human_auth.service import HumanAuthService
from app.modules.users.models import User


pytestmark = pytest.mark.integration


def test_real_admin_token_source_scope_and_revocation(monkeypatch):
    if not os.environ.get("BACKEND_DATABASE_URL") or not os.environ.get("BACKEND_REPORTING_DATABASE_URL"):
        pytest.skip("dedicated central and reporting PostgreSQL URLs are required")
    central = make_url(os.environ["BACKEND_DATABASE_URL"])
    reporting = make_url(os.environ["BACKEND_REPORTING_DATABASE_URL"])
    assert central.host == reporting.host == "127.0.0.1" and central.port == reporting.port == 55499
    assert central.database == "control_center_feat_ai_reporting_auth_20261202"
    assert reporting.database == "control_center_feat_ai_reporting_20261202"
    engine = create_engine(central)
    session_token = secrets.token_urlsafe(40)
    with Session(engine) as session:
        assert session.scalar(text("select current_database()")) == central.database
        user = session.scalar(select(User).where(User.is_super_account.is_(True)))
        if user is None:
            user = User(display_name="isolated test admin", enabled=True, is_super_account=True)
            session.add(user)
            session.flush()
        session.add(HumanSession(user_id=user.user_id, token_hash=HumanAuthService.hash_token(session_token),
                                 expires_at=datetime.now(UTC) + timedelta(hours=1)))
        session.commit()
    source = "auth-test-" + uuid4().hex
    app = create_app()
    with TestClient(app) as client:
        client.cookies.set("siyu_human_session", session_token)
        token_response = client.post("/api/v1/api-tokens", json={
            "name": "isolated reporting test", "permissions": ["POST /api/v1/reporting/events", "GET /api/v1/reporting/events",
                "GET /api/v1/reporting/group-collections/watermark", "GET /api/v1/reporting/group-collections/snapshots/{sequence}",
                "GET /api/v1/reporting/group-collections", "GET /api/v1/reporting/groups",
                "GET /api/v1/reporting/group-actors"],
            "team_ids": None, "enabled": True, "recoverable": False,
        })
        assert token_response.status_code == 201
        route = '/api/v1/reporting/inspection'
        reader = client.post('/api/v1/api-tokens', json={
            'name':'isolated inspection', 'permissions':['GET ' + route],
            'team_ids':None, 'enabled':True, 'recoverable':False,
        })
        assert reader.status_code == 201
        read_auth = {'Authorization':'Bearer ' + reader.json()['value']}
        response = client.get(route, headers=read_auth)
        assert response.status_code == 200
        assert response.json()['devices'] == [] and response.json()['settled'] == []
        assert response.json()['gaps']['operations'] == 'not_configured'
        assert client.get('/api/v1/reporting/logs', headers=read_auth).status_code == 403
        assert client.post('/api/v1/reporting/events', headers=read_auth, json={}).status_code == 403
        uid = reader.json()['token']['token_id']
        assert client.patch(f'/api/v1/api-tokens/{uid}/enabled', json={'enabled':False}).status_code == 200
        assert client.get(route, headers=read_auth).status_code == 401
        token_id = token_response.json()["token"]["token_id"]
        auth = {"Authorization": "Bearer " + token_response.json()["value"]}
        assert client.get(route, headers=auth).status_code == 403
        body = {"schemaVersion": "1.0", "eventId": str(uuid4()), "eventType": "item.result",
                "source": source, "occurredAt": "2026-12-02T10:00:00+08:00",
                "subject": {"type": "product", "id": "real-auth-test"}, "status": "completed"}
        assert client.post("/api/v1/reporting/events", headers=auth, json=body).status_code == 403
        assert client.put(f"/api/v1/reporting/sources/{source}/tokens/{token_id}", headers=auth).status_code == 403
        assert client.put(f"/api/v1/reporting/sources/{source}/tokens/{token_id}").status_code == 200
        assert client.post("/api/v1/reporting/events", headers=auth, json={**body, "source": "other-source"}).status_code == 403
        assert client.post("/api/v1/reporting/events", headers=auth, json=body).status_code == 201
        assert client.post("/api/v1/reporting/events", headers=auth, json=body).status_code == 200
        assert client.get("/api/v1/reporting/events", headers=auth, params={"source": source}).json()["total"] == 1
        group_state = {**body, "eventId": str(uuid4()), "eventType": "group.status", "status": "working",
            "subject": {"type": "group", "id": "group-a"}, "group": {"id": "group-a"},
            "actor": {"id": "self-reported-ai"}, "detail": {
                "stateSequence": 1, "leaseUntil": "2026-12-02T10:02:00+08:00"}}
        assert client.post("/api/v1/reporting/events", headers=auth, json=group_state).status_code == 201
        assert client.get("/api/v1/reporting/group-actors", headers=auth).status_code == 403
        assert client.get("/api/v1/reporting/group-actors", headers=auth,
                          params={"source": "other-source"}).status_code == 403
        assert client.get("/api/v1/reporting/group-actors", headers=auth,
                          params={"source": source, "groupId": "group-a", "actorId": "self-reported-ai"}).json()["total"] == 1
        params = {"source": source, "collection": "product-groups"}
        part = {**body, "eventId": str(uuid4()), "eventType": "group.snapshot", "status": "observed",
                "subject": {"type": "group_collection", "id": "product-groups"},
                "detail": {"snapshotId": "isolated-snapshot", "snapshotSequence": 7, "partIndex": 0,
                           "partCount": 2, "groups": [{"id": "g1", "name": "组", "productCount": 5}]}}
        assert client.post("/api/v1/reporting/events", headers=auth, json=part).status_code == 201
        water = client.get("/api/v1/reporting/group-collections/watermark", headers=auth, params=params).json()
        assert water["maxSnapshotSequence"] == 7 and water["maxSnapshotId"] == "isolated-snapshot"
        assert water["currentSnapshotSequence"] is None
        detail = client.get("/api/v1/reporting/group-collections/snapshots/7", headers=auth, params=params).json()
        assert detail["receivedParts"] == [{"partIndex": 0, "eventId": part["eventId"]}]
        assert client.get("/api/v1/reporting/group-collections/watermark", headers=auth,
                          params={**params, "source": "other-source"}).status_code == 403
        second = {**part, "eventId": str(uuid4()), "detail": {**part["detail"], "partIndex": 1, "groups": []}}
        assert client.post("/api/v1/reporting/events", headers=auth, json=second).status_code == 201
        assert client.get("/api/v1/reporting/groups", headers=auth, params=params).json()["total"] == 1
        water = client.get("/api/v1/reporting/group-collections/watermark", headers=auth, params=params).json()
        assert water["currentSnapshotSequence"] == 7
        assert client.get("/api/v1/reporting/sources/audit", headers=auth, params={"source": source}).status_code == 403
        assert client.delete(f"/api/v1/reporting/sources/{source}/tokens/{token_id}").status_code == 204
        audit = client.get("/api/v1/reporting/sources/audit", params={"source": source}).json()
        assert {item["action"] for item in audit} == {"bind", "revoke"}
        assert client.post("/api/v1/reporting/events", headers=auth, json=body).status_code == 403
        assert client.patch(f"/api/v1/api-tokens/{token_id}/enabled", json={"enabled": False}).status_code == 200
        assert client.post("/api/v1/reporting/events", headers=auth, json=body).status_code == 401
        from app.core.config import get_settings
        monkeypatch.setattr(get_settings(), "reporting_logs_enabled", True)
        _check_log_permissions(client, body)
    engine.dispose()


def _check_log_permissions(client, business_event):
    logs = "/api/v1/reporting/logs"
    stats = logs + "/summary"

    def grant(permission, source):
        created = client.post("/api/v1/api-tokens", json={
            "name": "isolated log test " + uuid4().hex[:8], "permissions": [permission],
            "team_ids": None, "enabled": True, "recoverable": False,
        })
        assert created.status_code == 201
        token_id = created.json()["token"]["token_id"]
        route = f"/api/v1/reporting/sources/{source}/tokens/{token_id}"
        assert client.put(route).status_code == 200
        return {"Authorization": "Bearer " + created.json()["value"]}, route

    for source, other in (("operations-center", "product-library"), ("product-library", "operations-center")):
        auth, route = grant("POST " + logs, source)
        payload = dict(source=source, eventId=str(uuid4()), schemaVersion="1.0", occurredAt=datetime.now(UTC).isoformat(),
                       level="warning", category="interface", eventType="http.slow", httpStatus=200)
        assert client.post(logs, headers=auth, json=payload).status_code == 201
        assert client.post(logs, headers=auth, json=payload).status_code == 200
        assert client.post(logs, headers=auth, json=dict(payload, source=other)).status_code == 403
        assert client.post("/api/v1/reporting/events", headers=auth,
                           json=dict(business_event, source=source)).status_code == 403
        assert client.get(logs, headers=auth).status_code == 403
        assert client.get(stats, headers=auth, params=dict(source=source)).status_code == 403
        reader, summary_route = grant("GET " + stats, source)
        assert client.get(stats, headers=reader, params=dict(source=source)).status_code == 200
        assert client.get(stats, headers=reader, params=dict(source=other)).status_code == 403
        assert client.get(logs, headers=reader).status_code == 403
        assert client.post(logs, headers=reader, json=payload).status_code == 403
        assert client.delete(summary_route).status_code == 204
        assert client.delete(route).status_code == 204
        assert client.post(logs, headers=auth, json=payload).status_code == 403
    assert client.get(logs).status_code == 200
