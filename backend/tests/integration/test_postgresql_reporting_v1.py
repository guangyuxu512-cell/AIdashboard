"""CI regression for reporting migrations, concurrent writes and snapshot ordering."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, make_url, select, text
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.modules.reporting.models import ReportingEvent, ReportingSourceToken
from app.modules.reporting.schemas import EventCreate
from app.modules.reporting.service import ReportingService


pytestmark = pytest.mark.integration


@pytest.fixture
def store():
    url = make_url(str(get_settings().database_url))
    assert url.drivername.startswith("postgresql") and url.database == "control_center_feat_ai_reporting_ci"
    engine = create_engine(url, pool_size=20, max_overflow=5)
    with engine.connect() as connection:
        assert connection.scalar(text("select current_database()")) == "control_center_feat_ai_reporting_ci"
        assert connection.scalar(text("select version_num from reporting_alembic_version")) == "reporting_0006"
    source, token = "ci-" + uuid4().hex, uuid4()
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        session.add(ReportingSourceToken(source=source, token_id=token))
        session.commit()
    yield factory, source, token
    engine.dispose()


def _event(source, event_id, event_type, status, subject, detail, task_id=None):
    return EventCreate.model_validate({"schemaVersion": "1.0", "eventId": event_id, "eventType": event_type,
        "source": source, "occurredAt": "2026-12-02T08:00:00+08:00", "subject": subject,
        "taskId": task_id, "status": status, "detail": detail})


def test_concurrent_dedup_and_snapshot_completeness(store):
    factory, source, token = store
    event = _event(source, "same", "item.result", "completed", {"type": "product", "id": "123"}, {})
    def send(_):
        with factory() as session:
            return ReportingService(session).ingest(event, token)[1]
    with ThreadPoolExecutor(max_workers=16) as pool:
        assert sum(pool.map(send, range(100))) == 99
    def part(snapshot_id, seq, index, count, groups):
        return _event(source, f"{snapshot_id}-{index}", "group.snapshot", "observed",
            {"type": "group_collection", "id": "product-groups"},
            {"snapshotId": snapshot_id, "snapshotSequence": seq, "partIndex": index,
             "partCount": count, "groups": groups})
    with factory() as session:
        service = ReportingService(session)
        service.ingest(part("old", 1, 0, 1, [{"id": "old", "name": "old", "productCount": 1}]), token)
        service.ingest(part("new", 2, 1, 2, [{"id": "new", "name": None, "productCount": 2}]), token)
        assert service.repository.groups(source, "product-groups", 1, 10)[0][0][0].group_id == "old"
        service.ingest(part("new", 2, 0, 2, []), token)
        assert service.repository.groups(source, "product-groups", 1, 10)[0][0][0].group_id == "new"
        assert session.scalar(select(func.count()).select_from(ReportingEvent).where(
            ReportingEvent.source == source, ReportingEvent.event_id == "same")) == 1
