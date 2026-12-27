"""Shared server producer. Also shipped as a single read-only module to the other two APIs."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

COLLECTOR = "douyin-collector"
MANAGER = "siyu-manager"
DEVICE_SOURCES = ("sourcing-1688", "workstation", "listing-tool", MANAGER)
MANAGER_EVENTS = {"manager." + code for code in (
    "attached", "started", "quit", "crash", "signal", "unknown", "wrongPath", "failed", "restart",
    "watching", "updating", "updated", "rollback", "rejected", "waiting", "suspended")}
EXECUTION_STEPS = {
    COLLECTOR: {"session", "capture", "receipt", "update"},
    "sourcing-1688": {"search", "detail", "shipping", "session", "receipt"},
    "guest-1688": {"batch", "search", "detail", "receipt", "cleanup"},
    "listing-tool": {"image", "submit", "listing", "session", "receipt"},
    "workstation": {"selection", "marketing", "precheck", "products", "skill", "session", "receipt"},
}
EXECUTION_EVENTS = {"execution.start", "execution.ok", "execution.failed", "execution.pending",
                    "execution.retry", "execution.ack", "execution.expired", "execution.verify"}
Source = Literal["operations-center", "product-library", "control-center", "reporting",
                 "sourcing-1688", "guest-1688", "listing-tool", "workstation", "siyu-manager", "douyin-collector"]
Category = Literal["runtime", "interface", "operation", "security"]
Level = Literal["info", "warning", "error"]
Reason = Literal["expired", "verify", "network", "missing_data", "rule", "rejected", "unconfirmed",
                 "conflict", "system", "unauthorized", "forbidden", "throttled", "slow", "invalid", "capacity"]
KINDS = {
    "runtime": {"started", "stopping", "warning", "error", "queue.full", "delivery.blocked"} | EXECUTION_EVENTS,
    "interface": {"http.error", "http.slow"},
    "operation": {"candidate.move", "capture.correct", "price.change", "group.change", "rule.change",
                  "product.move", "product.update", "product.delete", "transfer.request", "task.change",
                  "ledger.register", "ledger.observe", "ledger.mirror", "schedule.change", "device.change"},
    "security": {"auth.denied", "auth.login", "auth.logout", "token.change", "token.reveal",
                 "access.change", "source.change"},
}
PRODUCT_ID = re.compile(r"(?:[a-zA-Z][a-zA-Z0-9_-]{1,63}:)?[0-9]{8,128}")
LOG_PATH = "/api/v1/reporting/logs"
DEVICE_PATH = "/api/v1/worker/execution-logs"
EXTERNAL = ("operations-center", "product-library", "guest-1688")
logger = logging.getLogger("siyu.logs")


class LogRecord(BaseModel):
    """No free text, headers, body, raw URLs, arbitrary detail or exception strings."""
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)
    schema_version: Literal["1.0"]
    source: Source
    event_id: UUID
    occurred_at: AwareDatetime
    category: Category
    event_type: str = Field(max_length=32)
    level: Level
    reason: Reason | None = None
    software_version: str | None = Field(default=None, pattern=r"^(?:[a-f0-9]{7,40}|[0-9]{1,4}(?:\.[0-9]{1,5}){1,3})$")
    device_id: UUID | None = None
    window_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    batch_id: UUID | None = None
    attempt: int | None = Field(default=None, ge=1, le=999999999, strict=True)
    step: str | None = Field(default=None, max_length=24)
    exit_code: int | None = Field(default=None, ge=-127, le=255, strict=True)
    actor_id: UUID | Literal["master", "legacy-admin", "legacy-rpa"] | None = None
    request_id: UUID | None = None
    ledger_task_id: UUID | None = None
    task_id: UUID | None = None
    attempt_id: UUID | None = None
    object_type: Literal["candidate", "product", "group", "token", "user", "team", "device", "task", "strategy"] | None = None
    object_id: str | None = Field(default=None, max_length=128)
    shop_id: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,31}$")
    group_id: UUID | None = None
    previous_group_id: UUID | None = None
    operation: str | None = Field(default=None, max_length=32)
    area: Literal["ledger", "collection", "sourcing", "selection", "candidates", "products", "accounts",
                  "devices", "workstations", "reporting", "tasks", "groups", "other"] | None = None
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"] | None = None
    http_status: int | None = Field(default=None, strict=True, ge=100, le=599)
    duration_ms: int | None = Field(default=None, strict=True, ge=0)
    affected_count: int | None = Field(default=None, strict=True, ge=0, le=200)
    count: int = Field(default=1, ge=1, le=2147483647, strict=True)

    @model_validator(mode="after")
    def safe_codes(self):
        if self.source == MANAGER:
            allowed = {"schema_version", "event_id", "source", "occurred_at", "event_type", "level",
                       "category", "device_id", "software_version", "step", "exit_code"}
            if (self.category != "runtime" or self.event_type not in MANAGER_EVENTS
                    or self.step not in {"manager", "workstation", "listing-tool"}
                    or (self.step == "manager") != (self.event_type == "manager.watching")
                    or any(k not in allowed and getattr(self, k) is not None for k in self.model_fields_set
                           if k != "count") or self.count != 1):
                raise ValueError("invalid manager log")
            code = self.exit_code
            if ((self.event_type == "manager.signal") != (code is not None and code < 0)
                    or (self.event_type == "manager.crash") != (code is not None and code > 0)
                    or (code == 0 and self.event_type not in {"manager.quit", "manager.suspended"})):
                raise ValueError("invalid manager exit")
            self.occurred_at = self.occurred_at.astimezone(UTC)
            return self
        if self.exit_code is not None:
            raise ValueError("invalid exit source")
        if self.event_type not in KINDS[self.category]:
            raise ValueError("invalid log event")
        if self.batch_id is not None and self.source != "guest-1688":
            raise ValueError("invalid batch source")
        if self.source in EXECUTION_STEPS:
            if self.category != "runtime" or self.actor_id is not None or self.operation is not None:
                raise ValueError("invalid execution log")
            if self.event_type in EXECUTION_EVENTS:
                if self.step not in EXECUTION_STEPS[self.source]:
                    raise ValueError("invalid execution step")
            elif self.step is not None or self.source in DEVICE_SOURCES:
                raise ValueError("invalid execution event")
        elif self.step or self.event_type in EXECUTION_EVENTS:
            raise ValueError("invalid producer")
        if self.source == COLLECTOR:
            task_event = self.step in ("capture", "receipt")
            fields = {"schema_version", "source", "event_id", "occurred_at", "category", "event_type", "step",
                      "level", "reason", "software_version", "window_id", "area", "object_id", "object_type", "task_id", "ledger_task_id"}
            if (self.event_type not in EXECUTION_EVENTS or self.step is None or self.area != "collection"
                    or self.window_id is None or self.software_version is None or self.count != 1
                    or any(k not in fields and k != "count" and getattr(self, k) is not None for k in self.model_fields_set)
                    or task_event != (self.task_id is not None) or task_event != (self.object_id is not None)
                    or (task_event and self.object_type != "candidate")):
                raise ValueError("invalid collector event")
        elif (self.device_id is not None or self.window_id is not None) and self.source not in DEVICE_SOURCES:
            raise ValueError("invalid device source")
        if (self.object_id is None) != (self.object_type is None):
            raise ValueError("incomplete object")
        if self.object_id is not None:
            if self.object_type == "product":
                if not PRODUCT_ID.fullmatch(self.object_id):
                    raise ValueError("invalid product ID")
            else:
                self.object_id = str(UUID(self.object_id))
        if self.operation is not None and self.operation not in KINDS["operation"] | KINDS["security"]:
            raise ValueError("invalid operation code")
        if self.category == "interface" and self.http_status is None:
            raise ValueError("missing status")
        self.occurred_at = self.occurred_at.astimezone(UTC)
        return self

    def wire(self):
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


def _uuid(value):
    try:
        return UUID(str(value))
    except ValueError:
        return None


class LogBuffer:
    """One versioned spool per server process family, outside all business queues."""

    def __init__(self, path: Path, capacity=10000):
        self.path = path
        self.capacity = capacity
        self._ready = False
        self._lock = threading.Lock()

    def connect(self):
        if not self._ready:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with closing(sqlite3.connect(self.path, timeout=0.1)) as db:
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                    if version not in (0, 1):
                        raise ValueError("unsupported log buffer")
                    db.executescript("""
                        CREATE TABLE IF NOT EXISTS pending (
                            id TEXT PRIMARY KEY, payload TEXT NOT NULL, priority INTEGER NOT NULL,
                            due INTEGER DEFAULT 0, failures INTEGER DEFAULT 0, blocked INTEGER DEFAULT 0);
                        CREATE INDEX IF NOT EXISTS due_logs ON pending(blocked,due);
                        PRAGMA user_version=1;
                    """)
                self._ready = True
        return sqlite3.connect(self.path, timeout=0.1, isolation_level=None)

    def put(self, item: LogRecord):
        critical = int(item.category in ("operation", "security"))
        evicted = False
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            payload = json.dumps(item.wire(), separators=(",", ":"))
            if item.source == COLLECTOR:
                # A lost HTTP acknowledgement can arrive while the original is still queued.
                previous = db.execute("SELECT payload FROM pending WHERE id=?", (str(item.event_id),)).fetchone()
                if previous:
                    if previous[0] != payload:
                        raise ValueError("conflicting log event")
                    return False
            if db.execute("SELECT count(*) FROM pending").fetchone()[0] >= self.capacity:
                if not critical or not db.execute(
                    "DELETE FROM pending WHERE rowid=(SELECT rowid FROM pending WHERE priority=0 AND blocked=0 LIMIT 1)"
                ).rowcount:
                    raise OverflowError("log buffer full")
                evicted = True
            db.execute("INSERT INTO pending(id,payload,priority) VALUES(?,?,?)",
                       (str(item.event_id), payload, critical))
            db.commit()
        return evicted

    def deliver_one(self, send, now):
        with closing(self.connect()) as db:
            row = db.execute("SELECT id,payload,failures FROM pending WHERE blocked=0 AND due<=? "
                             "ORDER BY due,rowid LIMIT 1", (now,)).fetchone()
            if not row:
                return False
            key, payload, failures = row
            # Network I/O outside the lock. Another process can reclaim after a crash.
            if not db.execute("UPDATE pending SET due=? WHERE id=? AND due<=?", (now + 30, key, now)).rowcount:
                return True
            try:
                event = LogRecord.model_validate_json(payload)
                if str(event.event_id) != key:
                    raise ValueError("mismatched spool identity")
            except ValueError:
                status, ack = 422, None
            else:
                try:
                    status, ack = send(event)
                except Exception:
                    status, ack = 503, None
            if status in (200, 201) and ack == key:
                db.execute("DELETE FROM pending WHERE id=?", (key,))
                return True
            blocked = int(status in (409, 422))
            delay = min(300, 2 ** min(failures + 1, 9))
            db.execute("UPDATE pending SET failures=failures+1,due=?,blocked=? WHERE id=?",
                       (now + delay, blocked, key))
            if blocked or failures == 0:
                logger.warning("log delivery deferred (status=%d, blocked=%d)", status, blocked)
            return bool(blocked)


class RemoteDelivery:
    def __init__(self, origin, token_file):
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or
                parsed.password is not None or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError("invalid log destination")
        self.url = origin.rstrip("/") + LOG_PATH
        self.token_file = Path(token_file)
        self.client = httpx.Client(timeout=4, trust_env=False, follow_redirects=False)

    def __call__(self, record):
        if self.token_file.is_symlink() or not self.token_file.is_file():
            raise ValueError("invalid credential path")
        with self.token_file.open(encoding="ascii") as f:
            token = f.read(2049).strip()
        if not token or len(token) > 2048 or any(c.isspace() or not c.isprintable() for c in token):
            raise ValueError("invalid credential")
        return send_record(self.client, self.url, {"Authorization": "Bearer " + token}, record)


def send_record(client, url, headers, record):
    with client.stream("POST", url, json=record.wire(), headers=headers) as response:
        if response.status_code not in (200, 201):
            return response.status_code, None
        raw = bytearray()
        for chunk in response.iter_bytes():
            raw.extend(chunk)
            if len(raw) > 2048:
                return 502, None
        body = json.loads(raw)
        if body.get("duplicate") is not (response.status_code == 200):
            return 502, None
        try:
            if datetime.fromisoformat(body.get("acceptedAt")).tzinfo is None:
                return 502, None
        except (TypeError, ValueError):
            return 502, None
        return response.status_code, body.get("eventId")


def _action(path, method):
    if method not in ("PUT", "POST", "DELETE", "PATCH"):
        return None
    if path.startswith(("/api/v1/api-tokens", "/api/v1/tokens")):
        return "token.reveal" if path.endswith("/reveal") else "token.change"
    if path.startswith("/api/v1/reporting/sources/"):
        return "source.change"
    if path in ("/api/v1/auth/login", "/api/v1/auth/logout"):
        return "auth." + path.rsplit("/", 1)[1]
    if path.startswith(("/api/v1/access-management/", "/api/v1/users/")):
        return "access.change"
    if path.startswith("/api/v1/devices"):
        return "access.change" if "/worker-credential/" in path else "device.change"
    if path.startswith("/api/v1/tasks"):
        return "task.change"
    if path.endswith("/ledger-rule"):
        return "rule.change"
    if path.startswith(("/api/v1/groups", "/api/v1/product-groups")):
        return "group.change"
    if path.endswith(("/pricing-plan", "/pricing-correction", "/sale-price")):
        return "price.change"
    if path.startswith("/api/v1/strategies") or path.startswith("/api/v1/schedules"):
        return "schedule.change"
    return {
        "/api/v1/candidates/{candidate_id}/group": "candidate.move",
        "/api/v1/candidates/{candidate_id}/capture/correction": "capture.correct",
        "/api/v1/candidates/{candidate_id}/sourcing/transfer": "transfer.request",
        "/api/v1/products/group": "product.move",
        "/api/v1/products/{product_id}": "product.update",
        "/api/v1/products/delete": "product.delete",
        "/api/v1/task-ledger/register": "ledger.register",
        "/api/v1/task-ledger/events": "ledger.observe",
    }.get(path)


def _area(path):
    # Use the matched route template only. Never serialize user-controlled URL segments.
    if path.startswith("/api/v1/"):
        section = path.split("/")[3]
        if section == "candidates" and "/sourcing" in path:
            return "sourcing"
        if section in ("collection", "sourcing", "candidates", "products", "devices", "workstations",
                       "reporting", "tasks", "groups"):
            return section
        if section in ("auth", "api-tokens", "access-management", "tokens"):
            return "accounts"
        if section in ("selection-runs", "strategies"):
            return "selection"
        if section == "task-ledger":
            return "ledger"
    return "other"


def _reason(status):
    if status >= 500:
        return "network" if status in (502, 504) else "system"
    return {401: "unauthorized", 403: "forbidden", 409: "conflict", 422: "invalid",
            429: "throttled"}.get(status, "rejected" if status >= 400 else None)


def _context(scope):
    state = scope.get("state", {})
    actor = str(state.get("log_actor") or state.get("request_log_user_id") or "").removeprefix("token:")
    result = dict(request_id=_uuid(state.get("request_id")) or uuid4(),
                  actor_id=actor if actor in ("master", "legacy-admin", "legacy-rpa") else _uuid(actor))
    for key, value in scope.get("path_params", {}).items():
        kind = key.removesuffix("_id")
        if kind in ("candidate", "token", "group", "user", "team", "device", "task", "strategy") and _uuid(value):
            result.update(object_type=kind, object_id=str(_uuid(value)))
            break
        if kind == "product" and PRODUCT_ID.fullmatch(str(value)):
            result.update(object_type="product", object_id=str(value))
            break
    result.update(state.get("log_context", {}))
    if result.get("object_type") == "product" and not PRODUCT_ID.fullmatch(str(result.get("object_id"))):
        # Some imported local product keys are opaque. Never serialize an arbitrary key.
        result.pop("object_type")
        result.pop("object_id", None)
    return result


class LogAgent(logging.Handler):
    """No sending from a request thread. A single short local commit precedes the response."""

    def __init__(self, source, directory, deliver, version=None, capacity=10000):
        super().__init__(level=logging.WARNING)
        self.source = source
        self.buffer = LogBuffer(Path(directory) / (source + "-logs-v1.sqlite3"), capacity)
        self.deliver = deliver
        self.version = version
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.worker = threading.Thread(target=self._run, name="technical-logs", daemon=True)
        self._counts = {}
        self._next_warning = 0.0
        self.dropped = 0

    def _warn(self, *, lost=True):
        if lost:
            with self.lock:
                self.dropped += 1
        if self._next_warning <= time.monotonic():
            self._next_warning = time.monotonic() + 60
            logger.error("technical log queue unavailable, check storage and configuration")

    def record(self, category, action, level="info", *, source=None, **context):
        try:
            item = LogRecord(schema_version="1.0", source=source or self.source, event_id=uuid4(),
                             occurred_at=datetime.now(UTC), software_version=self.version,
                             category=category, event_type=action, level=level, **context)
            if self.buffer.put(item):
                self._warn()
            self.wake.set()
            return True
        except Exception:
            self._warn()
            return False

    def collector(self, **fields):
        """Accept a typed, verified observation from the native Operations worker route only."""
        if self.source != "operations-center" or fields.get("ledger_task_id") is not None:
            return False
        try:
            item = LogRecord(schema_version="1.0", source=COLLECTOR, category="runtime", area="collection", **fields)
            self.buffer.put(item)
            self.wake.set()
            return True
        except Exception:
            self._warn()
            return False

    def emit(self, record):
        # Runtime warning text can contain platform data. Only send source, severity and frequency.
        if not record.name.startswith("app.") or record.name == "app.request":
            return
        source = "reporting" if self.source == "control-center" and record.name.startswith(
            "app.modules.reporting") else self.source
        kind = "error" if record.levelno >= logging.ERROR else "warning"
        key = source, kind
        self._counts[key] = self._counts.get(key, 0) + 1

    def flush_counts(self):
        with self.lock:
            counts, self._counts = self._counts, {}
            dropped, self.dropped = self.dropped, 0
        if dropped and not self.record("runtime", "queue.full", "error", count=dropped, reason="capacity"):
            with self.lock:
                self.dropped += dropped - 1
        for (source, kind), count in counts.items():
            self.record("runtime", kind, kind, source=source, count=count, reason="system")

    def _run(self):
        next_flush = 0
        while not self.stop.is_set():
            self.wake.clear()
            try:
                if time.monotonic() >= next_flush:
                    self.flush_counts()
                    next_flush = time.monotonic() + 60
                if self.buffer.deliver_one(self.deliver, int(time.time())):
                    continue
            except Exception:
                self._warn(lost=False)
            self.wake.wait(2)
        if isinstance(self.deliver, RemoteDelivery):
            self.deliver.client.close()

    def start(self):
        logging.getLogger("app").addHandler(self)
        self.worker.start()
        self.record("runtime", "started")
        if self.source == "control-center":
            self.record("runtime", "started", source="reporting")

    def shutdown(self):
        logging.getLogger("app").removeHandler(self)
        self.flush_counts()
        self.record("runtime", "stopping")
        if self.source == "control-center":
            self.record("runtime", "stopping", source="reporting")
        self.stop.set()
        self.wake.set()
        self.worker.join(timeout=5)

    def outcome(self, scope, status, elapsed):
        try:
            self._outcome(scope, status, elapsed)
        except Exception:
            self._warn()

    def _outcome(self, scope, status, elapsed):
        path = getattr(scope.get("route"), "path", "")
        method = scope["method"]
        source = self.source
        if source == "control-center" and path.startswith("/api/v1/reporting/"):
            source = "reporting"
        action = _action(path, method)
        if path in (LOG_PATH, LOG_PATH + "/summary", DEVICE_PATH) and status not in (401, 403):
            return  # never log log shipments, their retries or reads
        target = action
        if status in (401, 403):
            action = "auth.denied"
        reason = _reason(status)
        level = "error" if status >= 500 else "warning" if status >= 400 else "info"
        if action:
            category = "security" if action in KINDS["security"] else "operation"
            if elapsed >= 3000 and not reason:
                level, reason = "warning", "slow"
        elif status >= 400:
            category, action = "interface", "http.error"
        elif elapsed >= 3000:
            category, action, level, reason = "interface", "http.slow", "warning", "slow"
        else:
            return
        context = _context(scope)
        self.record(category, action, level, source=source, method=method, http_status=status,
                    area=_area(path), operation=target if target != action else None,
                    duration_ms=elapsed, reason=reason, **context)


class LogMiddleware:
    def __init__(self, app, agent):
        self.app, self.agent = app, agent

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            try:
                await asyncio.to_thread(self.agent.start)
            except Exception:
                logger.error("technical log collector failed to start")
            try:
                return await self.app(scope, receive, send)
            finally:
                if self.agent.worker.is_alive():
                    await asyncio.to_thread(self.agent.shutdown)
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        start = time.monotonic()
        sent = False

        async def capture(message):
            nonlocal sent
            if message["type"] == "http.response.start":
                sent = True
                status = message["status"]
                elapsed = int((time.monotonic() - start) * 1000)
                path = getattr(scope.get("route"), "path", "")
                if status >= 400 or elapsed >= 3000 or _action(path, scope["method"]):
                    await asyncio.to_thread(self.agent.outcome, scope, status, elapsed)
            await send(message)

        try:
            await self.app(scope, receive, capture)
        except Exception:
            if not sent:
                await asyncio.to_thread(self.agent.outcome, scope, 500, int((time.monotonic() - start) * 1000))
            raise


def install(app, source, deliver=None):
    """Called only when explicitly enabled. No default destination or credential."""
    try:
        directory = Path(os.environ["SIYU_LOG_BUFFER_DIR"])
        if not directory.is_absolute() or directory.is_symlink():
            raise ValueError("need a persistent absolute spool directory")
        if source in EXTERNAL:
            deliver = RemoteDelivery(os.environ["SIYU_LOG_ORIGIN"], os.environ["SIYU_LOG_TOKEN_FILE"])
        version = os.environ.get("SIYU_LOG_VERSION")
        if version and not re.fullmatch(r"[0-9a-f]{7,40}|[0-9]{1,4}(?:\.[0-9]{1,5}){1,3}", version):
            logger.warning("technical log version ignored, expected a commit or release number")
            version = None
        agent = LogAgent(source, directory, deliver, version)
        app.add_middleware(LogMiddleware, agent=agent)
        app.state.log_agent = agent
    except Exception:
        logger.error("technical logging disabled, check its configuration")
