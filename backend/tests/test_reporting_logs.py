import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.main import create_app
from app.modules.access.contracts import HumanPrincipal
from app.modules.reporting.api import get_reporting_principal
from app.modules.reporting.database import ReportingBase, get_reporting_session
from app.modules.reporting.exceptions import ReportingForbidden
from app.modules.reporting.log_service import LogService
from app.modules.reporting.models import LedgerDaily, ReportingEvent, ReportingLog, ReportingSourceToken, ReportingWorkCurrent
from app.siyu_log_agent import LOG_PATH, LogAgent, LogBuffer, LogMiddleware, LogRecord, RemoteDelivery


def event(**changes):
    return dict(dict(schemaVersion="1.0", eventId=str(uuid4()), occurredAt=datetime.now(UTC).isoformat(),
                     source="operations-center", category="operation", eventType="candidate.move", level="info"), **changes)


@pytest.fixture
def store():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    ReportingBase.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    token = uuid4()
    with factory.begin() as db:
        db.add(ReportingSourceToken(source="operations-center", token_id=token))
    yield factory, token
    engine.dispose()


def test_http_isolation_replay_and_whitelist(store, monkeypatch):
    factory, token = store
    app = create_app()

    def session():
        with factory() as db:
            yield db

    def identity(key):
        app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
            user_id=uuid4(), display_name="test", api_token_id=key)

    app.dependency_overrides[get_reporting_session] = session
    client = TestClient(app)
    body = event(ledgerTaskId=str(uuid4()), requestId=str(uuid4()))
    assert client.post(LOG_PATH, json=body).status_code == 401
    identity(token)
    monkeypatch.setattr(get_settings(), "reporting_logs_enabled", False)
    assert client.post(LOG_PATH, json=body).status_code == 503
    monkeypatch.setattr(get_settings(), "reporting_logs_enabled", True)
    for source in ("product-library", "control-center", "reporting"):
        assert client.post(LOG_PATH, json={**body, "source": source}).status_code == 403
    for name in ("detail", "eventType", "actorId", "objectId"):
        bad = client.post(LOG_PATH, json={**body, name: "private-test-value"})
        assert bad.status_code == 422 and "private-test-value" not in bad.text
    first = client.post(LOG_PATH, json=body)
    assert first.status_code == 201 and first.json()["eventId"] == body["eventId"]
    again = client.post(LOG_PATH, json=body)
    assert again.status_code == 200 and again.json()["duplicate"]
    assert first.json()["acceptedAt"] == again.json()["acceptedAt"]
    assert client.post(LOG_PATH, json={**body, "count": 2}).status_code == 409
    assert client.get(LOG_PATH).status_code == 403
    stats = LOG_PATH + "/summary"
    assert client.get(stats, params={"source": "product-library"}).status_code == 403
    assert client.get(stats, params={"source": body["source"]}).json() == []
    technical = event(category="interface", eventType="http.error", level="error", httpStatus=500, count=3)
    assert client.post(LOG_PATH, json=technical).status_code == 201
    assert client.get(stats, params={"source": body["source"]}).json() == [
        dict(source=body["source"], category="interface", level="error", records=1, occurrences=3)]
    identity(None)
    assert client.post(LOG_PATH, json=body).status_code == 403
    answer = client.get(LOG_PATH, params={"ledgerTaskId": body["ledgerTaskId"]})
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    assert answer.json()["items"][0]["event"]["requestId"] == body["requestId"]
    assert client.get(LOG_PATH, params={"requestId": str(uuid4())}).json()["items"] == []
    assert client.get(LOG_PATH, params={"cursor": "wrong"}).status_code == 422
    with factory() as db:
        for table in (ReportingEvent, ReportingWorkCurrent, LedgerDaily):
            assert db.scalar(select(func.count()).select_from(table)) == 0


def test_cursor_retention_and_equal_ids(store):
    factory, token = store
    now = datetime.now(UTC)
    with factory() as db:
        service = LogService(db)
        for category, action in (("operation", "candidate.move"), ("security", "auth.denied"),
                                 ("runtime", "started"), ("interface", "http.slow")):
            data = LogRecord.model_validate(event(category=category, eventType=action,
                                                  occurredAt=now, count=2, httpStatus=200))
            service.submit(data, token)
            with pytest.raises(ReportingForbidden):
                service.local(data)
            service.local(data.model_copy(update={"source": "reporting"}))
        first = service.read(limit=3)
        second = service.read(cursor=first.next_cursor, limit=5, end=first.end)
        assert second.next_cursor is None
        assert len({(x.event.event_id, x.event.source) for x in first.items + second.items}) == 8
        assert sum(row.occurrences for row in first.summary) == 16
        assert len(service.read(source="reporting", category="security").items) == 1
        assert service.cleanup(now + timedelta(days=30))[0] == 0
        for days, number in ((31, 4), (181, 2), (366, 2)):
            assert service.cleanup(now + timedelta(days=days))[0] == number
        assert not service.read().items


def test_restart_after_lost_ack_and_invalid_ack(store, tmp_path):
    factory, token = store
    path = tmp_path / "pending"
    spool = LogBuffer(path)
    spool.put(LogRecord.model_validate(event()))

    def lose_ack(data):
        with factory() as db:
            LogService(db).submit(data, token)
        raise TimeoutError

    assert not spool.deliver_one(lose_ack, 100)
    reopened = LogBuffer(path)
    assert not reopened.deliver_one(lose_ack, 101)
    assert not reopened.deliver_one(lambda record: (200, "wrong-id"), 103)
    with factory() as db:
        def confirm(data):
            ack = LogService(db).submit(data, token)
            assert ack.duplicate
            return 200, ack.event_id
        assert reopened.deliver_one(confirm, 110)
        assert not reopened.deliver_one(confirm, 120)
        assert db.scalar(select(func.count()).select_from(ReportingLog)) == 1


def test_spool_capacity_quarantine_and_unknown_version(tmp_path):
    spool = LogBuffer(tmp_path / "buffer", capacity=2)
    spool.put(LogRecord.model_validate(event(category="runtime", eventType="error")))
    spool.put(LogRecord.model_validate(event()))
    spool.put(LogRecord.model_validate(event(category="security", eventType="auth.denied")))
    with pytest.raises(OverflowError):
        spool.put(LogRecord.model_validate(event()))
    assert spool.deliver_one(lambda _: (409, None), 100)
    assert spool.deliver_one(lambda row: (201, str(row.event_id)), 101)
    assert not spool.deliver_one(lambda _: pytest.fail(), 999)
    with sqlite3.connect(spool.path) as db:
        assert db.execute("select count(*) from pending where blocked=1").fetchone() == (1,)
        db.execute("pragma user_version=7")
    db.close()
    with pytest.raises(ValueError):
        LogBuffer(spool.path).connect()


def test_private_input_excluded_and_disk_full_does_not_break_response(tmp_path, monkeypatch):
    sent = []
    agent = LogAgent("control-center", tmp_path, None)
    monkeypatch.setattr(agent.buffer, "put", sent.append)
    app = FastAPI()
    app.add_middleware(LogMiddleware, agent=agent)

    @app.post("/api/v1/auth/login")
    def login(request: Request):
        request.state.request_log_user_id = str(uuid4())
        return {"ok": True}

    @app.put("/api/v1/reporting/sources/{source}/tokens/{token_id}")
    def bind():
        return {}

    @app.get("/broken")
    def broken():
        raise RuntimeError("private-test-value")

    client = TestClient(app, raise_server_exceptions=False)
    assert client.post("/api/v1/auth/login?q=private-test-value", json={"value": "private-test-value"}).status_code == 200
    assert client.put("/api/v1/reporting/sources/other/tokens/" + str(uuid4())).status_code == 200
    assert client.get("/broken").status_code == 500
    assert [(x.source, x.event_type) for x in sent] == [
        ("control-center", "auth.login"), ("reporting", "source.change"), ("control-center", "http.error")]
    assert all("private-test-value" not in x.model_dump_json() for x in sent)
    assert sent[0].actor_id and sent[1].object_type == "token"
    def full(row):
        raise OSError
    monkeypatch.setattr(agent.buffer, "put", full)
    assert client.post("/api/v1/auth/login").status_code == 200
    assert agent.dropped == 1


def test_https_only_and_ack(tmp_path):
    file = tmp_path / "test-value"
    file.write_text(uuid4().hex, encoding="ascii")
    for base in ("http://local", "https://user@test", "https://test?foo=1", "https://test/other"):
        with pytest.raises(ValueError):
            RemoteDelivery(base, file)
    transport = RemoteDelivery("https://example.invalid", file)
    transport.client.close()
    data = LogRecord.model_validate(event())
    def post(req):
        assert req.url.path == LOG_PATH and "authorization" in req.headers
        assert req.read() and req.method == "POST"
        return httpx.Response(201, json={"eventId": str(data.event_id), "duplicate": False,
                                         "acceptedAt": datetime.now(UTC).isoformat()})
    with httpx.Client(transport=httpx.MockTransport(post)) as client:
        transport.client = client
        assert transport(data) == (201, str(data.event_id))

    for ack in ({"duplicate": False, "acceptedAt": "invalid"}, {"duplicate": True, "acceptedAt": data.occurred_at.isoformat()}):
        with httpx.Client(transport=httpx.MockTransport(
                lambda _: httpx.Response(201, json=dict(eventId=str(data.event_id), **ack)))) as client:
            transport.client = client
            assert transport(data) == (502, None)


def test_warning_aggregation_and_recovered_queue(tmp_path, monkeypatch):
    import logging
    agent = LogAgent("control-center", tmp_path, None)
    sent = []
    agent.dropped = 4
    monkeypatch.setattr(agent.buffer, "put", lambda _: (_ for _ in ()).throw(OSError()))
    agent.flush_counts()
    assert agent.dropped == 4
    for _ in range(3):
        agent.handle(logging.LogRecord("app.modules.reporting.verify", logging.ERROR, "", 1, "never-store-me", (), None))
    monkeypatch.setattr(agent.buffer, "put", sent.append)
    agent.flush_counts()
    assert agent.dropped == 0
    assert [(r.source, r.event_type, r.count) for r in sent] == [
        ("control-center", "queue.full", 4), ("reporting", "error", 3)]
    assert "never-store-me" not in str(sent)


def test_overview_vhost_allows_only_the_log_reader():
    import re
    from pathlib import Path

    host = Path(__file__).resolve().parents[2] / "deploy/production/host-nginx-mirgeagent.conf"
    config = host.read_text(encoding="utf-8")
    pattern, location = next((pattern, block) for pattern, block in
                            re.findall(r"location ~ (\S+) \{([^}]+)\}", config) if "reporting/" in pattern)
    assert re.fullmatch(pattern, LOG_PATH)
    assert "limit_except GET { deny all;" in location
    assert re.fullmatch(pattern, "/api/v1/reporting/overview")
    assert re.fullmatch(pattern, "/api/v1/reporting/inspection")
    assert not re.fullmatch(pattern, "/api/v1/reporting/inspection/ledger")
    for suffix in ("/summary", "/other", "s", "/"):
        assert not re.fullmatch(pattern, LOG_PATH + suffix)


def test_executors_are_device_or_guest_scoped_not_business_events(store, monkeypatch):
    from app.core.database import get_database_session
    from app.modules.workers.auth import get_worker_principal
    from app.modules.workers.service import WorkerPrincipal
    from app.siyu_log_agent import DEVICE_PATH

    factory, token = store
    app = create_app()

    def session():
        with factory() as db:
            yield db

    settings = get_settings()
    monkeypatch.setattr(settings, "reporting_logs_enabled", True)
    monkeypatch.setattr(settings, "reporting_execution_logs_enabled", False)
    app.dependency_overrides[get_reporting_session] = session
    client = TestClient(app)
    app.dependency_overrides[get_database_session] = session
    device, task, guest = uuid4(), str(uuid4()), uuid4()
    first = event(source="workstation", category="runtime", eventType="execution.start",
                  step="selection", taskId=task, attempt=2, shopId="41")
    assert client.post(DEVICE_PATH, json=first).status_code == 401
    app.dependency_overrides[get_worker_principal] = lambda: WorkerPrincipal(device_id=device)
    assert client.post(DEVICE_PATH, json=first).status_code == 503
    monkeypatch.setattr(settings, "reporting_execution_logs_enabled", True)
    assert client.post(DEVICE_PATH, json={**first, "deviceId": str(device)}).status_code == 403
    for foreign in [event(), event(source="guest-1688", category="runtime", eventType="execution.ok", step="batch")]:
        assert client.post(DEVICE_PATH, json=foreign).status_code == 403
    for key in ["detail", "windowId", "step", "taskId", "reason", "actorId"]:
        bad = client.post(DEVICE_PATH, json={**first, key: "sensitive-value"})
        assert bad.status_code == 422 and "sensitive-value" not in bad.text
    assert client.post(DEVICE_PATH, json=first).status_code == 201
    again = client.post(DEVICE_PATH, json=first)
    assert again.status_code == 200 and again.json()["duplicate"]
    assert client.post(DEVICE_PATH, json={**first, "level": "error"}).status_code == 409
    app.dependency_overrides[get_worker_principal] = lambda: WorkerPrincipal(device_id=uuid4())
    assert client.post(DEVICE_PATH, json=first).status_code == 409
    for source, step in [("listing-tool", "submit"), ("sourcing-1688", "shipping")]:
        item = event(source=source, category="runtime", eventType="execution.pending",
                     step=step, reason="unconfirmed", windowId="b" * 32)
        assert client.post(DEVICE_PATH, json=item).status_code == 201

    def identity(key):
        app.dependency_overrides[get_reporting_principal] = lambda: HumanPrincipal(
            user_id=uuid4(), display_name="test", api_token_id=key)

    identity(token)
    batch = event(source="guest-1688", category="runtime", eventType="execution.ack",
                  step="receipt", batchId=str(uuid4()))
    assert client.post(LOG_PATH, json=batch).status_code == 403
    assert client.post(LOG_PATH, json=event()).status_code == 201
    with factory.begin() as db:
        db.add(ReportingSourceToken(source="guest-1688", token_id=guest))
    identity(guest)
    assert client.post(LOG_PATH, json=first).status_code == 403
    assert client.post(LOG_PATH, json=batch).status_code == 201
    assert client.get(LOG_PATH, params={"executors": True}).status_code == 403
    identity(None)
    old = client.get(LOG_PATH).json()
    assert len(old["items"]) == 1 and len(old["summary"]) == 1
    assert old["items"][0]["event"]["source"] == "operations-center"
    page = client.get(LOG_PATH, params={"executors": True}).json()
    assert len(page["items"]) == len(page["summary"]) == 5
    app.dependency_overrides[get_worker_principal] = lambda: WorkerPrincipal(device_id=device)
    quit_log = event(source="siyu-manager", category="runtime", eventType="manager.quit",
                     step="workstation", softwareVersion="0.6.0.5", exitCode=0)
    for changes in ({"taskId": task}, {"step": "marketing"}, {"exitCode": -9}, {"message": "no text"},
                    {"eventType": "execution.failed"}, {"ledgerTaskId": str(uuid4())}, {"shopId": "1234"}):
        assert client.post(DEVICE_PATH, json={**quit_log, **changes}).status_code == 422
    assert client.post(DEVICE_PATH, json={**quit_log, "deviceId": str(uuid4())}).status_code == 403
    assert client.post(DEVICE_PATH, json=quit_log).status_code == 201
    assert client.post(DEVICE_PATH, json=quit_log).status_code == 200
    assert client.post(DEVICE_PATH, json={**quit_log, "step": "listing-tool"}).status_code == 409
    for step, kind, code in [("manager", "watching", None), ("listing-tool", "signal", -9),
                             ("listing-tool", "restart", None), ("workstation", "crash", 1)]:
        lifecycle = event(source="siyu-manager", category="runtime", eventType="manager." + kind,
                          step=step, exitCode=code)
        assert client.post(DEVICE_PATH, json=lifecycle).status_code == 201
    assert len(client.get(LOG_PATH, params={"executors": True}).json()["items"]) == 5
    selected = client.get(LOG_PATH, params={"source": "siyu-manager"}).json()
    assert len(selected["items"]) == 5
    assert all(it["event"]["deviceId"] == str(device) for it in selected["items"])
    assert len(client.get(LOG_PATH, params={"manager": True, "executors": True}).json()["items"]) == 10
    result = client.get(LOG_PATH, params={"executors": True, "taskId": task}).json()
    assert len(result["items"]) == 1 and result["items"][0]["event"]["deviceId"] == str(device)
    with factory() as db:
        for table in (ReportingEvent, ReportingWorkCurrent, LedgerDaily):
            assert db.scalar(select(func.count()).select_from(table)) == 0


@pytest.mark.parametrize("client,step,product", [
    ("sourcing-1688", "search", False), ("listing-tool", "listing", True),
    ("workstation", "marketing", True), ("workstation", "selection", False)])
def test_execution_link_late_server_ack_and_replay(store, monkeypatch, client, step, product):
    factory, token = store
    monkeypatch.setattr(get_settings(), "reporting_execution_logs_enabled", True)
    device, task, ledger = uuid4(), uuid4(), uuid4()
    with factory() as db:
        service = LogService(db)
        if client == "listing-tool":
            token = uuid4()
            db.add(ReportingSourceToken(source="product-library", token_id=token))
            db.flush()
        base = dict(taskId=str(task), source=client, category="runtime", eventType="execution.ok", step=step)
        if product or step=="selection":
            base.update(shopId="42")
        if client == "listing-tool":
            base.update(objectType="product", objectId="123456789")
        record = LogRecord.model_validate(event(**base))
        service.device(record, device)
        assert not service.read(ledger_id=ledger, executors=True).items
        source = "product-library" if client == "listing-tool" else "operations-center"
        anchor = event(taskId=str(task), ledgerTaskId=str(ledger), source=source,
                       eventType="ledger.mirror" if client == "listing-tool" else "ledger.observe",
                       area="products" if product else ("selection" if step=="selection" else "sourcing"),
                       objectType="product" if product else "candidate",
                       objectId="123456789" if product else str(uuid4()), shopId=base.get("shopId"))
        service.submit(LogRecord.model_validate(anchor), token)
        service.device(record, device)
        for change in (dict(taskId=str(uuid4())), dict(step="session"), dict(ledgerTaskId=str(uuid4()))):
            service.device(LogRecord.model_validate(event(**{**base, **change})), device)
        if product:
            service.device(LogRecord.model_validate(event(**{**base, "shopId": "43"})), device)
        if client == "listing-tool":
            service.device(LogRecord.model_validate(event(**{**base, "objectId": "123456788"})), device)
        assert len(service.read(ledger_id=ledger).items) == 1
        page = service.read(ledger_id=ledger, executors=True, limit=1)
        assert sum(row.records for row in page.summary) == 2
        follow = service.read(ledger_id=ledger, executors=True, cursor=page.next_cursor)
        assert len(follow.items) == 1
        assert follow.items[0].event.ledger_task_id == ledger
        assert service.read(ledger_id=ledger, source=client).items[0].event.event_id == record.event_id
        def resolved():
            return next(item.event.ledger_task_id for item in service.read(
                task_id=task, executors=True).items if item.event.event_id == record.event_id)
        assert resolved() == ledger
        assert db.get(ReportingLog, (client, str(record.event_id))).ledger_task_id is None
        if step == "marketing":
            copy = {**anchor, "ledgerTaskId": str(uuid4()), "eventId": str(uuid4()), "objectId": "987654321"}
            service.submit(LogRecord.model_validate(copy), token)
            assert resolved() is None
            assert len(service.read(ledger_id=ledger, source=client).items) == 1


def test_collector_logs_are_attributed_only_by_verified_native_task(store, monkeypatch, tmp_path):
    factory, token = store
    monkeypatch.setattr(get_settings(), "reporting_execution_logs_enabled", True)
    task, candidate, ledger = uuid4(), uuid4(), uuid4()
    agent = LogAgent("operations-center", tmp_path, None, capacity=1)
    payload = dict(window_id=uuid4().hex, task_id=task, object_type="candidate", object_id=str(candidate),
                   event_id=uuid4(), occurred_at=datetime.now(UTC), step="capture",
                   event_type="execution.ok", level="info", software_version="0.4.8")
    assert agent.collector(**payload) and agent.collector(**payload)
    assert not agent.collector(**{**payload, "level":"error"})
    sent = []
    assert agent.buffer.deliver_one(lambda e: (sent.append(e) or 201, str(e.event_id)), 1)
    assert len(sent) == 1
    log = sent[0]
    with factory() as db:
        service = LogService(db)
        with pytest.raises(ReportingForbidden):
            service.device(log, uuid4())
        with pytest.raises(ReportingForbidden):
            service.submit(log, uuid4())
        assert not service.submit(log, token).duplicate
        assert service.submit(log, token).duplicate
        assert not service.read(executors=True, manager=True).items
        assert service.read(source="douyin-collector").items[0].event.ledger_task_id is None
        for other in (dict(objectId=str(uuid4())), dict(taskId=str(uuid4())), dict(area="sourcing")):
            data = event(area="collection", ledgerTaskId=str(uuid4()), eventType="ledger.observe",
                         objectType="candidate", objectId=str(candidate), taskId=str(task))
            service.submit(LogRecord.model_validate({**data, **other}), token)
        assert service.read(source="douyin-collector").items[0].event.ledger_task_id is None
        anchor = event(area="collection", ledgerTaskId=str(ledger), eventType="ledger.observe",
                       objectType="candidate", objectId=str(candidate), taskId=str(task))
        service.submit(LogRecord.model_validate(anchor), token)
        assert service.read(source="douyin-collector", ledger_id=ledger).items[0].event.event_id == log.event_id
        assert service.read(source="douyin-collector").items[0].event.ledger_task_id == ledger
        assert len(service.read(ledger_id=ledger, executors=True, collector=True).items) == 2
        assert db.get(ReportingLog, ("douyin-collector", str(log.event_id))).ledger_task_id is None
        assert db.scalar(select(func.count()).select_from(ReportingEvent)) == 0
        with pytest.raises(ReportingForbidden):
            service.submit(log.model_copy(update={"ledger_task_id":ledger}), token)
    for invalid in (dict(deviceId=str(uuid4())), dict(step="session"),
                    dict(objectType="product"), dict(windowId=None), dict(message="not allowed")):
        with pytest.raises(ValueError):
            LogRecord.model_validate({**log.wire(), **invalid})
