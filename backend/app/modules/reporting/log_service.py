"""Technical observations never update task status, heartbeat leases or daily business counts."""
import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.core.config import get_settings
from app.siyu_log_agent import COLLECTOR, DEVICE_SOURCES, EXTERNAL, Category, Level, LogRecord, Source

from .exceptions import ReportingConflict, ReportingCursorInvalid, ReportingForbidden, ReportingUnavailable
from .log_repository import LogRepository
from .pagination import decode_cursor, encode_cursor
from .repository import ReportingRepository
from .schemas import Contract, Receipt

DAYS = {"runtime": 30, "interface": 30, "operation": 180, "security": 365}
BUDGET = 3_000_000_000


class LogItem(Contract):
    event: LogRecord
    accepted_at: datetime


class LogCount(Contract):
    source: Source
    category: Category
    level: Level
    records: int
    occurrences: int


class LogPage(Contract):
    items: list[LogItem]
    summary: list[LogCount]
    next_cursor: str | None
    start: datetime
    end: datetime
    storage_bytes: int | None
    budget_bytes: int = BUDGET


def _utc(value):
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


class LogService:
    def __init__(self, session):
        self.session = session
        self.repo = LogRepository(session)

    def submit(self, data: LogRecord, token: UUID | None) -> Receipt:
        # The plugin never receives a reporting credential. Operations validates window and task.
        if data.source == COLLECTOR and data.ledger_task_id is not None:
            raise ReportingForbidden()
        producer = "operations-center" if data.source == COLLECTOR else data.source
        if token is None or producer not in EXTERNAL or not ReportingRepository(self.session).authorized(producer, token):
            raise ReportingForbidden()
        if data.source in ("guest-1688", COLLECTOR) and not get_settings().reporting_execution_logs_enabled:
            raise ReportingUnavailable()
        return self._save(data, token)

    def device(self, data: LogRecord, device_id: UUID) -> Receipt:
        if not get_settings().reporting_execution_logs_enabled:
            raise ReportingUnavailable()
        if data.source not in DEVICE_SOURCES or data.device_id is not None:
            raise ReportingForbidden()
        return self._save(data.model_copy(update={"device_id": device_id}), None)

    def local(self, data: LogRecord) -> Receipt:
        if data.source == COLLECTOR or data.source in EXTERNAL or data.source in DEVICE_SOURCES:
            raise ReportingForbidden()
        return self._save(data, None)

    def _save(self, data, token):
        now = datetime.now(UTC)
        wire = data.wire()
        digest = hashlib.sha256(json.dumps(wire, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        row, duplicate = self.repo.insert_once(
            source=data.source, event_id=str(data.event_id), occurred_at=data.occurred_at, accepted_at=now,
            expires_at=now + timedelta(days=DAYS[data.category]), level=data.level, category=data.category,
            ledger_task_id=data.ledger_task_id, request_id=data.request_id, producer_token_id=token,
            payload=wire, digest=digest)
        if row is None:
            raise ReportingUnavailable()
        if row.digest != digest or row.payload != wire:
            raise ReportingConflict()
        receipt = Receipt(event_id=row.event_id, accepted_at=_utc(row.accepted_at), duplicate=duplicate)
        self.session.commit()
        return receipt

    @staticmethod
    def _summary(counts):
        return [LogCount(source=s, category=c, level=l, records=n, occurrences=k) for s, c, l, n, k in counts]

    def exceptions(self, source, token):
        if token is None or not ReportingRepository(self.session).authorized(source, token):
            raise ReportingForbidden()
        now = datetime.now(UTC)
        return self._summary(self.repo.exceptions(source, now - timedelta(days=1), now))

    def read(self, *, source=None, category=None, level=None, start=None, end=None,
             ledger_id=None, request_id=None, cursor=None, limit=30, task_id=None, executors=False, manager=False,
             collector=False, signals_only=False, page_only=False):
        end = _utc(end or datetime.now(UTC))
        start = _utc(start) if start else end - timedelta(days=1)
        if start >= end or (not page_only and end - start > timedelta(days=92)):
            raise ReportingCursorInvalid()
        rows, counts = self.repo.search(source=source, category=category, level=level, start=start, end=end,
            ledger_id=ledger_id, request_id=request_id, task_id=task_id, executors=executors, manager=manager, collector=collector,
            cursor=decode_cursor(cursor) if cursor else None, limit=limit, signals_only=signals_only,
            page_only=page_only)
        page = rows[:limit]
        associations = {} if ledger_id else self.repo.associations(page)
        items = []
        for row in page:
            record = LogRecord.model_validate(row.payload)
            # Only decorate the response. Never modify a signed/deduplicated event.
            if record.ledger_task_id is None:
                record.ledger_task_id = ledger_id or associations.get((row.source, row.event_id))
            items.append(LogItem(event=record, accepted_at=_utc(row.accepted_at)))
        return LogPage(
            items=items,
            summary=self._summary(counts),
            next_cursor=encode_cursor(rows[limit - 1]) if len(rows) > limit else None, start=start, end=end,
            storage_bytes=None if page_only else self.repo.size())

    def cleanup(self, now=None):
        count = self.repo.expire(now or datetime.now(UTC), 500)
        self.session.commit()
        return count, self.repo.size()
