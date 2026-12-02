"""Large synthetic tests. Refuse every database except the named local disposable one."""
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from random import Random
from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, insert, make_url, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.modules.reporting.exceptions import ReportingConflict
from app.modules.reporting.models import ReportingEvent, ReportingSourceToken, ReportingWorkCurrent
from app.modules.reporting.schemas import EventCreate
from app.modules.reporting.service import ReportingService


pytestmark = pytest.mark.integration
DB_NAME = "control_center_feat_ai_reporting_20261202"
DATA_DIR = r"D:\codex-ai-reporting-test-20261202"
PG_CTL = r"D:\codex-ops-selection-test-20261120\pgsql\bin\pg_ctl.exe"


@pytest.fixture(scope="module")
def factory():
    value = os.environ.get("BACKEND_DATABASE_URL")
    if not value:
        pytest.skip("BACKEND_DATABASE_URL is required for PostgreSQL tests")
    url = make_url(value)
    assert url.drivername.startswith("postgresql") and url.database == DB_NAME
    assert url.host == "127.0.0.1" and url.port == 55499
    engine = create_engine(url, pool_size=35, max_overflow=10, pool_pre_ping=True,
                           connect_args={"connect_timeout": 15})
    with engine.connect() as connection:
        assert connection.scalar(text("select current_database()")) == DB_NAME
        assert connection.scalar(text("select version_num from reporting_alembic_version")) == "reporting_0007"
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def body(source, event_id, *, event_type="item.result", task_id="t", status="completed", detail=None):
    return {
        "schemaVersion": "1.0", "eventId": event_id, "eventType": event_type,
        "source": source, "occurredAt": "2026-12-02T00:01:00+08:00",
        "subject": {"type": "product", "id": "3856577486943027576"},
        "group": {"id": "g1", "name": "测试分组"}, "action": "product.process", "shopId": None,
        "taskId": task_id, "attemptId": task_id, "actor": None, "status": status,
        "detail": detail or {},
    }


def test_large_history_concurrent_retry_and_order(factory):
    started = perf_counter()
    namespace = uuid4().hex
    source = "stress-" + namespace
    token = uuid4()
    with factory() as session:
        session.add(ReportingSourceToken(source=source, token_id=token))
        session.commit()
        base = datetime(2026, 12, 2, 1, tzinfo=UTC)
        for batch in range(20):
            rows = []
            for index in range(batch * 5000, (batch + 1) * 5000):
                data = body(source, f"bulk-{index}")
                data["subject"]["id"] = f"product-{index % 20000}"
                data["group"]["id"] = f"group-{index % 20}"
                data["action"] = "product.process" if index % 2 else "product.list"
                data["shopId"] = f"shop-{index % 7}"
                data["status"] = "failed" if index % 9 == 0 else "completed"
                rows.append({
                    "source": source, "event_id": data["eventId"], "event_type": "item.result",
                    "occurred_at": base + timedelta(seconds=index % 1000), "subject_type": "product",
                    "subject_id": data["subject"]["id"], "group_id": data["group"]["id"],
                    "task_id": f"bulk-task-{index}", "attempt_id": f"bulk-attempt-{index}",
                    "status": data["status"], "digest": "0" * 64, "payload": data,
                })
            session.execute(insert(ReportingEvent), rows)
            session.commit()
    bulk_seconds = perf_counter() - started

    duplicate_body = EventCreate.model_validate(body(source, "same-concurrent"))
    def send(index):
        data = duplicate_body if index < 200 else EventCreate.model_validate(body(source, f"live-{index}", task_id=f"live-task-{index}"))
        with factory() as session:
            _, duplicate = ReportingService(session).ingest(data, token)
            return duplicate
    concurrent_started = perf_counter()
    with ThreadPoolExecutor(max_workers=24) as pool:
        results = list(pool.map(send, range(1000)))
    assert sum(results) == 199

    def send_work(index):
        task, sequence = index % 100, 10 - index // 100
        data = EventCreate.model_validate(body(source, f"live-work-{index}", event_type="work.status",
            task_id=f"parallel-task-{task}", status="completed" if sequence == 10 else "working",
            detail={"stateSequence": sequence}))
        with factory() as session:
            return ReportingService(session).ingest(data, token)[1]
    with ThreadPoolExecutor(max_workers=24) as pool:
        assert not any(pool.map(send_work, range(1000)))

    with factory() as session:
        service = ReportingService(session)
        assert session.scalar(select(func.count()).select_from(ReportingEvent).where(ReportingEvent.source == source)) == 101801
        current, current_total = service.repository.latest_work(source, None, 1, 100)
        assert current_total == 100 and all(r.state_sequence == 10 and r.status == "completed" for r in current)
        with pytest.raises(ReportingConflict):
            service.ingest(duplicate_body.model_copy(update={"status": "failed"}), token)
        # End arrives before start and has an earlier wall-clock timestamp.
        finished = body(source, "work-end", event_type="work.status", task_id="same-task", status="completed", detail={"stateSequence": 2})
        started_body = body(source, "work-start", event_type="work.status", task_id="same-task", status="working", detail={"stateSequence": 1})
        finished["occurredAt"] = "2026-12-01T22:00:00+08:00"
        service.ingest(EventCreate.model_validate(finished), token)
        service.ingest(EventCreate.model_validate(started_body), token)
        rows, total = service.repository.latest_work(source, None, 1, 20)
        assert total == 101
        assert session.get(ReportingWorkCurrent, (source, "same-task")).event_id == "work-end"
        with pytest.raises(ReportingConflict):
            clash = body(source, "work-clash", event_type="work.status", task_id="same-task", status="failed", detail={"stateSequence": 2})
            service.ingest(EventCreate.model_validate(clash), token)
        query_start = perf_counter()
        rows, total = service.repository.events(source=source, group_id="group-3", event_type="item.result",
            action="product.process", shop_id=None, start=None, end=None, page=1, page_size=100)
        query_seconds = perf_counter() - query_start
        assert total == 5000 and len(rows) == 100
        page_two, total_two = service.repository.events(source=source, group_id="group-3", event_type="item.result",
            action="product.process", shop_id=None, start=None, end=None, page=2, page_size=100)
        assert total_two == total and not ({r.event_id for r in rows} & {r.event_id for r in page_two})
        page_number, counted = 1, 0
        while True:
            summary, total = service.daily_summary(datetime(2026, 12, 2).date(), source, page_number, 100)
            counted += sum(r[7] for r in summary)
            if page_number * 100 >= total:
                break
            page_number += 1
        assert counted == 100801
    print(f"synthetic bulk=100000 seconds={bulk_seconds:.2f}; concurrent=2000/24 duplicate=199 "
          f"seconds={perf_counter()-concurrent_started:.2f}; filtered-100k-query-seconds={query_seconds:.3f}")


def test_real_database_outage_and_idempotent_recovery(factory):
    assert os.path.normcase(os.path.abspath(DATA_DIR)) == os.path.normcase(DATA_DIR)
    source, token = "restart-" + uuid4().hex, uuid4()
    event = EventCreate.model_validate(body(source, "stable-outage"))
    with factory() as session:
        session.add(ReportingSourceToken(source=source, token_id=token))
        session.commit()
        assert ReportingService(session).ingest(event, token)[1] is False
    subprocess.run([PG_CTL, "-D", DATA_DIR, "-m", "fast", "-w", "stop"], check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    factory.kw["bind"].dispose()
    short_engine = create_engine(factory.kw["bind"].url, connect_args={"connect_timeout": 2})
    short_factory = sessionmaker(bind=short_engine)
    try:
        with pytest.raises(OperationalError):
            with short_factory() as session:
                ReportingService(session).ingest(event, token)
    finally:
        short_engine.dispose()
        subprocess.run([PG_CTL, "-D", DATA_DIR, "-l", DATA_DIR + r"\server.log", "-o",
                        "-p 55499 -h 127.0.0.1", "-w", "start"], check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    with factory() as session:
        _, duplicate = ReportingService(session).ingest(event, token)
        assert duplicate is True
        assert session.scalar(select(func.count()).select_from(ReportingEvent).where(ReportingEvent.source == source)) == 1


def test_large_work_history_multiple_parallel_tasks(factory):
    source = "work-stress-" + uuid4().hex
    begin = perf_counter()
    with factory() as session:
        base = datetime(2026, 12, 2, tzinfo=UTC)
        for batch in range(20):
            rows = []
            current_rows = []
            for index in range(batch * 5000, (batch + 1) * 5000):
                task = index % 25000
                sequence = index // 25000 + 1
                state = "completed" if sequence == 4 else "working"
                data = body(source, f"work-{index}", event_type="work.status", task_id=f"task-{task}",
                            status=state, detail={"stateSequence": sequence})
                data["group"]["id"] = f"group-{task % 20}"
                occurred_at = base + timedelta(seconds=4-sequence)
                accepted_at = base + timedelta(seconds=100)
                rows.append({
                    "source": source, "event_id": data["eventId"], "event_type": "work.status",
                    "occurred_at": occurred_at, "accepted_at": accepted_at, "subject_type": "product",
                    "subject_id": f"product-{task}", "group_id": data["group"]["id"],
                    "task_id": f"task-{task}", "attempt_id": f"task-{task}", "state_sequence": sequence,
                    "status": state, "digest": "0" * 64, "payload": data,
                })
                if sequence == 4:
                    current_rows.append({"source": source, "task_id": f"task-{task}", "event_id": data["eventId"],
                        "group_id": data["group"]["id"], "state_sequence": sequence,
                        "occurred_at": occurred_at, "accepted_at": accepted_at})
            session.execute(insert(ReportingEvent), rows)
            if current_rows:
                session.execute(insert(ReportingWorkCurrent), current_rows)
            session.commit()
        query_begin = perf_counter()
        rows, total = ReportingService(session).repository.latest_work(source, "group-3", 1, 100)
        query_time = perf_counter() - query_begin
        assert total == 1250 and len(rows) == 100
        assert all(row.status == "completed" and row.state_sequence == 4 for row in rows)
        assert query_time < 5, f"latest work lookup exceeded 5 seconds: {query_time:.2f}"
        next_rows, _ = ReportingService(session).repository.latest_work(source, "group-3", 2, 100)
        assert not ({r.event_id for r in rows} & {r.event_id for r in next_rows})
    print(f"synthetic work-history=100000 tasks=25000 groups=20 seconds={perf_counter()-begin:.2f}; "
          f"latest-work-query-seconds={query_time:.3f}")


def test_concurrent_snapshot_chunks_are_atomic_and_ordered(factory):
    source, token = "snapshot-" + uuid4().hex, uuid4()
    with factory() as session:
        session.add(ReportingSourceToken(source=source, token_id=token))
        session.commit()

    def part(snapshot_id, seq, index, count, groups):
        value = body(source, f"{snapshot_id}-{index}", event_type="group.snapshot", task_id=None,
                     status="observed", detail={"snapshotId": snapshot_id, "snapshotSequence": seq,
                         "partIndex": index, "partCount": count, "groups": groups})
        value["subject"] = {"type": "group_collection", "id": "product-groups"}
        value["group"] = None
        return EventCreate.model_validate(value)

    old = part("old", 1, 0, 1, [{"id": "old-group", "name": "旧组", "productCount": 3}])
    chunks = [part("large", 2, index, 200, [
        {"id": f"g-{index*50+j:05d}", "name": f"测试组-{index*50+j}", "productCount": index*50+j}
        for j in range(50)]) for index in range(200)]
    with factory() as session:
        service = ReportingService(session)
        service.ingest(old, token)
        service.ingest(chunks[-1], token)
        assert service.repository.groups(source, "product-groups", 1, 100)[1] == 1
        maximum, current = service.repository.group_watermark(source, "product-groups")
        assert maximum.sequence == 2 and current.sequence == 1
        header, parts = service.repository.snapshot_status(source, "product-groups", 2)
        assert header.received_count == 1 and len(parts) == 1 and parts[0].part_index == 199
    pending = chunks[:-1] + chunks[:50]
    Random(5).shuffle(pending)
    begin = perf_counter()
    def send(data):
        with factory() as session:
            return ReportingService(session).ingest(data, token)[1]
    with ThreadPoolExecutor(max_workers=24) as pool:
        duplicates = list(pool.map(send, pending))
    assert sum(duplicates) == 50
    with factory() as session:
        service = ReportingService(session)
        groups, total = service.repository.groups(source, "product-groups", 1, 100)
        assert total == 10000 and len(groups) == 100
        assert groups[0][0].group_id == "g-00000" and groups[0][0].product_count == 0
        header, parts = service.repository.snapshot_status(source, "product-groups", 2)
        assert header.completed_at is not None and header.entry_count == 10000 and len(parts) == 200
        service.ingest(part("slow", 3, 0, 2, [{"id": "slow-1", "name": "慢组", "productCount": 1}]), token)
        service.ingest(part("new", 4, 0, 1, [{"id": "new-group", "name": None, "productCount": 8}]), token)
        service.ingest(part("slow", 3, 1, 2, [{"id": "slow-2", "name": "慢组2", "productCount": 2}]), token)
        groups, total = service.repository.groups(source, "product-groups", 1, 100)
        assert total == 1 and groups[0][0].group_id == "new-group"
        with pytest.raises(ReportingConflict):
            service.ingest(part("wrong-id", 4, 0, 1, []), token)
    print(f"snapshot groups=10000 chunks=200 concurrent=24 duplicate-retries=50 seconds={perf_counter()-begin:.2f}")


def test_actor_presence_concurrent_out_of_order(factory):
    source, token = "actors-" + uuid4().hex, uuid4()
    with factory() as session:
        session.add(ReportingSourceToken(source=source, token_id=token))
        session.commit()
    def send(index):
        actor, sequence = index % 100, 10 - index // 100
        value = body(source, f"actor-event-{index}", event_type="actor.status", task_id=None,
                     status="idle" if sequence == 10 else "working", detail={"stateSequence": sequence})
        value["subject"] = {"type": "actor", "id": f"actor-{actor}"}
        value["actor"] = {"id": f"actor-{actor}", "name": None}
        with factory() as session:
            return ReportingService(session).ingest(EventCreate.model_validate(value), token)[1]
    with ThreadPoolExecutor(max_workers=24) as pool:
        assert not any(pool.map(send, range(1000)))
    with factory() as session:
        rows, total = ReportingService(session).repository.latest_actors(source, 1, 100)
        assert total == 100 and all(r.state_sequence == 10 and r.status == "idle" for r in rows)
