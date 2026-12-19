import json
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

import httpx

from siyu_guard import execution_logs as logs
from siyu_guard.reporting import report_once
from siyu_guard.storage import read_json, write_json
from siyu_log_agent import DEVICE_PATH, LogRecord


def _record(source, step):
    return LogRecord(schemaVersion="1.0", category="runtime", eventId=uuid4(), source=source,
                     occurredAt=datetime.now(UTC), eventType="execution.start", level="info", step=step)


def test_logs_opt_in_only_after_heartbeat_and_old_receiver_disables_route(tmp_path, monkeypatch):
    guard, runtime = tmp_path / "guard", tmp_path / "runtime"
    route = guard / "execution-v1/route.json"
    identity = str(uuid4())
    write_json(runtime / "config.json", {"server_url": "https://center.example", "device_id": identity,
               "device_token_protected": "test"})
    write_json(guard / "status.json", {"updated_at": 15, "items": []})
    monkeypatch.setattr(logs, "drain", lambda *_: None)

    def check(status, headers):
        def factory(**kw):
            return httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status, headers=headers)), **kw)
        return report_once(guard, runtime, lambda _: "synthetic", client_factory=factory, now=lambda: 16)

    assert not check(403, {"X-Execution-Logs": "1"}) and not route.exists()
    assert check(204, {}) and not route.exists()
    assert check(204, {"X-Execution-Logs": "1"})
    assert read_json(route, None) == {"version": 1, "deviceId": identity}
    assert check(204, {}) and read_json(route, None)["deviceId"] is None
    monkeypatch.setattr(logs, "write_json", lambda *_: 1/0)
    assert check(204, {"X-Execution-Logs": "1"})


def test_drain_uses_v1_reclaim_quarantine_and_per_device_isolation(tmp_path):
    identity = str(uuid4())
    folder = tmp_path / identity
    path = folder / "listing-tool-logs-v1.sqlite3"
    spool = logs.LogBuffer(path)
    spool.put(_record("workstation", "marketing"))  # wrong producer
    spool.put(_record("listing-tool", "image"))
    with sqlite3.connect(path) as db:
        db.execute("UPDATE pending SET id=? WHERE rowid=2", (str(uuid4()),))
    item = _record("listing-tool", "listing")
    spool.put(item)
    other = tmp_path / str(uuid4()) / path.name
    logs.LogBuffer(other).put(_record("listing-tool", "submit"))
    calls = []

    def handler(request):
        assert request.url.path == DEVICE_PATH and request.headers["X-Device-ID"] == identity
        payload = json.loads(request.content)
        calls.append(payload)
        if len(calls) == 1:
            raise httpx.ReadTimeout("lost response")
        return httpx.Response(200, json={"eventId": payload["eventId"], "duplicate": True,
                                        "acceptedAt": datetime.now(UTC).isoformat()})

    def factory(**kw):
        assert not kw["trust_env"] and not kw["follow_redirects"]
        return httpx.Client(transport=httpx.MockTransport(handler), **kw)
    args = folder, "https://center.example", {"X-Device-ID": identity}
    logs.drain(*args, client_factory=factory)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT blocked FROM pending ORDER BY rowid").fetchall() == [(1,), (1,), (0,)]
        db.execute("UPDATE pending SET due=0")
    logs.drain(*args, client_factory=factory)
    assert calls == [item.wire(), item.wire()]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT blocked FROM pending").fetchall() == [(1,), (1,)]
    with sqlite3.connect(other) as db:
        assert db.execute("SELECT count(*) FROM pending").fetchone()[0] == 1
