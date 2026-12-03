from datetime import UTC, datetime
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
from app.modules.reporting.models import ReportingSourceToken
from app.modules.reporting.overview import read_overview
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


def test_overview_uses_human_reporting_auth_and_returns_no_store(store):
    factory, token = store
    app = create_app()
    app.dependency_overrides[get_reporting_session] = lambda: factory()
    with TestClient(app) as client:
        assert client.get("/api/v1/reporting/overview").status_code == 401
        app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
            user_id=uuid4(), display_name="test", api_token_id=token,
        )
        assert client.get("/api/v1/reporting/overview").status_code == 403
        app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
            user_id=uuid4(), display_name="test",
        )
        response = client.get("/api/v1/reporting/overview", params={"period": "week"})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["operations"] is None
        assert client.get("/api/v1/reporting/overview", params={"period": "invalid"}).status_code == 422
