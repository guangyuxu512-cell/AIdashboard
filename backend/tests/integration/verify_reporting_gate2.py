"""Run on the integration DB; a fixed disposable DB is allowed for self-test."""
from datetime import UTC, datetime, timedelta
import logging
import secrets
import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, make_url, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_database_session
from app.main import create_app
from app.modules.api_tokens.models import ApiToken
from app.modules.api_tokens.service import ApiTokenService
from app.modules.reporting.database import get_reporting_session
from app.modules.reporting.models import ReportingEvent, ReportingSourceToken
from app.modules.users.models import User


def main():
    logging.disable(logging.CRITICAL)
    settings = get_settings()
    central = make_url(str(settings.database_url))
    reporting = make_url(str(settings.reporting_database_url))
    local_smoke = sys.argv[1:] == ["--feature-smoke"]
    expected = "control_center_feat_ai_reporting_gate2_smoke" if local_smoke else "control_center_integration"
    if central.database != expected or reporting.database != expected:
        raise RuntimeError("Gate 2 refuses any target other than control_center_integration")
    if local_smoke and (central.host != "127.0.0.1" or central.port != 55499):
        raise RuntimeError("Feature smoke requires its fixed isolated local PostgreSQL")
    engine = create_engine(central, pool_pre_ping=True)
    source, token_id, raw = "gate2-" + uuid4().hex, uuid4(), "ccai_" + secrets.token_urlsafe(40)
    with engine.connect() as connection:
        if connection.scalar(text("select current_database()")) != expected:
            raise RuntimeError("Actual database is not the integration database")
        connection.commit()
        outer = connection.begin()
        session = Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
        try:
            admin = session.scalar(select(User).where(User.is_super_account.is_(True), User.enabled.is_(True)))
            if admin is None:
                raise RuntimeError("Integration needs an existing active super account for authentication smoke")
            session.add(ApiToken(token_id=token_id, owner_user_id=admin.user_id, name="synthetic gate2",
                token_hash=ApiTokenService._hash(raw), permissions=["POST /api/v1/reporting/events", "GET /api/v1/reporting/events",
                    "GET /api/v1/reporting/group-actors"],
                team_ids=None, enabled=True))
            session.add(ReportingSourceToken(source=source, token_id=token_id))
            session.commit()
            app = create_app()
            def shared_session():
                yield session
            app.dependency_overrides[get_database_session] = shared_session
            app.dependency_overrides[get_reporting_session] = shared_session
            client = TestClient(app)  # Do not start production background lifespans.
            body = {"schemaVersion": "1.0", "eventId": str(uuid4()), "eventType": "item.result",
                "source": source, "occurredAt": datetime.now(UTC).isoformat(),
                "subject": {"type": "product", "id": "synthetic-gate2-product"}, "status": "completed"}
            headers = {"Authorization": "Bearer " + raw}
            assert client.post("/api/v1/reporting/events", json=body, headers=headers).status_code == 201
            assert client.post("/api/v1/reporting/events", json=body, headers=headers).status_code == 200
            assert client.post("/api/v1/reporting/events", json={**body, "source": "other"}, headers=headers).status_code == 403
            assert client.get("/api/v1/reporting/events", headers=headers, params={"source": source}).json()["total"] == 1
            now = datetime.now(UTC)
            group_body = {"schemaVersion": "1.0", "eventId": str(uuid4()), "eventType": "group.status",
                "source": source, "occurredAt": now.isoformat(), "subject": {"type": "group", "id": "synthetic-group"},
                "group": {"id": "synthetic-group"}, "actor": {"id": "synthetic-ai-a"}, "status": "working",
                "detail": {"stateSequence": 1, "leaseUntil": (now + timedelta(seconds=120)).isoformat()}}
            assert client.post("/api/v1/reporting/events", json=group_body, headers=headers).status_code == 201
            other_actor = {**group_body, "eventId": str(uuid4()), "actor": {"id": "synthetic-ai-b"}}
            assert client.post("/api/v1/reporting/events", json=other_actor, headers=headers).status_code == 201
            finished = {**group_body, "eventId": str(uuid4()), "status": "completed",
                        "detail": {**group_body["detail"], "stateSequence": 2}}
            assert client.post("/api/v1/reporting/events", json=finished, headers=headers).status_code == 201
            assert client.post("/api/v1/reporting/events", json=group_body, headers=headers).status_code == 200
            stale = {**group_body, "eventId": str(uuid4())}
            assert client.post("/api/v1/reporting/events", json=stale, headers=headers).status_code == 409
            group_list = client.get("/api/v1/reporting/group-actors", headers=headers,
                                    params={"source": source, "groupId": "synthetic-group"})
            assert group_list.status_code == 200 and group_list.json()["total"] == 2
            assert {item["event"]["status"] for item in group_list.json()["items"]} == {"working", "completed"}
            assert client.get("/api/v1/reporting/group-actors", headers=headers,
                              params={"source": "other"}).status_code == 403
            client.close()
        finally:
            session.close()
            outer.rollback()
    with engine.connect() as connection:
        count = connection.scalar(select(func.count()).select_from(ReportingEvent).where(ReportingEvent.source == source))
        tokens = connection.scalar(select(func.count()).select_from(ApiToken).where(ApiToken.token_id == token_id))
        bindings = connection.scalar(select(func.count()).select_from(ReportingSourceToken).where(ReportingSourceToken.source == source))
        if count != 0 or tokens != 0 or bindings != 0:
            raise RuntimeError("Synthetic Gate 2 records were not rolled back")
    engine.dispose()
    print("integration authenticated API, source scope, group actor status, idempotency and transaction rollback: PASS")


if __name__ == "__main__":
    main()
