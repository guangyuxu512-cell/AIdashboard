"""Large, isolated PostgreSQL tests for group/AI status ordering and retries."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, insert, make_url, select, text
from sqlalchemy.orm import sessionmaker

from app.modules.reporting.exceptions import ReportingConflict
from app.modules.reporting.models import ReportingEvent, ReportingGroupActorCurrent, ReportingSourceToken
from app.modules.reporting.schemas import EventCreate
from app.modules.reporting.service import ReportingService


pytestmark = pytest.mark.integration


def test_large_group_actor_history_and_concurrent_recovery():
    value = os.environ.get("BACKEND_REPORTING_DATABASE_URL")
    if not value:
        pytest.skip("isolated reporting PostgreSQL is required")
    url = make_url(value)
    assert (url.host, url.port, url.database) == (
        "127.0.0.1", 55499, "control_center_feat_ai_reporting_20261202")
    engine = create_engine(url, pool_size=30, max_overflow=5, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    source, token = "group-stress-" + uuid4().hex, uuid4()
    with factory() as session:
        assert session.scalar(text("select current_database()")) == url.database
        assert session.scalar(text("select version_num from reporting_alembic_version")) == "reporting_0007"
        session.add(ReportingSourceToken(source=source, token_id=token))
        session.commit()
    occurred = datetime(2026, 12, 2, tzinfo=UTC)

    def payload(index, sequence, event_id=None, status="working"):
        group, actor = f"group-{index // 100}", f"ai-{index % 100}"
        return {"schemaVersion": "1.0", "eventId": event_id or f"live-{index}-{sequence}",
            "eventType": "group.status", "source": source, "occurredAt": "2026-12-02T08:00:00+08:00",
            "subject": {"type": "group", "id": group}, "group": {"id": group, "name": "测试组"},
            "actor": {"id": actor}, "status": status,
            "detail": {"stateSequence": sequence, "leaseUntil": "2026-12-02T08:02:00+08:00"}}

    start = perf_counter()
    with factory() as session:
        for batch in range(20):
            events, current = [], []
            for index in range(batch * 5000, (batch + 1) * 5000):
                data = payload(index, 1, event_id=f"bulk-{index}")
                group, actor = data["group"]["id"], data["actor"]["id"]
                events.append({"source": source, "event_id": data["eventId"], "event_type": "group.status",
                    "occurred_at": occurred, "accepted_at": occurred, "subject_type": "group", "subject_id": group,
                    "group_id": group, "group_actor_id": actor, "state_sequence": 1, "status": "working",
                    "digest": "0" * 64, "payload": data})
                current.append({"source": source, "group_id": group, "actor_id": actor, "event_id": data["eventId"],
                    "state_sequence": 1, "occurred_at": occurred, "accepted_at": occurred})
            session.execute(insert(ReportingEvent), events)
            session.execute(insert(ReportingGroupActorCurrent), current)
            session.commit()
    bulk_seconds = perf_counter() - start

    def send(index):
        with factory() as session:
            return ReportingService(session).ingest(EventCreate.model_validate(payload(index, 2)), token)[1]
    with ThreadPoolExecutor(max_workers=24) as pool:
        assert not any(pool.map(send, range(1000)))

    # Concurrent retransmission of one accepted event remains one fact.
    same = EventCreate.model_validate(payload(0, 3, event_id="same-ack-loss"))
    def retry(_):
        with factory() as session:
            return ReportingService(session).ingest(same, token)[1]
    with ThreadPoolExecutor(max_workers=24) as pool:
        assert sum(pool.map(retry, range(100))) == 99

    # Explicitly simulate different sequence numbers arriving out of order.
    def race(number):
        index, sequence = 1000 + number // 5, number % 5 + 2
        with factory() as session:
            try:
                ReportingService(session).ingest(EventCreate.model_validate(payload(index, sequence)), token)
                return True
            except ReportingConflict:
                return False
    with ThreadPoolExecutor(max_workers=24) as pool:
        list(pool.map(race, range(500)))

    with factory() as session:
        service = ReportingService(session)
        assert session.scalar(select(func.count()).select_from(ReportingGroupActorCurrent).where(
            ReportingGroupActorCurrent.source == source)) == 100000
        for index in range(1000, 1100):
            current = session.get(ReportingGroupActorCurrent, (source, f"group-{index // 100}", f"ai-{index % 100}"))
            assert current.state_sequence == 6
        assert service.ingest(same, token)[1]
        with pytest.raises(ReportingConflict):
            service.ingest(EventCreate.model_validate(payload(0, 2, event_id="unknown-old")), token)
        assert session.scalar(select(func.count()).select_from(ReportingEvent).where(
            ReportingEvent.source == source, ReportingEvent.event_id == "unknown-old")) == 0
        before = perf_counter()
        page1, total = service.repository.latest_group_actors(source, "group-0", None, 1, 50)
        page2, _ = service.repository.latest_group_actors(source, "group-0", None, 2, 50)
        query_seconds = perf_counter() - before
        assert total == 100 and len(page1) == len(page2) == 50
        assert not ({row.event_id for row in page1} & {row.event_id for row in page2})
        assert service.daily_summary(datetime(2026, 12, 2).date(), source)[1] == 0
    engine.dispose()
    print(f"group actor history=100000 bulk_seconds={bulk_seconds:.2f}; live=1600 concurrent=24; "
          f"same_event_retries=100; filtered_two_pages_seconds={query_seconds:.3f}")
