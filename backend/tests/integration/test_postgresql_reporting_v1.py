"""CI regression for reporting migrations, concurrent writes and snapshot ordering."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event as sqlalchemy_event, func, make_url, select, text
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.modules.reporting.models import ReportingEvent, ReportingSourceToken, ReportingWorkCurrent
from app.modules.reporting.exceptions import ReportingConflict
from app.modules.reporting.overview import read_listing_progress, read_overview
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
        assert connection.scalar(text("select version_num from reporting_alembic_version")) == "reporting_0010"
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


def test_system_status_compaction_preserves_current_and_late_retries_on_postgres(store):
    factory, _, token = store
    source, group = 'operations-center', 'ci-system-' + uuid4().hex
    task = 'operations-activity:' + group
    at = datetime.now(UTC)
    counts = {name: {'working': int(name == 'selection'), 'waiting': 0, 'unknown': 0}
              for name in ('selection', 'writeback', 'collection', 'attributes', 'sourcing')}

    def snapshot(sequence):
        return EventCreate.model_validate({'schemaVersion': '1.0', 'eventId': str(uuid4()),
            'eventType': 'work.status', 'source': source, 'occurredAt': at.isoformat(),
            'subject': {'type': 'system-activity', 'id': group}, 'group': {'id': group},
            'action': 'system.activity', 'taskId': task, 'status': 'working',
            'detail': {'stateSequence': sequence, 'aggregateIdle': False, 'counts': counts,
                       'leaseUntil': (at + timedelta(seconds=120)).isoformat()}})

    first, second = snapshot(1), snapshot(2)
    with factory() as session:
        session.add(ReportingSourceToken(source=source, token_id=token))
        session.commit()
        ReportingService(session).ingest(first, token)
        old = session.get(ReportingEvent, (source, first.event_id))
        old.accepted_at = at - timedelta(days=2)
        session.commit()
        ReportingService(session).ingest(second, token)
        assert session.get(ReportingEvent, (source, first.event_id)) is None
        assert session.get(ReportingWorkCurrent, (source, task)).state_sequence == 2
        ReportingService(session).ingest(first, token)
        assert session.get(ReportingWorkCurrent, (source, task)).state_sequence == 2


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


def test_group_actor_concurrent_retry_is_ordered_and_isolated(store):
    factory, source, token = store
    def group_event(event_id, group_id, actor_id, sequence, state="working"):
        return EventCreate.model_validate({"schemaVersion": "1.0", "eventId": event_id,
            "eventType": "group.status", "source": source, "occurredAt": "2026-12-02T08:00:00+08:00",
            "subject": {"type": "group", "id": group_id}, "group": {"id": group_id, "name": "组"},
            "actor": {"id": actor_id}, "status": state,
            "detail": {"stateSequence": sequence, "leaseUntil": "2026-12-02T08:02:00+08:00"}})
    first = group_event("group-first", "group-a", "ai-a", 1)
    def send(_):
        with factory() as session:
            return ReportingService(session).ingest(first, token)[1]
    with ThreadPoolExecutor(max_workers=16) as pool:
        assert sum(pool.map(send, range(100))) == 99
    with factory() as session:
        service = ReportingService(session)
        service.ingest(group_event("group-next", "group-a", "ai-a", 3, "completed"), token)
        service.ingest(group_event("group-other-ai", "group-a", "ai-b", 1), token)
        service.ingest(group_event("group-other-group", "group-b", "ai-a", 1), token)
        assert service.ingest(first, token)[1]
        with pytest.raises(ReportingConflict):
            service.ingest(group_event("group-old-unknown", "group-a", "ai-a", 2), token)
        rows, total = service.repository.latest_group_actors(source, "group-a", None, 1, 10)
        assert total == 2 and {row.status for row in rows} == {"working", "completed"}
        assert session.scalar(select(func.count()).select_from(ReportingEvent).where(
            ReportingEvent.source == source, ReportingEvent.event_id == "group-old-unknown")) == 0


def test_actor_mixed_sequence_rejects_ambiguous_concurrent_completion(store):
    factory, source, token = store
    def actor_event(event_id, status, detail):
        return EventCreate.model_validate({"schemaVersion": "1.0", "eventId": event_id,
            "eventType": "actor.status", "source": source, "occurredAt": "2026-12-02T08:00:00+08:00",
            "subject": {"type": "actor", "id": "synthetic-ai"}, "actor": {"id": "synthetic-ai"},
            "status": status, "detail": detail})
    with factory() as session:
        ReportingService(session).ingest(actor_event("actor-start", "working", {"stateSequence": 1}), token)
    sequenced = actor_event("actor-end", "completed", {"stateSequence": 2})
    unsequenced = actor_event("actor-ambiguous", "completed", {})
    def send(data):
        with factory() as session:
            try:
                ReportingService(session).ingest(data, token)
                return "accepted"
            except ReportingConflict:
                return "conflict"
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(send, [sequenced, unsequenced])) == ["accepted", "conflict"]
    with factory() as session:
        rows, total = ReportingService(session).repository.latest_actors(source, 1, 10, identity_order=True)
        assert total == 1 and rows[0].event_id == "actor-end" and rows[0].status == "completed"
        assert session.scalar(select(func.count()).select_from(ReportingEvent).where(
            ReportingEvent.source == source, ReportingEvent.event_id == "actor-ambiguous")) == 0


def test_overview_reads_large_reporting_history_with_product_deduplication(store):
    factory, _, _ = store
    with factory() as session:
        session.execute(text("""
            INSERT INTO reporting_events (
                source, event_id, event_type, occurred_at, subject_type,
                subject_id, status, digest, payload
            )
            SELECT 'operations-center', 'overview-volume-' || n, 'item.result',
                CASE WHEN n <= 60000 THEN TIMESTAMPTZ '2026-12-04 00:01:00+08'
                     ELSE TIMESTAMPTZ '2026-12-03 23:59:00+08' END,
                'product', 'overview-product-' || ((n - 1) / 2), 'completed',
                repeat('0', 64), json_build_object('action', 'candidate.created')
            FROM generate_series(1, 100000) AS n
        """))
        now = datetime(2026, 12, 4, 5, tzinfo=UTC)
        today = read_overview(session, "today", now=now)
        week = read_overview(session, "week", now=now)
        assert today.operations == {"candidates": 30000, "collected": 0, "sourced": 0, "transferred": 0}
        assert week.operations == {"candidates": 50000, "collected": 0, "sourced": 0, "transferred": 0}
        assert len(today.recent) == len(week.recent) == 16

def test_listing_batch_concurrent_sequences_cannot_mix_shops(store):
    factory, _, token = store
    with factory.begin() as session:
        session.add(ReportingSourceToken(source="listing-tool", token_id=token))
    task = "listing-batch:" + uuid4().hex + uuid4().hex
    other_task = "listing-batch:" + uuid4().hex + uuid4().hex
    first_reports_task = "listing-batch:" + uuid4().hex + uuid4().hex

    def progress(seq, shop_id, status="working", batch=task):
        detail = {"shopName": "模拟店铺", "stateSequence": seq, "completedCount": seq, "totalCount": 30}
        if status == "working":
            detail["leaseUntil"] = "2026-12-10T10:01:00+08:00"
        return EventCreate.model_validate({
            "schemaVersion": "1.0", "eventId": f"{batch}:{seq}", "eventType": "work.status",
            "source": "listing-tool", "action": "listing.progress", "occurredAt": "2026-12-10T10:00:00+08:00",
            "taskId": batch, "subject": {"type": "listing_task", "id": batch},
            "shopId": shop_id, "status": status, "detail": detail,
        })

    def send(event):
        with factory() as session:
            try:
                _, duplicate = ReportingService(session).ingest(event, token)
                return "duplicate" if duplicate else "accepted"
            except ReportingConflict:
                return "conflict"

    assert send(progress(7, "jst:100")) == "accepted"
    assert send(progress(2, "jst:300", batch=other_task)) == "accepted"
    events = [progress(n, "jst:100") for n in (1, 3, 5, 9, 11)]
    events += [progress(n, "jst:200") for n in range(12, 28)]
    terminal = progress(30, "jst:100", "completed")
    events += [terminal] * 20
    with ThreadPoolExecutor(max_workers=16) as pool:
        observed = list(pool.map(send, events))
        new_batch = list(pool.map(send, [
            progress(n, "jst:400", batch=first_reports_task) for n in range(1, 17)
        ]))
    assert observed.count("accepted") == 6
    assert observed.count("duplicate") == 19
    assert observed.count("conflict") == 16
    assert new_batch == ["accepted"] * 16
    with factory() as session:
        projection = read_overview(session, "today", now=datetime(2026, 12, 10, 2, 0, 30, tzinfo=UTC))
        shops = {shop.id: shop for shop in projection.listing_shops}
        assert shops["jst:100"].name == "模拟店铺" and shops["jst:100"].progress is None
        assert shops["jst:300"].progress.completed_count == 2
        assert shops["jst:400"].progress.completed_count == 16
        assert "jst:200" not in shops and projection.listing.published == 0


def test_listing_shops_keep_five_outcomes_at_reporting_volume(store):
    factory, _, _ = store
    with factory() as session:
        session.execute(text("""
            INSERT INTO reporting_events (
                source, event_id, event_type, occurred_at, subject_type,
                subject_id, status, digest, payload
            )
            SELECT 'listing-tool', 'listing-volume-' || n, 'item.result',
                CASE WHEN n % 2 = 0 THEN TIMESTAMPTZ '2026-12-12 00:02:00+08'
                     ELSE TIMESTAMPTZ '2026-12-12 00:01:00+08' END,
                'product', 'listing-volume-product-' || (((n - 1) / 2) % 25000),
                CASE WHEN n % 2 = 0 THEN 'completed' ELSE 'failed' END,
                repeat('0', 64), json_build_object(
                    'action', CASE WHEN n % 2 = 0 THEN 'listing.warehouse_saved' ELSE 'listing.warehouse_failed' END,
                    'shopId', CASE WHEN n <= 50000 THEN 'jst:901' ELSE 'jst:902' END,
                    'detail', json_build_object('libraryBase', 'fixture',
                        'shopName', CASE WHEN n <= 50000 THEN '上海模拟店' ELSE '广东模拟店' END)
                )
            FROM generate_series(1, 100000) AS n
        """))
        now = datetime(2026, 12, 11, 21, tzinfo=UTC)
        report = read_overview(session, "today", now=now)
        shops = {shop.id: shop for shop in report.listing_shops}
        assert report.listing.model_dump() == {"published": 0, "warehouse": 50000, "draft": 0, "pending": 0, "failed": 0}
        assert (shops["jst:901"].name, shops["jst:901"].warehouse) == ("上海模拟店", 25000)
        assert (shops["jst:902"].name, shops["jst:902"].warehouse) == ("广东模拟店", 25000)

        # At Beijing midnight the period still includes yesterday, the shop cards do not.
        next_day = read_overview(session, "week", now=datetime(2026, 12, 12, 16, tzinfo=UTC))
        assert next_day.listing == report.listing
        assert next_day.listing_shops == []

        statements = []

        def record(_connection, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)

        connection = session.connection()
        sqlalchemy_event.listen(connection, "before_cursor_execute", record)
        try:
            progress = read_listing_progress(session, now=now)
        finally:
            sqlalchemy_event.remove(connection, "before_cursor_execute", record)
        assert progress.shops == []
        statement, = statements
        assert "FROM reporting_work_current JOIN reporting_events" in statement
        assert "row_number()" not in statement


def test_ledger_deltas_concurrent_retries_and_day_index(store):
    from app.modules.reporting.schemas import LedgerDayDelta
    factory, _, token = store
    kind = "test-" + uuid4().hex
    delta = LedgerDayDelta.model_validate(dict(schemaVersion="1.0", eventId=str(uuid4()), source="operations-center",
        action="ledger.daily", date="2026-12-18", kind=kind, state="completed", resultType="executed",
        reason=None, outcome="warehouse_saved", count=9))
    with factory() as session:
        session.add(ReportingSourceToken(source=delta.source, token_id=token))
        session.commit()

    def deliver(_):
        with factory() as session:
            return ReportingService(session).ingest_ledger_day(delta, token).duplicate

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(deliver, range(24))).count(False) == 1
    with factory() as session:
        service = ReportingService(session)
        assert [row.count for row in service.ledger_day(delta.day, kind)] == [9]
        with pytest.raises(ReportingConflict):
            service.ingest_ledger_day(delta.model_copy(update={"count": 8}), token)
        # Private fixture rows stay in this transaction and are rolled back.
        session.execute(text("""INSERT INTO reporting_ledger_daily
            SELECT gen_random_uuid(), 'other', DATE '2025-01-01' + (i % 365), 'collection',
                   'completed','executed',NULL,'saved',1,repeat('a',64),now() FROM generate_series(1,6000) i"""))
        session.execute(text("ANALYZE reporting_ledger_daily"))
        explain = session.execute(text("""EXPLAIN (ANALYZE, BUFFERS) SELECT kind,state,result_type,reason,outcome,sum(count)
            FROM reporting_ledger_daily WHERE source='operations-center' AND day=:day AND kind=:kind
            GROUP BY kind,state,result_type,reason,outcome"""), {"day": delta.day, "kind": kind})
        assert "ix_reporting_ledger_day" in " ".join(explain.scalars())
        session.rollback()


def test_log_replay_is_atomic_without_activity_side_effects(store):
    from app.modules.reporting.log_service import LogService
    from app.modules.reporting.models import ReportingLog
    from app.siyu_log_agent import LogRecord

    factory, _, token = store
    event = LogRecord(schema_version="1.0", event_id=uuid4(), occurred_at=datetime.now(UTC),
                      source="product-library", category="operation", level="info",
                      ledger_task_id=uuid4(), event_type="product.move")
    with factory.begin() as db:
        db.add(ReportingSourceToken(source=event.source, token_id=token))

    def deliver(_):
        with factory() as db:
            return LogService(db).submit(event, token).duplicate

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sum(pool.map(deliver, range(12))) == 11
    with factory() as db:
        page = LogService(db).read(ledger_id=event.ledger_task_id)
        assert len(page.items) == 1 and page.items[0].event == event
        assert page.storage_bytes > 0
        assert db.get(ReportingEvent, (event.source, str(event.event_id))) is None
        assert db.get(ReportingLog, (event.source, str(event.event_id))) is not None
        row = db.get(ReportingLog, (event.source, str(event.event_id)))
        row.expires_at = datetime.now(UTC) - timedelta(seconds=10)
        db.commit()
        service = LogService(db)
        service.cleanup()
        assert service.read(ledger_id=event.ledger_task_id).items[0].event == event
        owner = uuid4()
        db.add(ReportingSourceToken(source="operations-center", token_id=owner))
        db.commit()
        closed = LogRecord(schema_version="1.0", event_id=uuid4(), occurred_at=datetime.now(UTC),
                           source="operations-center", category="operation", level="info",
                           ledger_task_id=event.ledger_task_id, event_type="task.change",
                           area="ledger", operation="ledger.observe")
        service.submit(closed, owner)
        assert service.cleanup(datetime.now(UTC) + timedelta(days=2))[0] >= 1
        db.expunge_all()
        assert db.get(ReportingLog, (event.source, str(event.event_id))) is None
        assert service.cleanup(datetime.now(UTC) + timedelta(days=181))[0] >= 1
        assert not service.read(ledger_id=event.ledger_task_id).items
