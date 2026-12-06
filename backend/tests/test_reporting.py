from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from fastapi import Response
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import create_app
from app.modules.access.contracts import HumanPrincipal
from app.modules.api_tokens.catalog import permissions_catalog
from app.modules.reporting.api import WRITE_PERMISSION, authorize_source, get_reporting_principal
from app.modules.reporting.database import ReportingBase, get_reporting_session
from app.modules.reporting.exceptions import ReportingConflict, ReportingForbidden, ReportingTokenInvalid
from app.modules.reporting.models import ReportingSourceToken
from app.modules.reporting.schemas import EventCreate
from app.modules.reporting.service import ReportingService


def event(**changes):
    body = {
        "schemaVersion": "1.0", "eventId": str(uuid4()), "eventType": "item.result",
        "source": "product-library", "occurredAt": "2026-12-02T00:01:00+08:00",
        "subject": {"type": "product", "id": "internal-1", "externalId": "3856577486943027576"},
        "group": {"id": "group-1", "name": "待处理"}, "taskId": "task-1",
        "attemptId": "attempt-1", "actor": None, "status": "completed",
        "detail": {"targetGroupId": None, "routingState": "pending"},
    }
    body.update(changes)
    return body


@pytest.fixture
def store():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    ReportingBase.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    token_id = uuid4()
    with factory() as session:
        session.add(ReportingSourceToken(source="product-library", token_id=token_id))
        session.commit()
    yield factory, token_id
    engine.dispose()


def test_contract_rejects_naive_time_secrets_and_invalid_transitions():
    assert EventCreate.model_validate(event(group=None)).subject.external_id == "3856577486943027576"
    with pytest.raises(ValidationError):
        EventCreate.model_validate(event(occurredAt="2026-12-02T00:00:00"))
    with pytest.raises(ValidationError):
        EventCreate.model_validate(event(detail={"nested": [{"Cookie": "private"}]}))
    with pytest.raises(ValidationError):
        EventCreate.model_validate(event(eventType="item.routing", status="failed", detail={"targetGroupId": "g"}))
    with pytest.raises(ValidationError):
        EventCreate.model_validate(event(eventType="work.status", detail={"stateSequence": True}))
    with pytest.raises(ValidationError):
        EventCreate.model_validate(event(eventType="work.status", detail={"leaseUntil": "2026-12-02T00:00:00"}))


def test_deduplicate_conflict_and_isolate_source(store):
    factory, token_id = store
    data = EventCreate.model_validate(event())
    with factory() as session:
        service = ReportingService(session)
        row, duplicate = service.ingest(data, token_id)
        assert not duplicate
        assert row.producer_token_id == token_id
        assert "action" not in row.payload and "shopId" not in row.payload
        second, duplicate = service.ingest(data, token_id)
        assert duplicate and second.accepted_at == row.accepted_at
        another = uuid4()
        session.add(ReportingSourceToken(source="product-library", token_id=another))
        session.commit()
        second, duplicate = service.ingest(data, another)
        assert duplicate and second.producer_token_id == token_id
        with pytest.raises(ReportingConflict):
            service.ingest(data.model_copy(update={"status": "failed"}), token_id)
        with pytest.raises(ReportingForbidden):
            service.ingest(data.model_copy(update={"source": "operations"}), token_id)


def test_result_and_routing_are_not_double_counted_and_china_day(store):
    factory, token_id = store
    with factory() as session:
        service = ReportingService(session)
        data = event()
        service.ingest(EventCreate.model_validate(data), token_id)
        service.ingest(EventCreate.model_validate(event(eventType="item.routing", status="completed",
            detail={"targetGroupId": "next"})), token_id)
        service.ingest(EventCreate.model_validate(event(eventId=str(uuid4()), subject={"type": "product", "id": "later"},
            occurredAt="2026-12-01T23:59:59+08:00")), token_id)
        rows, total = service.daily_summary(datetime(2026, 12, 2).date(), None)
        assert total == 1 and len(rows) == 1 and rows[0][6:] == (1, 1)


def test_latest_work_uses_sequence_not_clock_and_keeps_same_group_workers(store):
    factory, token_id = store
    with factory() as session:
        service = ReportingService(session)
        first = event(eventType="work.status", status="working", detail={"stateSequence": 1})
        last = event(eventType="work.status", status="completed", detail={"stateSequence": 2},
                     occurredAt="2026-12-01T23:01:00+08:00")
        other = event(eventType="work.status", status="working", taskId="task-2", detail={"stateSequence": 1})
        for data in (last, other, first):
            service.ingest(EventCreate.model_validate(data), token_id)
        rows, total = service.repository.latest_work("product-library", "group-1", 1, 20)
        assert total == 2
        assert {r.task_id: r.status for r in rows} == {"task-1": "completed", "task-2": "working"}
        conflicting_sequence = event(eventType="work.status", status="failed", detail={"stateSequence": 2})
        with pytest.raises(ReportingConflict):
            service.ingest(EventCreate.model_validate(conflicting_sequence), token_id)


def test_api_receipts_queries_and_expired_lease(store):
    factory, token_id = store
    app = create_app()
    app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
        user_id=uuid4(), display_name="test", api_token_id=token_id,
    )
    def session_override():
        with factory() as session:
            yield session
    app.dependency_overrides[get_reporting_session] = session_override
    with TestClient(app, raise_server_exceptions=True) as client:
        body = event()
        first = client.post("/api/v1/reporting/events", json=body)
        assert first.status_code == 201 and first.json()["duplicate"] is False
        retry = client.post("/api/v1/reporting/events", json=body)
        assert retry.status_code == 200 and retry.json()["duplicate"] is True
        assert client.post("/api/v1/reporting/events", json={**body, "status": "failed"}).status_code == 409
        invalid = client.post("/api/v1/reporting/events", json={**body, "detail": {"Cookie": "synthetic-private-value"}})
        assert invalid.status_code == 422 and "synthetic-private-value" not in invalid.text
        old_lease = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
        work = event(eventType="work.status", status="working", detail={"stateSequence": 1, "leaseUntil": old_lease})
        assert client.post("/api/v1/reporting/events", json=work).status_code == 201
        snapshot = client.get("/api/v1/reporting/work").json()
        assert snapshot["items"][0]["leaseState"] == "expired"
        assert snapshot["items"][0]["event"]["status"] == "working"
        summary = client.get("/api/v1/reporting/summary", params={"date": "2026-12-02"}).json()
        assert summary["items"][0]["distinctSubjects"] == 1


def test_anonymous_request_rejected_before_database_access():
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/api/v1/reporting/events").status_code == 401


def test_action_and_shop_totals_are_separate(store):
    factory, token = store
    with factory() as session:
        service = ReportingService(session)
        for action, shop in (("product.list", "shop-a"), ("product.list", "shop-b"),
                             ("sourcing.match", None)):
            data = event(action=action, shopId=shop)
            service.ingest(EventCreate.model_validate(data), token)
        rows, total = service.daily_summary(datetime(2026, 12, 2).date(), "product-library")
        assert total == 3
        assert {(r[2], r[3], r[6]) for r in rows} == {
            ("product.list", "shop-a", 1), ("product.list", "shop-b", 1), ("sourcing.match", None, 1),
        }


def test_permissions_catalog_and_source_binding(store):
    factory, token_id = store
    catalog = {entry["id"] for entry in permissions_catalog(create_app())}
    assert WRITE_PERMISSION in catalog
    assert "GET /api/v1/reporting/work" in catalog
    assert "GET /api/v1/reporting/group-actors" in catalog
    assert "PUT /api/v1/reporting/sources/{source}/tokens/{token_id}" not in catalog
    token = SimpleNamespace(enabled=True, revoked_at=None, expires_at=None, team_ids=None, permissions=[WRITE_PERMISSION])
    central = SimpleNamespace(get=lambda model, value: token)
    admin = SimpleNamespace(user_id=uuid4())
    with factory() as session:
        result = authorize_source("operations", token_id, Response(), admin, central, session)
        assert result.source == "operations"
        # Explicit source binding is required, even for a token with the route permission.
        assert ReportingService(session).repository.authorized("operations", token_id)
        assert not ReportingService(session).repository.authorized("another-source", token_id)
        token.team_ids = [str(uuid4())]
        with pytest.raises(ReportingTokenInvalid):
            authorize_source("another-source", token_id, Response(), admin, central, session)
        token.team_ids = None
        token.permissions = []
        with pytest.raises(ReportingTokenInvalid):
            authorize_source("another-source", token_id, Response(), admin, central, session)


def test_team_scoped_token_rejected_from_global_view():
    principal = HumanPrincipal(user_id=uuid4(), display_name="test", api_token_id=uuid4(), api_team_ids=(uuid4(),))
    with pytest.raises(ReportingForbidden):
        get_reporting_principal(principal, None)


def test_event_cursor_does_not_repeat_when_new_rows_arrive(store):
    factory, token_id = store
    app = create_app()
    app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
        user_id=uuid4(), display_name="test", api_token_id=token_id,
    )
    def session_override():
        with factory() as session:
            yield session
    app.dependency_overrides[get_reporting_session] = session_override
    with TestClient(app) as client:
        for i in range(5):
            assert client.post("/api/v1/reporting/events", json=event(
                eventId=f"cursor-{i}", occurredAt=f"2026-12-02T00:00:0{i}+08:00",
            )).status_code == 201
        first = client.get("/api/v1/reporting/events", params={"pageSize": 2}).json()
        assert first["nextCursor"]
        assert client.post("/api/v1/reporting/events", json=event(
            eventId="newer", occurredAt="2026-12-02T00:00:10+08:00",
        )).status_code == 201
        second = client.get("/api/v1/reporting/events", params={"pageSize": 2, "cursor": first["nextCursor"]}).json()
        first_ids = {item["event"]["eventId"] for item in first["items"]}
        second_ids = {item["event"]["eventId"] for item in second["items"]}
        assert not first_ids & second_ids and "newer" not in second_ids
        assert client.get("/api/v1/reporting/events", params={"cursor": "not-a-cursor"}).status_code == 422


def test_ai_presence_is_separate_from_product_work_and_cannot_go_backwards(store):
    factory, token = store
    with factory() as session:
        service = ReportingService(session)
        common = {"eventType": "actor.status", "subject": {"type": "actor", "id": "muse-1"},
                  "actor": {"id": "muse-1", "name": "选品"}, "taskId": None}
        idle = event(**common, status="idle", detail={"stateSequence": 2})
        old = event(**common, status="working", detail={"stateSequence": 1})
        service.ingest(EventCreate.model_validate(idle), token)
        service.ingest(EventCreate.model_validate(old), token)
        actors, total = service.repository.latest_actors("product-library", 1, 20)
        work, work_total = service.repository.latest_work("product-library", None, 1, 20)
        assert total == 1 and actors[0].status == "idle" and work_total == 0 and not work
        with pytest.raises(ValidationError):
            EventCreate.model_validate(event(eventType="actor.status", subject={"type": "actor", "id": "a"},
                actor={"id": "different"}, status="idle"))


def test_actor_sequence_mode_conflicts_are_not_acknowledged_as_current(store):
    factory, token = store
    with factory() as session:
        service = ReportingService(session)
        common = {"eventType": "actor.status", "subject": {"type": "actor", "id": "muse-1"},
                  "actor": {"id": "muse-1", "name": "AI"}, "taskId": None}
        started = EventCreate.model_validate(event(**common, status="working", detail={"stateSequence": 1}))
        service.ingest(started, token)
        missing_sequence = EventCreate.model_validate(event(
            **common, status="completed", detail={}, occurredAt="2026-12-02T00:02:00+08:00"))
        with pytest.raises(ReportingConflict):
            service.ingest(missing_sequence, token)
        assert service.repository.get_event("product-library", missing_sequence.event_id) is None
        assert service.ingest(started, token)[1] is True  # original lost ACK
        complete = EventCreate.model_validate(event(
            **common, status="completed", detail={"stateSequence": 2}, occurredAt="2026-12-02T00:02:00+08:00"))
        service.ingest(complete, token)
        assert service.repository.latest_actors("product-library", 1, 20)[0][0].status == "completed"


def test_old_sequenced_actor_event_cannot_override_newer_unsequenced_state(store):
    factory, token = store
    with factory() as session:
        service = ReportingService(session)
        common = {"eventType": "actor.status", "subject": {"type": "actor", "id": "muse-1"},
                  "actor": {"id": "muse-1", "name": "AI"}, "taskId": None}
        service.ingest(EventCreate.model_validate(event(
            **common, status="completed", detail={}, occurredAt="2026-12-02T00:03:00+08:00")), token)
        service.ingest(EventCreate.model_validate(event(
            **common, status="working", detail={"stateSequence": 1}, occurredAt="2026-12-02T00:02:00+08:00")), token)
        assert service.repository.latest_actors("product-library", 1, 20)[0][0].status == "completed"
        service.ingest(EventCreate.model_validate(event(
            **common, status="working", detail={"stateSequence": 2}, occurredAt="2026-12-02T00:04:00+08:00")), token)
        assert service.repository.latest_actors("product-library", 1, 20)[0][0].status == "working"


def test_actor_sequence_conflict_is_visible_via_http(store):
    factory, token = store
    app = create_app()
    app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
        user_id=uuid4(), display_name="test", api_token_id=token)
    def session_override():
        with factory() as session:
            yield session
    app.dependency_overrides[get_reporting_session] = session_override
    common = {"eventType": "actor.status", "subject": {"type": "actor", "id": "muse-1"},
              "actor": {"id": "muse-1", "name": "AI"}, "taskId": None}
    with TestClient(app) as client:
        assert client.post("/api/v1/reporting/events", json=event(
            **common, status="working", detail={"stateSequence": 1})).status_code == 201
        assert client.post("/api/v1/reporting/events", json=event(
            **common, status="completed", detail={}, occurredAt="2026-12-02T00:02:00+08:00")).status_code == 409
        response = client.get("/api/v1/reporting/actors", params={"sortBy": "identity"})
        assert response.headers["x-reporting-sort"] == "identity"
        assert response.json()["items"][0]["event"]["status"] == "working"
        assert response.json()["items"][0]["event"]["taskId"] is None


def test_identity_sort_header_is_available_to_authorized_cross_origin_ui(store, monkeypatch):
    from app.core.config import Settings
    factory, token = store
    settings = Settings(runtime_environment="test", cors_allowed_origins=["https://overview.example.test"])
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    app = create_app()
    app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
        user_id=uuid4(), display_name="test", api_token_id=token)
    def session_override():
        with factory() as session:
            yield session
    app.dependency_overrides[get_reporting_session] = session_override
    with TestClient(app) as client:
        response = client.get("/api/v1/reporting/actors", params={"sortBy": "identity"},
                              headers={"Origin": "https://overview.example.test"})
        assert response.status_code == 200 and response.headers["x-reporting-sort"] == "identity"
        assert "x-reporting-sort" in response.headers["access-control-expose-headers"].lower()


def group_actor_event(group_id="group-a", actor_id="ai-a", sequence=1, status="working", event_id=None):
    return EventCreate.model_validate(event(
        eventId=event_id or str(uuid4()), eventType="group.status", status=status,
        subject={"type": "group", "id": group_id}, group={"id": group_id, "name": "测试组"},
        actor={"id": actor_id, "name": "自报 AI"}, taskId=None, attemptId=None,
        occurredAt="2026-12-02T00:01:00+08:00",
        detail={"stateSequence": sequence, "leaseUntil": "2026-12-02T00:03:00+08:00"},
    ))


def test_group_actor_state_is_explicit_and_lease_is_bounded():
    data = group_actor_event()
    body = data.model_dump(mode="json", by_alias=True, exclude_unset=True)
    for change in (
        {"actor": None},
        {"group": {"id": "different"}},
        {"subject": {"type": "product", "id": "group-a"}},
        {"detail": {"stateSequence": 1}},
        {"detail": {"stateSequence": True, "leaseUntil": "2026-12-02T00:03:00+08:00"}},
        {"detail": {"stateSequence": 1, "leaseUntil": "2026-12-02T00:01:29+08:00"}},
        {"detail": {"stateSequence": 1, "leaseUntil": "2026-12-02T01:01:01+08:00"}},
    ):
        with pytest.raises(ValidationError):
            EventCreate.model_validate({**body, **change})


def test_group_actor_states_are_independent_and_old_unknown_events_conflict(store):
    factory, token = store
    with factory() as session:
        service = ReportingService(session)
        first = group_actor_event(sequence=1)
        service.ingest(first, token)
        service.ingest(group_actor_event(sequence=4, status="completed"), token)
        service.ingest(group_actor_event(actor_id="ai-b"), token)
        service.ingest(group_actor_event(group_id="group-b"), token)
        # A lost acknowledgement can be retried after a newer status arrived.
        assert service.ingest(first, token)[1] is True
        with pytest.raises(ReportingConflict):
            service.ingest(group_actor_event(sequence=2), token)
        with pytest.raises(ReportingConflict):
            service.ingest(group_actor_event(sequence=4, status="failed"), token)
        group_rows, total = service.repository.latest_group_actors("product-library", "group-a", None, 1, 20)
        assert total == 2 and {row.status for row in group_rows} == {"completed", "working"}
        ai_rows, total = service.repository.latest_group_actors("product-library", None, "ai-a", 1, 20)
        assert total == 2 and {row.group_id for row in ai_rows} == {"group-a", "group-b"}


def test_group_actor_api_requires_source_scope_and_keeps_expired_status(store):
    factory, token = store
    app = create_app()
    app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
        user_id=uuid4(), display_name="test", api_token_id=token,
    )
    def session_override():
        with factory() as session:
            yield session
    app.dependency_overrides[get_reporting_session] = session_override
    with TestClient(app) as client:
        payload = group_actor_event().model_dump(mode="json", by_alias=True, exclude_unset=True)
        assert client.post("/api/v1/reporting/events", json=payload).status_code == 201
        assert client.get("/api/v1/reporting/group-actors").status_code == 403
        assert client.get("/api/v1/reporting/group-actors", params={"source": "other"}).status_code == 403
        result = client.get("/api/v1/reporting/group-actors", params={
            "source": "product-library", "groupId": "group-a", "actorId": "ai-a",
        })
        assert result.status_code == 200
        assert result.json()["total"] == 1 and result.json()["items"][0]["leaseState"] == "expired"
        # SQLite strips timezone information, so the API must restore its UTC
        # offset before a browser interprets the accepted time in local time.
        accepted = datetime.fromisoformat(result.json()["items"][0]["acceptedAt"])
        assert accepted.utcoffset() == timedelta(0)
        assert result.json()["items"][0]["event"]["status"] == "working"


def test_identity_sorted_pages_stay_stable_when_a_group_status_changes(store):
    factory, token = store
    app = create_app()
    app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
        user_id=uuid4(), display_name="test", api_token_id=token)
    def session_override():
        with factory() as session:
            yield session
    app.dependency_overrides[get_reporting_session] = session_override
    with TestClient(app) as client:
        for group in ("a", "b", "c"):
            assert client.post("/api/v1/reporting/events", json=group_actor_event(group_id=group).model_dump(
                mode="json", by_alias=True, exclude_unset=True)).status_code == 201
        params = {"source": "product-library", "pageSize": 2, "sortBy": "identity"}
        first = client.get("/api/v1/reporting/group-actors", params=params)
        assert first.headers["x-reporting-sort"] == "identity"
        assert [item["event"]["group"]["id"] for item in first.json()["items"]] == ["a", "b"]
        assert client.post("/api/v1/reporting/events", json=group_actor_event(
            group_id="c", sequence=2, status="completed").model_dump(
                mode="json", by_alias=True, exclude_unset=True)).status_code == 201
        second = client.get("/api/v1/reporting/group-actors", params={**params, "page": 2})
        assert [item["event"]["group"]["id"] for item in second.json()["items"]] == ["c"]
        legacy = client.get("/api/v1/reporting/group-actors", params={"source": "product-library"})
        assert "x-reporting-sort" not in legacy.headers
        assert legacy.json()["items"][0]["event"]["taskId"] is None


def snapshot(snapshot_id, sequence, part, count, groups, event_id=None):
    return EventCreate.model_validate(event(
        eventId=event_id or str(uuid4()), eventType="group.snapshot", status="observed", group=None,
        subject={"type": "group_collection", "id": "product-groups"}, taskId=None, attemptId=None,
        detail={"snapshotId": snapshot_id, "snapshotSequence": sequence, "partIndex": part,
                "partCount": count, "groups": groups},
    ))


def test_snapshots_publish_only_when_complete_and_never_go_backwards(store):
    factory, token = store
    group_a = {"id": "a", "name": "待处理", "productCount": 2}
    group_b = {"id": "b", "name": None, "productCount": 0}
    with factory() as session:
        service = ReportingService(session)
        service.ingest(snapshot("old", 1, 0, 1, [group_a, group_b]), token)
        service.ingest(snapshot("new", 3, 1, 2, [group_b], "part-1"), token)
        groups, total = service.repository.groups("product-library", "product-groups", 1, 20)
        assert total == 2 and {r[0].group_id for r in groups} == {"a", "b"}
        maximum, current = service.repository.group_watermark("product-library", "product-groups")
        assert maximum.sequence == 3 and current.sequence == 1
        assert service.ingest(snapshot("new", 3, 1, 2, [group_b], "part-1"), token)[1]
        service.ingest(snapshot("new", 3, 0, 2, [{"id": "c", "name": "新组", "productCount": 5}]), token)
        groups, total = service.repository.groups("product-library", "product-groups", 1, 20)
        assert total == 2 and {r[0].group_id for r in groups} == {"b", "c"}
        service.ingest(snapshot("late", 2, 0, 1, [group_a]), token)
        maximum, current = service.repository.group_watermark("product-library", "product-groups")
        assert maximum.sequence == current.sequence == 3
        with pytest.raises(ReportingConflict):
            service.ingest(snapshot("different-id", 3, 0, 1, []), token)
        service.ingest(snapshot("empty", 4, 0, 1, []), token)
        groups, total = service.repository.groups("product-library", "product-groups", 1, 20)
        collections, collection_total = service.repository.group_collections("product-library", 1, 20)
        assert total == 0 and not groups and collection_total == 1 and collections[0][1].entry_count == 0


def test_snapshot_conflicting_parts_do_not_complete_or_publish(store):
    factory, token = store
    group = {"id": "same", "name": "组", "productCount": 1}
    with factory() as session:
        service = ReportingService(session)
        service.ingest(snapshot("partial", 1, 0, 2, [group]), token)
        with pytest.raises(ReportingConflict):
            service.ingest(snapshot("partial", 1, 1, 2, [group]), token)
        header, parts = service.repository.snapshot_status("product-library", "product-groups", 1)
        assert header.received_count == 1 and header.completed_at is None and len(parts) == 1
        assert service.repository.groups("product-library", "product-groups", 1, 20)[1] == 0
        with pytest.raises(ValidationError):
            snapshot("bad", 2, 2, 2, [])
