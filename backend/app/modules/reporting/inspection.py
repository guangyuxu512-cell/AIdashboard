"""Read existing projections. No scheduler, alert delivery, writeback or lock ownership."""
from datetime import UTC, date, datetime, time, timedelta
from math import ceil
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.modules.devices.service import DeviceService
from app.modules.workers.watchdog_contract import WatchdogItem
from app.siyu_log_agent import Source
from .database import get_reporting_factory
from .exceptions import ReportingUnavailable
from .inspection_operations import LedgerPage, OperationsInspection, OperationsRead, ReadFailure
from .log_service import LogCount, LogItem, LogService, _utc
from .pagination import decode_cursor
from .schemas import Contract, LedgerDayItem
from .service import ReportingService
from .system_activity import SystemActivityRead, read_system_activity


class InspectionQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')
    view: Literal['overview', 'logs', 'ledger'] = 'overview'
    day: date | None = None
    source: Source | None = None
    ledgerTaskId: UUID | None = None
    kind: str | None = Field(default=None, min_length=1, max_length=40)
    shopId: str | None = Field(default=None, min_length=1, max_length=40)
    objectId: str | None = Field(default=None, min_length=1, max_length=160)
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)
    limit: int = Field(default=50, ge=1, le=100)

    @model_validator(mode='after')
    def filters(self):
        if self.view != 'ledger' and any((self.kind, self.shopId, self.objectId)):
            raise ValueError('kind, shopId and objectId are ledger filters')
        if self.view == 'ledger' and self.source:
            raise ValueError('source is a log filter')
        if self.view != 'overview' and self.day:
            raise ValueError('day selects the overview business day')
        if self.view == 'overview' and (self.ledgerTaskId or self.start or self.end):
            raise ValueError('use logs or ledger for one task or a custom time range')
        if self.start and self.end and self.start >= self.end:
            raise ValueError('start must precede end')
        if self.view == 'ledger' and self.cursor:
            stamp, key = self.cursor.split('.', 1)
            if not 0 <= int(stamp) <= 2147483647 or str(UUID(key)) != key:
                raise ValueError('invalid ledger cursor')
        return self


class Shop(Contract):
    shop_id: str | None
    name: str
    session: str
    verified_at: datetime | None
    compass: str
    compass_verified_at: datetime | None


class Device(Contract):
    device_id: UUID
    name: str
    manager: str
    manager_version: str | None
    heartbeat_at: datetime | None
    workstation: str | None
    workstation_version: str | None
    workstation_heartbeat_at: datetime | None
    programs: list[WatchdogItem] | None
    inventory_available: bool
    inventory_at: datetime | None
    shops: list[Shop]


class Observation(LogItem):
    recovered_at: datetime | None
    catalog_empty: bool


class Logs(Contract):
    start: datetime
    end: datetime
    execution_ingest_enabled: bool
    signals_only: bool
    summary: list[LogCount] | None
    items: list[Observation]
    next_cursor: str | None


class Inspection(Contract):
    schema_version: Literal['1.0'] = '1.0'
    view: Literal['overview', 'logs', 'ledger']
    as_of: datetime
    day: date | None = None
    coverage: Literal['complete', 'partial'] = 'complete'
    gaps: dict[str, str] = Field(default_factory=dict)
    devices: list[Device] | None = None
    activity: SystemActivityRead | None = None
    activity_since: datetime | None = None
    settled: list[LedgerDayItem] | None = None
    operations: OperationsRead | None = None
    logs: Logs | None = None
    ledger: LedgerPage | None = None

    def missing(self, part: str, code: str):
        self.coverage = 'partial'
        self.gaps[part] = code


def _devices(session, actor):
    managers, stations, shops_by_device = DeviceService(session).inspection_snapshots(actor)
    inventories = {row.device_id: row for row in shops_by_device}
    devices = []
    for manager in managers:
        station = stations.get(manager.device_id)
        inv = inventories.get(manager.device_id)
        current = bool(inv and inv.available)
        shops = [Shop(shop_id=s.platform_shop_id, name=s.shop_name,
                      session=s.session_status if current else 'unknown', verified_at=s.status_observed_at,
                      compass=s.compass_session_status if current else 'unknown',
                      compass_verified_at=s.compass_status_observed_at) for s in (inv.shops if inv else [])]
        devices.append(Device(device_id=manager.device_id, name=manager.device_name,
            manager=manager.connection_status, manager_version=manager.version, heartbeat_at=manager.last_seen_at,
            workstation=station.connection_status if station else None,
            workstation_version=station.app_version if station else None,
            workstation_heartbeat_at=station.last_seen_at if station else None,
            programs=manager.items if manager.connection_status == 'online' else None,
            inventory_available=current, inventory_at=inv.last_discovered_at if inv else None, shops=shops))
    return devices


def _logs(session, q, start, end):
    settings = get_settings()
    if not settings.reporting_logs_enabled:
        raise ReadFailure('disabled')
    service = LogService(session)
    signals = q.view == 'overview'
    page = service.read(start=start, end=end, source=q.source, ledger_id=q.ledgerTaskId, cursor=q.cursor,
                        limit=q.limit, executors=True, manager=True, collector=True, signals_only=signals,
                        page_only=not signals or bool(q.cursor))
    attempts = {str(e.attempt_id) for item in page.items if (e := item.event).source == 'workstation'
                and e.attempt_id and e.device_id and e.shop_id and e.event_type != 'execution.ok'}
    recoveries = service.repo.workstation_recoveries(attempts, start, end) if signals and attempts else {}
    observations = []
    for item in page.items:
        e = item.event
        key = (str(e.device_id), e.shop_id, e.step, str(e.attempt_id), str(e.task_id) if e.task_id else None)
        ok = recoveries.get(key)
        recovered = _utc(ok) if ok and _utc(ok) > e.occurred_at and e.event_type in (
            'execution.failed', 'execution.expired', 'execution.pending', 'execution.retry', 'execution.verify') else None
        empty = bool(e.source == 'workstation' and e.step == 'skill' and e.event_type == 'execution.pending'
                     and e.reason == 'missing_data' and e.attempt_id and e.shop_id and not e.task_id and not e.ledger_task_id)
        observations.append(Observation(event=e, accepted_at=item.accepted_at, catalog_empty=empty, recovered_at=recovered))
    return Logs(start=start, end=end, execution_ingest_enabled=settings.reporting_execution_logs_enabled,
                signals_only=signals, summary=page.summary if signals and not q.cursor else None,
                items=observations, next_cursor=page.next_cursor)


def _reporting(read):
    with get_reporting_factory()() as session:
        if session.get_bind().dialect.name == 'postgresql':
            session.connection(execution_options={'isolation_level': 'REPEATABLE READ', 'postgresql_readonly': True})
        return read(session)


def _read(result, part, read):
    try:
        return read()
    except ReadFailure as error:
        result.missing(part, str(error))
    except (ReportingUnavailable, SQLAlchemyError):
        result.missing(part, 'unavailable')
    except ValidationError:
        result.missing(part, 'invalid_response')
    return None


def inspect(q: InspectionQuery, session, actor, operations: OperationsInspection) -> Inspection:
    now = datetime.now(UTC)
    result = Inspection(view=q.view, as_of=now)
    if q.view == 'ledger':
        result.ledger = _read(result, 'ledger', lambda: operations.ledger(
            ledgerTaskId=q.ledgerTaskId, kind=q.kind, shopId=q.shopId, objectId=q.objectId,
            start=ceil(q.start.timestamp()) if q.start else None, end=ceil(q.end.timestamp()) if q.end else None,
            cursor=q.cursor, limit=q.limit))
        return result

    if q.cursor:
        decode_cursor(q.cursor)
    zone = ZoneInfo('Asia/Shanghai')
    if q.view == 'logs':
        start = _utc(q.start) if q.start else datetime(1970, 1, 1, tzinfo=UTC)
        end = _utc(q.end or now)
    elif q.day:
        start = datetime.combine(q.day, time.min, tzinfo=zone).astimezone(UTC)
        end = start + timedelta(days=1)
    else:
        start, end = now - timedelta(hours=1), now
    if q.view == 'overview':
        result.day = q.day or now.astimezone(zone).date()
        result.devices = _read(result, 'devices', lambda: _devices(session, actor))
        result.operations = _read(result, 'operations', lambda: operations.overview(result.day))
        if result.operations and result.operations.image_search.slots is None:
            result.missing('imageSearch', result.operations.image_search.status)
        result.settled = _read(result, 'settled', lambda: _reporting(
            lambda db: ReportingService(db).ledger_day(result.day, None)))
        result.activity_since = now - timedelta(hours=1)
        result.activity = _read(result, 'activity', lambda: _reporting(
            lambda db: read_system_activity(db, now=now, since=result.activity_since)))
    result.logs = _read(result, 'logs', lambda: _reporting(lambda db: _logs(db, q, start, end)))
    if result.logs and not result.logs.execution_ingest_enabled:
        result.missing('executionIngest', 'disabled')
    return result
