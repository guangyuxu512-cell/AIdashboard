from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
import pytest

from app.main import create_app
from app.modules.access.contracts import HumanPrincipal
from app.modules.reporting.api import get_reporting_principal
from app.modules.reporting.database import ReportingBase, get_reporting_session
from app.modules.reporting.exceptions import ReportingConflict
from app.modules.reporting.models import LedgerDaily, ReportingEvent, ReportingSourceToken
from app.modules.reporting.overview import read_flow, read_overview
from app.modules.reporting.schemas import EventCreate
from app.modules.reporting.service import ReportingService


@pytest.fixture
def store():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    ReportingBase.metadata.create_all(engine)
    factory = sessionmaker(engine)
    token = uuid4()
    with factory.begin() as session:
        for source in ("operations-center", "product-library", "listing-tool"):
            session.add(ReportingSourceToken(source=source, token_id=token))
    yield factory, token
    engine.dispose()


def emit(session, token, source, *, product="prod-1", at="2026-12-04T00:01:00+08:00", **updates):
    body = {
        "schemaVersion": "1.0", "eventId": str(uuid4()), "eventType": "item.result",
        "source": source, "occurredAt": at,
        "subject": {"type": "product", "id": product}, "status": "completed",
    }
    ReportingService(session).ingest(EventCreate.model_validate({**body, **updates}), token)


def test_period_deduplicates_with_beijing_day_and_current_snapshot(store):
    factory, token = store
    with factory() as session:
        emit(session, token, "operations-center", action="candidate.created", at="2026-12-03T23:59:00+08:00")
        emit(session, token, "operations-center", action="candidate.created", group={"id": "A"})
        emit(session, token, "operations-center", action="candidate.created", group={"id": "B"})
        emit(session, token, "operations-center", action="collection.saved", product="prod-2")
        emit(session, token, "product-library", action="product.edit")
        emit(session, token, "product-library", action="product.precheck")
        for sequence, items in [(1, [{"id": "group-old", "name": "旧组", "productCount": 50}]), (2, [
            {"id": "group-a", "name": "分组甲", "productCount": 7}, {"id": "group-b", "productCount": 2},
        ])]:
            emit(session, token, "product-library", eventType="group.snapshot", status="observed",
                subject={"type": "group_collection", "id": "product-groups"}, detail={
                    "snapshotId": "snapshot-" + str(sequence), "snapshotSequence": sequence,
                    "partIndex": 0, "partCount": 1, "groups": items,
                })
        now = datetime(2026, 12, 3, 21, tzinfo=UTC)
        today = read_overview(session, "today", now=now)
        week = read_overview(session, "week", now=now)
        assert today.start_date.isoformat() == "2026-12-04"
        assert week.start_date.isoformat() == "2026-11-28"
        assert today.operations == week.operations == {"candidates": 1, "collected": 1, "sourced": 0, "transferred": 0}
        assert today.library == {"completed": 1, "failed": 0}
        assert today.listing is None and today.listing_shops == []
        assert today.groups[0].snapshot_id == "snapshot-2"
        assert today.groups[0].group_count == 2
        assert today.groups[0].product_count == 9
        assert read_flow(session, now=now).groups == today.groups
        assert today.buckets["candidates"] == [1, 0, 0, 0, 0, 0]
        assert week.buckets["candidates"] == [0, 0, 0, 0, 0, 1, 0]
        assert today.verified_promotions is None
        assert all(item.accepted_at.tzinfo is not None for item in today.recent)


def test_listing_tracks_outcomes_per_product_shop_and_ignores_closed_pending(store):
    factory, token = store
    with factory() as session:
        emit(session, token, "listing-tool", action="listing.publish_failed", status="failed", shopId="jst:10")
        emit(session, token, "listing-tool", action="listing.published", shopId="jst:10",
             at="2026-12-04T00:02:00+08:00", detail={"platformShopId": "shop-10", "platformProductId": "item-1"})
        emit(session, token, "listing-tool", action="listing.warehouse_saved", shopId="jst:20")
        emit(session, token, "listing-tool", action="listing.draft_saved", shopId="jst:30")
        for shop in ("jst:40", "jst:50"):
            emit(session, token, "listing-tool", eventType="work.status", action="listing.run", status="paused",
                 shopId=shop, taskId=shop, detail={"stateSequence": 1})
        emit(session, token, "listing-tool", eventType="work.status", action="listing.run", status="completed",
             shopId="jst:40", taskId="jst:40", detail={"stateSequence": 2})
        result = read_overview(session, "today", now=datetime(2026, 12, 3, 21, tzinfo=UTC))
        assert result.listing is not None
        assert result.listing.model_dump() == {"published": 1, "warehouse": 1, "draft": 1, "pending": 1, "failed": 0}
        assert [shop.id for shop in result.listing_shops] == ["jst:10", "jst:20", "jst:30", "jst:50"]
        assert next(row for row in result.recent if row.action == "listing.published").platform_product_id == "item-1"



def progress_event(task, shop, name, seq, *, status="working", completed=1, total=5,
                   at="2026-12-04T00:02:30+08:00", lease="2026-12-04T00:03:30+08:00"):
    task_id = "listing-batch:" + task * 64
    detail = {"shopName": name, "completedCount": completed, "totalCount": total, "stateSequence": seq}
    if lease is not None:
        detail["leaseUntil"] = lease
    return {
        "schemaVersion": "1.0", "eventId": f"{task_id}:{seq}", "eventType": "work.status",
        "source": "listing-tool", "action": "listing.progress", "taskId": task_id,
        "subject": {"type": "listing_task", "id": task_id},
        "shopId": shop, "occurredAt": at, "status": status, "detail": detail,
    }


def test_listing_batch_progress_combines_windows_without_recounting_outcomes(store):
    factory, token = store
    day = datetime(2026, 12, 3, 16, 3, tzinfo=UTC)
    with factory() as session:
        service = ReportingService(session)
        emit(session, token, "listing-tool", action="listing.warehouse_saved", shopId="jst:60")
        emit(session, token, "listing-tool", action="listing.draft_saved", shopId="jst:20",
             detail={"shopName": "旧店名"})
        emit(session, token, "listing-tool", action="listing.published", shopId="jst:20",
             at="2026-12-04T00:02:00+08:00", product="prod-2", detail={"shopName": "同名商店"})
        first = EventCreate.model_validate(progress_event("a", "jst:10", "水物语", 5, completed=2, total=4))
        second = EventCreate.model_validate(progress_event("b", "jst:10", "水物语", 2, completed=3, total=6))
        late = EventCreate.model_validate(progress_event("a", "jst:10", "迟到旧名称", 3,
            completed=1, total=4, at="2026-12-04T00:02:45+08:00", lease="2026-12-04T00:03:45+08:00"))
        waiting = EventCreate.model_validate(progress_event("c", "jst:30", "同名商店", 1, status="waiting",
                                                            lease=None, completed=0))
        paused = EventCreate.model_validate(progress_event("d", "jst:50", "", 2, status="paused", lease=None))
        aged = EventCreate.model_validate(progress_event("e", "jst:70", "跨日商店", 1,
            at="2026-12-03T23:59:45+08:00", lease="2026-12-04T00:04:45+08:00"))
        for event in (first, second, late, waiting, paused, aged):
            assert service.ingest(event, token)[1] is False
        assert service.ingest(first, token)[1] is True

        result = read_overview(session, "today", now=day)
        shops = {shop.id: shop for shop in result.listing_shops}
        assert result.listing.model_dump() == {"published": 1, "warehouse": 1, "draft": 1, "pending": 0, "failed": 0}
        assert shops["jst:10"].name == "水物语"
        assert shops["jst:10"].progress.model_dump() == {
            "status": "working", "completed_count": 5, "total_count": 10, "task_count": 2,
            "lease_until": datetime.fromisoformat("2026-12-04T00:03:30+08:00"),
        }
        assert shops["jst:20"].name == shops["jst:30"].name == "同名商店"
        assert shops["jst:20"].published == 1 and shops["jst:30"].published == 0
        assert shops["jst:30"].progress.status == "waiting"
        assert shops["jst:50"].progress.status == "paused" and shops["jst:50"].name is None
        assert shops["jst:60"].name is None and shops["jst:60"].warehouse == 1
        assert shops["jst:70"].progress.status == "working"

        expired = read_overview(session, "today", now=datetime(2026, 12, 3, 16, 4, tzinfo=UTC))
        expired_shop = next(shop for shop in expired.listing_shops if shop.id == "jst:10")
        assert expired_shop.progress.status == "unknown"
        assert expired_shop.progress.lease_until is None
        assert next(shop for shop in expired.listing_shops if shop.id == "jst:30").progress.status == "unknown"
        assert next(shop for shop in expired.listing_shops if shop.id == "jst:50").progress.status == "paused"

        completed = EventCreate.model_validate(progress_event("a", "jst:10", "水物语", 7, status="completed",
            completed=4, total=4, lease=None, at="2026-12-04T00:03:00+08:00"))
        service.ingest(completed, token)
        # Completion of one window leaves the other window's work active.
        updated = read_overview(session, "today", now=day)
        assert next(shop for shop in updated.listing_shops if shop.id == "jst:10").progress.task_count == 1


def test_listing_prefers_live_work_then_most_recent_batch_start_not_last_repair(store):
    factory, token = store
    with factory() as session:
        def batch(task, shop, seq, minute, state, done, total):
            event = progress_event(task, "jst:" + shop, "同名店", seq, status=state, completed=done,
                total=total, at=f"2026-12-04T00:{minute:02}:00+08:00", lease=None)
            ReportingService(session).ingest(EventCreate.model_validate(event), token)

        batch("a", "10", 1, 1, "paused", 46, 50)
        batch("b", "10", 1, 2, "completed", 50, 50)
        batch("a", "10", 2, 3, "waiting", 46, 50)
        day = datetime(2026, 12, 3, 16, 3, 30, tzinfo=UTC)
        active, = read_overview(session, "today", now=day).listing_shops
        assert active.progress.status == "waiting"
        batch("a", "10", 3, 4, "paused", 46, 50)
        batch("c", "20", 1, 1, "paused", 20, 20)
        batch("d", "20", 1, 2, "completed", 100, 100)
        batch("e", "30", 1, 2, "paused", 20, 20)
        batch("f", "40", 1, 2, "failed", 3, 10)
        batch("9", "50", 1, 2, "paused", 4, 5)
        latest = read_overview(session, "today", now=day + timedelta(minutes=2))
        shops = {row.id: row for row in latest.listing_shops}
        assert shops["jst:10"].progress is None
        assert shops["jst:20"].progress is None
        assert shops["jst:30"].progress.status == "paused"
        assert shops["jst:40"].progress is None
        assert shops["jst:50"].progress.status == "paused"
        assert sum(latest.listing.model_dump().values()) == 0


def test_listing_shop_cards_always_use_beijing_today_while_metrics_follow_period(store):
    factory, token = store
    with factory() as session:
        def result(product, shop, at, action):
            emit(session, token, "listing-tool", product=product, shopId="jst:" + shop,
                 action="listing." + action, at=at, detail={"libraryBase": "a"},
                 status="failed" if action.endswith("_failed") else "completed")

        yesterday = "2026-12-03T23:59:59+08:00"
        midnight = "2026-12-04T00:00:00+08:00"
        result("old", "10", yesterday, "warehouse_saved")
        result("other", "30", yesterday, "published")
        result("retry", "10", yesterday, "publish_failed")
        result("retry", "10", midnight, "warehouse_failed")
        result("retry", "10", "2026-12-04T00:01:00+08:00", "warehouse_saved")
        result("retry", "20", midnight, "warehouse_failed")
        result("direct", "10", midnight, "published")
        result("future", "10", "2026-12-04T00:05:00+08:00", "published")
        end = datetime(2026, 12, 3, 16, 5, tzinfo=UTC)
        for period in ("today", "week", "month"):
            report = read_overview(session, period, now=end)
            count = 1 if period == "today" else 2
            assert (report.listing.warehouse, report.listing.published, report.listing.failed) == (count, count, 1)
            assert [(row.id, row.warehouse, row.published, row.failed) for row in report.listing_shops] == [
                ("jst:10", 1, 1, 0), ("jst:20", 0, 0, 1),
            ]


def test_listing_details_rank_whole_period_before_filter_cursor_and_shop(store):
    factory, token = store
    with factory() as session:
        def result(product, *, shop="10", library="a", minute=1, failed=True):
            emit(session, token, "listing-tool", product=product, shopId="jst:" + shop,
                 at=f"2026-12-04T00:{minute:02}:00+08:00", detail={"libraryBase": library},
                 action="listing.warehouse_failed" if failed else "listing.warehouse_saved",
                 status="failed" if failed else "completed")

        for index in range(26):
            result(str(index))
        for index in range(24):
            result(str(index), minute=2, failed=index != 0)
        result("0", shop="20")
        result("1", shop="20")
        result("1", library="b")
        emit(session, token, "listing-tool", eventType="work.status", action="listing.run", status="paused",
             shopId="jst:10", taskId="pause", product="2", at="2026-12-04T00:03:00+08:00",
             detail={"libraryBase": "a", "stateSequence": 1})
        report = read_overview(session, "today", now=datetime(2026, 12, 3, 16, 4, tzinfo=UTC))
        assert (report.listing.warehouse, report.listing.failed, report.listing.pending) == (1, 27, 1)
        assert [(row.id, row.warehouse, row.pending, row.failed) for row in report.listing_shops] == [
            ("jst:10", 1, 1, 25), ("jst:20", 0, 0, 2),
        ]

    app = create_app()
    app.dependency_overrides[get_reporting_session] = lambda: factory()
    app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(user_id=uuid4(), display_name="test")
    client = TestClient(app)
    interval = {"start": "2026-12-04T00:00:00+08:00", "end": "2026-12-04T00:04:00+08:00"}
    url = "/api/v1/reporting/overview"

    def details(**filters):
        query = {"view": "listing-results", **interval, **filters}
        items = []
        while True:
            response = client.get(url, params=query)
            assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
            page = response.json()
            items.extend(page["items"])
            if not page["nextCursor"]:
                return items
            assert len(items) < 30
            query["cursor"] = page["nextCursor"]

    failures = details(result="failed")
    assert len(failures) == len({item["id"] for item in failures}) == 27
    assert sum(item["productId"] == "1" for item in failures) == 3
    assert all(item["productId"] not in ("0", "2") or item["shopId"] == "jst:20" for item in failures)
    assert len(details(shopId="jst:10")) == 27
    assert len(details(shopId="jst:20", result="failed")) == 2
    assert details(result="pending")[0]["productId"] == "2"
    assert details(result="warehouse")[0]["productId"] == "0"
    raw = client.get("/api/v1/reporting/events", params={"start": "2026-12-03T16:00:00Z",
                     "end": "2026-12-03T16:04:00Z", "source": "listing-tool",
                     "eventType": "item.result", "status": "failed"})
    assert raw.json()["total"] == 52
    assert client.get(url, params={"view": "listing-results"}).status_code == 422


def test_listing_uses_last_known_shop_name_after_nameless_progress_and_across_days(store):
    factory, token = store
    with factory() as session:
        service = ReportingService(session)
        for event in (
            progress_event("a", "jst:10", "水物语", 5),
            progress_event("a", "jst:10", "", 6),
            progress_event("a", "jst:10", "迟到旧名称", 1, at="2026-12-04T00:02:45+08:00",
                           lease="2026-12-04T00:03:45+08:00"),
        ):
            service.ingest(EventCreate.model_validate(event), token)
        result = read_overview(session, "today", now=datetime(2026, 12, 3, 16, 3, tzinfo=UTC))
        assert result.listing_shops[0].name == "水物语"

        emit(session, token, "listing-tool", action="listing.published", shopId="jst:10",
             at="2026-12-06T00:01:00+08:00")
        next_day = read_overview(session, "today", now=datetime(2026, 12, 5, 16, 3, tzinfo=UTC))
        assert [(shop.name, shop.published) for shop in next_day.listing_shops] == [("水物语", 1)]


def test_listing_batch_rejects_shop_changes_after_a_sequence_jump(store):
    factory, token = store
    with factory() as session:
        service = ReportingService(session)
        service.ingest(EventCreate.model_validate(progress_event("a", "jst:10", "甲店", 3)), token)
        for wrong_seq in (1, 4):
            with pytest.raises(ReportingConflict):
                service.ingest(EventCreate.model_validate(progress_event("a", "jst:20", "乙店", wrong_seq)), token)
        assert service.ingest(EventCreate.model_validate(progress_event("a", "jst:10", "甲店", 1)), token)[1] is False
        assert service.ingest(EventCreate.model_validate(progress_event("a", "jst:10", "甲店", 4)), token)[1] is False
        result = read_overview(session, "today", now=datetime(2026, 12, 3, 16, 3, tzinfo=UTC))
        assert [shop.id for shop in result.listing_shops] == ["jst:10"]


def test_listing_batch_rejects_wrong_identity_counts_and_lease():
    from pydantic import ValidationError

    minimal = progress_event("a", "jst:10", "水物语", 1)
    for invalid in (
        {**minimal, "source": "operations-center"},
        {**minimal, "shopId": None},
        {**minimal, "subject": {"type": "product", "id": minimal["taskId"]}},
        {**minimal, "detail": {**minimal["detail"], "completedCount": 6}},
        {**minimal, "detail": {**minimal["detail"], "shopName": 123}},
        {**minimal, "detail": {**minimal["detail"], "leaseUntil": "2026-12-04T00:02:45+08:00"}},
        {**minimal, "status": "completed"},
    ):
        with pytest.raises(ValidationError):
            EventCreate.model_validate(invalid)

def test_overview_uses_human_reporting_auth_and_returns_no_store(store):
    factory, token = store
    app = create_app()
    app.dependency_overrides[get_reporting_session] = lambda: factory()
    live_path = "/api/v1/reporting/overview?view=listing-progress"
    system_path = "/api/v1/reporting/overview/system-activity"
    flow_path = "/api/v1/reporting/overview?view=flow"
    proxied_system_path = "/api/v1/reporting/overview?view=system-activity"
    with TestClient(app) as client:
        assert client.get("/api/v1/reporting/overview").status_code == 401
        assert client.get(live_path).status_code == 401
        assert client.get(system_path).status_code == 401
        assert client.get(proxied_system_path).status_code == 401
        assert client.get(flow_path).status_code == 401
        app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
            user_id=uuid4(), display_name="test", api_token_id=token,
        )
        assert client.get("/api/v1/reporting/overview").status_code == 403
        assert client.get(live_path).status_code == 403
        assert client.get(system_path).status_code == 403
        assert client.get(proxied_system_path).status_code == 403
        assert client.get(flow_path).status_code == 403
        app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
            user_id=uuid4(), display_name="test",
        )
        response = client.get("/api/v1/reporting/overview", params={"period": "week"})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        system = client.get(system_path)
        assert system.status_code == 200 and system.headers['Cache-Control'] == 'no-store'
        assert system.json()['items'] == []
        proxied_system = client.get(proxied_system_path)
        assert proxied_system.status_code == 200 and proxied_system.headers['Cache-Control'] == 'no-store'
        assert proxied_system.json()['items'] == []
        assert response.json()["operations"] is None
        assert client.get("/api/v1/reporting/overview", params={"period": "invalid"}).status_code == 422
        assert client.get("/api/v1/reporting/overview", params={"view": "invalid"}).status_code == 422

        observed_at = datetime.now(UTC) - timedelta(seconds=2)
        event = progress_event("a", "jst:10", "水物语", 1, at=observed_at.isoformat(),
                               lease=(observed_at + timedelta(seconds=60)).isoformat())
        with factory() as session:
            emit(session, token, "listing-tool", action="listing.published", shopId="jst:20")
            ReportingService(session).ingest(EventCreate.model_validate(event), token)
            emit(session, token, "product-library", eventType="work.status", taskId="product-task",
                 group={"id": "group-a"}, status="working", at=observed_at.isoformat(), detail={
                     "stateSequence": 1, "leaseUntil": (observed_at + timedelta(seconds=60)).isoformat(),
                 })
        system_item, = client.get(proxied_system_path).json()['items']
        assert system_item['source'] == 'product-library' and system_item['groupId'] == 'group-a'
        assert system_item['counts']['product']['working'] == 1
        flow = client.get(flow_path)
        assert flow.status_code == 200 and flow.headers['Cache-Control'] == 'no-store'
        assert set(flow.json()) == {'generatedAt', 'items', 'groups'}
        assert flow.json()['items'] == [system_item]
        live = client.get(live_path)
        assert live.status_code == 200
        assert live.headers["Cache-Control"] == "no-store"
        assert set(live.json()) == {"generatedAt", "shops"}
        card, = live.json()["shops"]
        assert set(card) == {"id", "name", "progress"}
        assert (card["id"], card["name"], card["progress"]["status"]) == ("jst:10", "水物语", "working")


def test_ledger_day_ack_aggregates_without_item_or_heartbeat_side_effect(store):
    factory, token = store
    app = create_app()
    app.dependency_overrides[get_reporting_session] = lambda: factory()
    path = "/api/v1/reporting/ledger-days"
    data = dict(source="operations-center", schemaVersion="1.0", action="ledger.daily", eventId=str(uuid4()),
                date="2026-12-18", kind="sourcing", state="completed", resultType="business", reason=None,
                outcome="rejected", count=15)
    with TestClient(app) as client:
        assert client.post(path, json=data).status_code == 401
        app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
            user_id=uuid4(), display_name="test", api_token_id=uuid4())
        assert client.post(path, json=data).status_code == 403
        app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
            user_id=uuid4(), display_name="test", api_token_id=token)
        first = client.post(path, json=data)
        assert first.status_code == 201 and first.json()["eventId"] == data["eventId"]
        again = client.post(path, json=data)
        assert again.status_code == 200 and again.json()["duplicate"]
        assert client.post(path, json={**data, "count": 8}).status_code == 409
        assert client.post(path, json={**data, "state": "failed"}).status_code == 422
        assert client.post(path, json={**data, "eventId": str(uuid4()), "count": 7}).status_code == 201
        assert client.get(path, params={"date": data["date"]}).status_code == 403
        app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
            user_id=uuid4(), display_name="test")
        assert client.post(path, json=data).status_code == 403
        rows = client.get(path, params={"date": data["date"]})
        assert rows.status_code == 200 and rows.json() == [
            dict(kind="sourcing", state="completed", resultType="business", reason=None, outcome="rejected", count=22)]
        assert client.get(path, params={"date": data["date"], "kind": "listing"}).json() == []
        assert client.get("/api/v1/reporting/events").json()["total"] == 0



def test_live_totals_keep_only_confirmed_promotions_and_latest_shop_outcomes(store):
    factory, token = store
    now = datetime(2026, 12, 4, 3, tzinfo=UTC)
    with factory() as session:
        for i, (state, outcome, count) in enumerate([
            ("completed", "verified", 7), ("completed", "unknown", 5), ("review", "verified", 4),
        ]):
            session.add(LedgerDaily(event_id=uuid4(), day=now.date(), source="operations-center", kind="promotion",
                                    state=state, result_type="executed", outcome=outcome, count=count,
                                    digest=str(i)*64, accepted_at=now))
        session.commit()
        emit(session, token, "listing-tool", action="listing.published", shopId="jst:10")
        emit(session, token, "listing-tool", action="listing.warehouse_saved", shopId="jst:10",
             at="2026-12-04T02:01:00+08:00")
        emit(session, token, "listing-tool", action="listing.published", shopId="jst:20")
        result = read_overview(session, "today", now=now)
        assert result.verified_promotions == 7
        assert sum(result.buckets["published"]) == result.listing.published == 1
        assert sum(result.buckets["warehouse"]) == result.listing.warehouse == 1
        assert result.buckets["warehouse"][2] == 1


def test_recent_top_results_remains_global_after_indexed_source_filter(store):
    factory, token = store
    now = datetime(2026, 12, 4, 3, tzinfo=UTC)
    with factory() as session:
        for n in range(22):
            emit(session, token, "operations-center", product=str(n), action="candidate.created")
        emit(session, token, "product-library", action="product.edit")
        emit(session, token, "listing-tool", action="listing.published", shopId="jst:20")
        rows = session.query(ReportingEvent).order_by(
            ReportingEvent.accepted_at.desc(), ReportingEvent.source, ReportingEvent.event_id,
        ).limit(16).all()
        recent = read_overview(session, "month", now=now).recent
        assert [row.id for row in recent] == [str(row.event_id) for row in rows]



def test_live_browser_reads_real_group_and_actor_keys_without_merging_names(store):
    factory, token = store
    app = create_app()
    app.dependency_overrides[get_reporting_session] = lambda: factory()
    app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(user_id=uuid4(), display_name="test")
    now = datetime.now(UTC) - timedelta(seconds=1)
    groups = [("operations-center", "candidate-groups", "选品", 8),
              ("product-library", "product-groups", "改图", 5)]
    with factory() as session:
        for source, collection, role, count in groups:
            emit(session, token, source, at=now.isoformat(), eventType="group.snapshot", status="observed",
                 subject={"type": "group_collection", "id": collection}, detail={
                     "snapshotId": source, "snapshotSequence": 1, "partIndex": 0, "partCount": 1,
                     "groups": [{"id": "g1", "name": "同名组", "productCount": count}],
                 })
            emit(session, token, source, at=now.isoformat(), eventType="group.status", status="working",
                 subject={"type": "group", "id": "g1"}, group={"id": "g1"}, actor={"id": source, "name": role},
                 detail={"stateSequence": 1, "leaseUntil": (now + timedelta(seconds=120)).isoformat(),
                         "completedCount": 1, "totalCount": count})
    with TestClient(app) as client:
        base = "/api/v1/reporting/"
        flow = client.get(base + "overview?view=flow").json()
        actors = client.get(base + "group-actors?sortBy=identity&pageSize=100")
        assert actors.headers["X-Reporting-Sort"] == "identity"
        assert len(flow["groups"]) == actors.json()["total"] == 2
        for group in flow["groups"]:
            assert datetime.fromisoformat(group["observedAt"]).tzinfo is not None
            assert datetime.fromisoformat(group["completedAt"]).tzinfo is not None
        for source, collection, role, count in groups:
            page = client.get(base + "groups", params={"source": source, "collection": collection}).json()
            group, = page["items"]
            report, = (row for row in actors.json()["items"] if row["event"]["source"] == source)
            assert group["productCount"] == count and group["snapshotId"] == source
            assert datetime.fromisoformat(group["observedAt"]).tzinfo is not None
            assert report["event"]["actor"]["name"] == role and report["leaseState"] == "active"
            assert report["event"]["group"]["id"] == group["id"]
