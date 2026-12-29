import re
from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import AwareDatetime, TypeAdapter
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_database_session
from app.siyu_log_agent import EXTERNAL, LOG_PATH, Category, Level, LogRecord, Source
from app.modules.reporting.log_service import LogCount, LogPage, LogService
from app.modules.reporting.exceptions import ReportingUnavailable
from app.modules.access.auth import get_human_principal
from app.modules.access.contracts import ActorContext, HumanPrincipal
from app.modules.access.dependencies import get_super_account
from app.modules.api_tokens.api import require_human_administrator
from app.modules.api_tokens.models import ApiToken
from app.modules.reporting.database import get_reporting_session
from app.modules.reporting.exceptions import ReportingCursorInvalid, ReportingForbidden, ReportingSnapshotNotFound, ReportingTokenInvalid
from app.modules.reporting.models import ReportingSourceToken, ReportingSourceTokenAudit
from app.modules.reporting.overview import (
    ListingOutcome, OverviewListingProgressRead, OverviewListingResults, OverviewRange, OverviewRead,
    FlowRead, read_flow, read_listing_progress, read_listing_results, read_overview,
)
from app.modules.reporting.system_activity import SystemActivityRead, read_system_activity
from app.modules.reporting.pagination import decode_cursor, encode_cursor
from app.modules.reporting.schemas import LedgerDayDelta, LedgerDayItem
from app.modules.reporting.schemas import (DailySummary, EventCreate, EventPage, EventRead, GroupCollectionPage,
    GroupCollectionRead, GroupSnapshotPage, GroupSnapshotRead, Receipt, ReceivedSnapshotPart, SnapshotStatus, SnapshotWatermark,
    SourceAuditRead, SourceTokenRead, SummaryItem, WorkEventRead, WorkPage)
from app.modules.reporting.service import ReportingService
from app.modules.reporting.inspection import Inspection, InspectionQuery, inspect
from app.modules.reporting.inspection_operations import OperationsInspection

router = APIRouter(prefix="/api/v1/reporting")
WRITE_PERMISSION = "POST /api/v1/reporting/events"


def get_service(session: Annotated[Session, Depends(get_reporting_session)]) -> ReportingService:
    return ReportingService(session)


def _consistent_snapshot_read(session: Session) -> None:
    # A new complete snapshot may arrive between count and page queries.
    if session.get_bind().dialect.name == "postgresql":
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})


def get_reporting_principal(
    principal: Annotated[HumanPrincipal, Depends(get_human_principal)],
    _actor: Annotated[ActorContext, Depends(get_super_account)],
) -> HumanPrincipal:
    # This first version is a global view and has no team-scoped records.
    if principal.api_token_id is not None and principal.api_team_ids is not None:
        raise ReportingForbidden()
    return principal


def get_logs(session: Annotated[Session, Depends(get_reporting_session)]) -> LogService:
    if not get_settings().reporting_logs_enabled:
        raise ReportingUnavailable()
    return LogService(session)


def get_operations_inspection() -> OperationsInspection:
    return OperationsInspection(get_settings())


@router.get("/inspection", tags=["reporting"], summary="巡检只读（全局日志、账本、计划、设备和店铺）",
            response_model=Inspection, response_model_exclude_none=True)
def read_inspection(response: Response, query: Annotated[InspectionQuery, Query()],
                    _principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                    actor: Annotated[ActorContext, Depends(get_super_account)],
                    session: Annotated[Session, Depends(get_database_session)],
                    operations: Annotated[OperationsInspection, Depends(get_operations_inspection)]) -> Inspection:
    response.headers["Cache-Control"] = "no-store"
    return inspect(query, session, actor, operations)


@router.post("/logs", tags=["reporting"], summary="上报系统日志", response_model=Receipt, status_code=201)
def record_log(data: LogRecord, response: Response,
               principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
               service: Annotated[LogService, Depends(get_logs)]) -> Receipt:
    receipt = service.submit(data, principal.api_token_id)
    response.status_code = 200 if receipt.duplicate else 201
    response.headers["Cache-Control"] = "no-store"
    return receipt


@router.get("/logs/summary", tags=["reporting"], summary="查看授权系统的异常统计", response_model=list[LogCount])
def summarize_logs(response: Response, source: Source,
                   principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                   service: Annotated[LogService, Depends(get_logs)]) -> list[LogCount]:
    response.headers["Cache-Control"] = "no-store"
    return service.exceptions(source, principal.api_token_id)


@router.get("/logs", tags=["reporting-admin"], response_model=LogPage)
def list_logs(response: Response,
              principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
              service: Annotated[LogService, Depends(get_logs)],
              source: Source | None = None, category: Category | None = None, level: Level | None = None,
              ledger_id: UUID | None = Query(None, alias="ledgerTaskId"),
              request_id: UUID | None = Query(None, alias="requestId"),
              task_id: UUID | None = Query(None, alias="taskId"),
              executors: bool = False,
              manager: bool = False,
              collector: bool = False,
              start: AwareDatetime | None = None, end: AwareDatetime | None = None,
              cursor: str | None = Query(None, max_length=2048),
              limit: int = Query(30, ge=1, le=100)) -> LogPage:
    if principal.api_token_id is not None:
        raise ReportingForbidden()
    response.headers["Cache-Control"] = "no-store"
    _consistent_snapshot_read(service.session)
    return service.read(source=source, category=category, level=level, ledger_id=ledger_id,
                        request_id=request_id, task_id=task_id, executors=executors, manager=manager, collector=collector,
                        start=start, end=end, cursor=cursor, limit=limit)


@router.post("/events", tags=["reporting"], response_model=Receipt, status_code=status.HTTP_201_CREATED)
def ingest_event(data: EventCreate, response: Response,
                 principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                 service: Annotated[ReportingService, Depends(get_service)]) -> Receipt:
    if principal.api_token_id is None:
        raise ReportingForbidden()
    row, duplicate = service.ingest(data, principal.api_token_id)
    response.status_code = status.HTTP_200_OK if duplicate else status.HTTP_201_CREATED
    response.headers["Cache-Control"] = "no-store"
    return Receipt(event_id=row.event_id, accepted_at=row.accepted_at, duplicate=duplicate)


@router.post("/ledger-days", tags=["reporting"], response_model=Receipt, status_code=201)
def record_ledger_day(data: LedgerDayDelta, response: Response,
                      principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                      service: Annotated[ReportingService, Depends(get_service)]) -> Receipt:
    receipt = service.ingest_ledger_day(data, principal.api_token_id)
    response.status_code = 200 if receipt.duplicate else 201
    response.headers["Cache-Control"] = "no-store"
    return receipt


@router.get("/ledger-days", tags=["reporting"], response_model=list[LedgerDayItem])
def get_ledger_day(response: Response, principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                   service: Annotated[ReportingService, Depends(get_service)], day: date = Query(alias="date"),
                   kind: str | None = Query(None, max_length=40)) -> list[LedgerDayItem]:
    response.headers["Cache-Control"] = "no-store"
    if principal.api_token_id is not None:
        raise ReportingForbidden()
    return service.ledger_day(day, kind)


@router.get("/events", tags=["reporting"], response_model=EventPage)
def list_events(response: Response,
                _principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                service: Annotated[ReportingService, Depends(get_service)],
                source: str | None = Query(default=None, max_length=80),
                group_id: str | None = Query(default=None, alias="groupId", max_length=200),
                event_type: str | None = Query(default=None, alias="eventType", max_length=32),
                action: str | None = Query(default=None, max_length=128),
                shop_id: str | None = Query(default=None, alias="shopId", max_length=200),
                result_status: str | None = Query(default=None, alias="status", max_length=32),
                start: AwareDatetime | None = Query(default=None),
                end: AwareDatetime | None = Query(default=None),
                page: int = Query(default=1, ge=1, le=10000),
                page_size: int = Query(default=20, alias="pageSize", ge=1, le=100),
                cursor: str | None = Query(default=None, max_length=2048)) -> EventPage:
    if cursor is not None and page != 1:
        raise ReportingCursorInvalid()
    rows, total = service.repository.events(source=source, group_id=group_id, event_type=event_type, action=action, shop_id=shop_id,
                                            start=start, end=end, page=page, page_size=page_size,
                                            cursor=decode_cursor(cursor) if cursor is not None else None,
                                            result_status=result_status)
    response.headers["Cache-Control"] = "no-store"
    return EventPage(items=[EventRead(event=EventCreate.model_validate(r.payload), accepted_at=r.accepted_at,
                                     producer_token_id=str(r.producer_token_id) if r.producer_token_id else None)
                            for r in rows], total=total, page=page, page_size=page_size,
                     next_cursor=encode_cursor(rows[-1]) if len(rows) == page_size else None)


@router.get("/work", tags=["reporting"], response_model=WorkPage)
def list_latest_work(response: Response,
                     _principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                     service: Annotated[ReportingService, Depends(get_service)],
                     source: str | None = Query(default=None, max_length=80),
                     group_id: str | None = Query(default=None, alias="groupId", max_length=200),
                     page: int = Query(default=1, ge=1, le=10000),
                     page_size: int = Query(default=20, alias="pageSize", ge=1, le=100)) -> WorkPage:
    rows, total = service.repository.latest_work(source, group_id, page, page_size)
    response.headers["Cache-Control"] = "no-store"
    items = []
    for row in rows:
        event = EventCreate.model_validate(row.payload)
        lease_state = "not_applicable"
        if event.status == "working":
            raw_lease = event.detail.get("leaseUntil")
            lease_state = "unknown" if raw_lease is None else (
                "expired" if TypeAdapter(AwareDatetime).validate_python(raw_lease) <= datetime.now(UTC) else "active"
            )
        items.append(WorkEventRead(event=event, accepted_at=row.accepted_at, lease_state=lease_state,
                                   producer_token_id=str(row.producer_token_id) if row.producer_token_id else None))
    return WorkPage(items=items, total=total, page=page, page_size=page_size)


@router.get("/actors", tags=["reporting"], response_model=WorkPage)
def list_latest_actors(response: Response,
                       _principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                       service: Annotated[ReportingService, Depends(get_service)],
                       source: str | None = Query(default=None, max_length=80),
                       page: int = Query(default=1, ge=1, le=10000),
                       page_size: int = Query(default=20, alias="pageSize", ge=1, le=100),
                       sort_by: Literal["recent", "identity"] = Query(default="recent", alias="sortBy")) -> WorkPage:
    rows, total = service.repository.latest_actors(source, page, page_size, identity_order=sort_by == "identity")
    response.headers["Cache-Control"] = "no-store"
    if sort_by == "identity":
        response.headers["X-Reporting-Sort"] = "identity"
    items = []
    for row in rows:
        event = EventCreate.model_validate(row.payload)
        raw_lease = event.detail.get("leaseUntil")
        lease_state = "unknown" if raw_lease is None else (
            "expired" if TypeAdapter(AwareDatetime).validate_python(raw_lease) <= datetime.now(UTC) else "active"
        )
        items.append(WorkEventRead(event=event, accepted_at=row.accepted_at, lease_state=lease_state,
                                   producer_token_id=str(row.producer_token_id) if row.producer_token_id else None))
    return WorkPage(items=items, total=total, page=page, page_size=page_size)


@router.get("/group-actors", tags=["reporting"], response_model=WorkPage)
def list_latest_group_actors(response: Response,
                             principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                             service: Annotated[ReportingService, Depends(get_service)],
                             source: str | None = Query(default=None, max_length=80),
                             group_id: str | None = Query(default=None, alias="groupId", max_length=200),
                             actor_id: str | None = Query(default=None, alias="actorId", max_length=200),
                             page: int = Query(default=1, ge=1, le=10000),
                             page_size: int = Query(default=20, alias="pageSize", ge=1, le=100),
                             sort_by: Literal["recent", "identity"] = Query(default="recent", alias="sortBy")) -> WorkPage:
    # A producer can reconcile its own source, but cannot read another source.
    if principal.api_token_id is not None and (
        source is None or not service.repository.authorized(source, principal.api_token_id)
    ):
        raise ReportingForbidden()
    rows, total = service.repository.latest_group_actors(source, group_id, actor_id, page, page_size,
                                                         identity_order=sort_by == "identity")
    response.headers["Cache-Control"] = "no-store"
    if sort_by == "identity":
        response.headers["X-Reporting-Sort"] = "identity"
    items = []
    for row in rows:
        event = EventCreate.model_validate(row.payload)
        lease_until = TypeAdapter(AwareDatetime).validate_python(event.detail["leaseUntil"])
        lease_state = "expired" if lease_until <= datetime.now(UTC) else "active"
        items.append(WorkEventRead(event=event, accepted_at=row.accepted_at, lease_state=lease_state,
                                   producer_token_id=str(row.producer_token_id) if row.producer_token_id else None))
    return WorkPage(items=items, total=total, page=page, page_size=page_size)


@router.get("/summary", tags=["reporting"], response_model=DailySummary)
def get_daily_summary(response: Response,
                      _principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                      service: Annotated[ReportingService, Depends(get_service)],
                      day: date = Query(alias="date"),
                      source: str | None = Query(default=None, max_length=80),
                      page: int = Query(default=1, ge=1, le=10000),
                      page_size: int = Query(default=20, alias="pageSize", ge=1, le=100)) -> DailySummary:
    rows, total = service.daily_summary(day, source, page, page_size)
    response.headers["Cache-Control"] = "no-store"
    return DailySummary(date=day.isoformat(), items=[SummaryItem(source=r[0], group_id=r[1], action=r[2], shop_id=r[3],
        subject_type=r[4], status=r[5], distinct_subjects=r[6], results=r[7]) for r in rows],
        total=total, page=page, page_size=page_size)


OverviewResponse = OverviewRead | OverviewListingProgressRead | OverviewListingResults | FlowRead | SystemActivityRead


@router.get("/overview", tags=["reporting"], response_model=OverviewResponse)
def get_overview(response: Response,
                 principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                 service: Annotated[ReportingService, Depends(get_service)],
                 period: OverviewRange = "today",
                 view: Literal["full", "listing-progress", "listing-results", "system-activity", "flow"] = "full",
                 start: AwareDatetime | None = None, end: AwareDatetime | None = None,
                 result: ListingOutcome | None = None,
                 shop_id: str | None = Query(default=None, alias="shopId", max_length=200),
                 cursor: str | None = Query(default=None, max_length=2048),
                 page_size: int = Query(default=20, alias="pageSize", ge=1, le=100)) -> OverviewResponse:
    if principal.api_token_id is not None:
        raise ReportingForbidden()
    response.headers["Cache-Control"] = "no-store"
    if view == "listing-progress":
        return read_listing_progress(service.session)
    if view == "listing-results":
        if start is None or end is None or start >= end:
            raise HTTPException(status_code=422, detail="请指定有效的上架结果时间范围")
        return read_listing_results(service.session, start, end, result=result, shop_id=shop_id,
                                    cursor=cursor, page_size=page_size)
    if view == "system-activity":
        return read_system_activity(service.session)
    _consistent_snapshot_read(service.session)
    if view == "flow":
        return read_flow(service.session)
    overview = read_overview(service.session, period)
    overview.logs_enabled = get_settings().reporting_logs_enabled
    return overview


@router.get('/overview/system-activity', tags=['reporting'], response_model=SystemActivityRead)
def get_system_activity(response: Response,
                        principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                        service: Annotated[ReportingService, Depends(get_service)]) -> SystemActivityRead:
    if principal.api_token_id is not None:
        raise ReportingForbidden()
    response.headers['Cache-Control'] = 'no-store'
    return read_system_activity(service.session)


@router.get("/group-collections/watermark", tags=["reporting"], response_model=SnapshotWatermark)
def get_group_watermark(response: Response,
                        principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                        service: Annotated[ReportingService, Depends(get_service)],
                        source: str = Query(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9._-]*$"),
                        collection: str = Query(min_length=1, max_length=200)) -> SnapshotWatermark:
    _consistent_snapshot_read(service.session)
    if principal.api_token_id is not None and not service.repository.authorized(source, principal.api_token_id):
        raise ReportingForbidden()
    maximum, current = service.repository.group_watermark(source, collection)
    response.headers["Cache-Control"] = "no-store"
    return SnapshotWatermark(source=source, collection=collection,
        max_snapshot_sequence=maximum.sequence if maximum else None, max_snapshot_id=maximum.snapshot_id if maximum else None,
        current_snapshot_sequence=current.sequence if current else None, current_snapshot_id=current.snapshot_id if current else None)


@router.get("/group-collections/snapshots/{sequence}", tags=["reporting"], response_model=SnapshotStatus)
def get_group_snapshot_status(sequence: int, response: Response,
                              principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                              service: Annotated[ReportingService, Depends(get_service)],
                              source: str = Query(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9._-]*$"),
                              collection: str = Query(min_length=1, max_length=200)) -> SnapshotStatus:
    if sequence < 1:
        raise ReportingSnapshotNotFound()
    _consistent_snapshot_read(service.session)
    if principal.api_token_id is not None and not service.repository.authorized(source, principal.api_token_id):
        raise ReportingForbidden()
    header, parts = service.repository.snapshot_status(source, collection, sequence)
    if header is None:
        raise ReportingSnapshotNotFound()
    response.headers["Cache-Control"] = "no-store"
    return SnapshotStatus(source=source, collection=collection, snapshot_id=header.snapshot_id,
        snapshot_sequence=header.sequence, occurred_at=header.occurred_at, part_count=header.part_count,
        received_parts=[ReceivedSnapshotPart(part_index=p.part_index, event_id=p.event_id) for p in parts],
        completed=header.completed_at is not None, group_count=header.entry_count)


@router.get("/group-collections", tags=["reporting"], response_model=GroupCollectionPage)
def list_group_collections(response: Response,
                           _principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                           service: Annotated[ReportingService, Depends(get_service)],
                           source: str | None = Query(default=None, max_length=80),
                           page: int = Query(default=1, ge=1, le=10000),
                           page_size: int = Query(default=20, alias="pageSize", ge=1, le=100)) -> GroupCollectionPage:
    _consistent_snapshot_read(service.session)
    rows, total = service.repository.group_collections(source, page, page_size)
    response.headers["Cache-Control"] = "no-store"
    return GroupCollectionPage(items=[GroupCollectionRead(source=c.source, collection=c.collection,
        snapshot_id=c.snapshot_id, snapshot_sequence=c.sequence, observed_at=h.occurred_at,
        completed_at=h.completed_at, group_count=h.entry_count) for c, h in rows],
        total=total, page=page, page_size=page_size)


@router.get("/groups", tags=["reporting"], response_model=GroupSnapshotPage)
def list_groups(response: Response,
                _principal: Annotated[HumanPrincipal, Depends(get_reporting_principal)],
                service: Annotated[ReportingService, Depends(get_service)],
                source: str | None = Query(default=None, max_length=80),
                collection: str | None = Query(default=None, max_length=200),
                page: int = Query(default=1, ge=1, le=10000),
                page_size: int = Query(default=20, alias="pageSize", ge=1, le=100)) -> GroupSnapshotPage:
    _consistent_snapshot_read(service.session)
    rows, total = service.repository.groups(source, collection, page, page_size)
    response.headers["Cache-Control"] = "no-store"
    return GroupSnapshotPage(items=[GroupSnapshotRead(source=e.source, collection=e.collection, id=e.group_id,
        name=e.name, product_count=e.product_count, snapshot_id=e.snapshot_id, observed_at=h.occurred_at)
        for e, h in rows], total=total, page=page, page_size=page_size)


@router.put("/sources/{source}/tokens/{token_id}", tags=["reporting-admin"], response_model=SourceTokenRead)
def authorize_source(source: str, token_id: UUID, response: Response,
                     _admin: Annotated[ActorContext, Depends(require_human_administrator)],
                     central: Annotated[Session, Depends(get_database_session)],
                     reporting: Annotated[Session, Depends(get_reporting_session)]) -> SourceTokenRead:
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", source):
        raise ReportingTokenInvalid()
    token = central.get(ApiToken, token_id)
    if (token is None or not token.enabled or token.revoked_at is not None or token.team_ids is not None
            or not isinstance(token.permissions, list) or
            (WRITE_PERMISSION not in token.permissions
             and not (source in EXTERNAL and f"POST {LOG_PATH}" in token.permissions)
             and f"GET {LOG_PATH}/summary" not in token.permissions)):
        raise ReportingTokenInvalid()
    if token.expires_at is not None:
        expires = token.expires_at if token.expires_at.tzinfo else token.expires_at.replace(tzinfo=UTC)
        if expires <= datetime.now(UTC):
            raise ReportingTokenInvalid()
    record = reporting.get(ReportingSourceToken, (source, token_id))
    if record is None:
        record = ReportingSourceToken(source=source, token_id=token_id)
        reporting.add(record)
        reporting.add(ReportingSourceTokenAudit(audit_id=uuid4(), source=source, token_id=token_id,
                                                 actor_user_id=_admin.user_id, action="bind"))
        try:
            reporting.commit()
            reporting.refresh(record)
        except IntegrityError:
            reporting.rollback()
            record = reporting.get(ReportingSourceToken, (source, token_id))
            if record is None:
                raise
    response.headers["Cache-Control"] = "no-store"
    return SourceTokenRead(source=source, token_id=str(token_id), created_at=record.created_at)


@router.get("/sources", tags=["reporting-admin"], response_model=list[SourceTokenRead])
def list_sources(response: Response,
                 _admin: Annotated[ActorContext, Depends(require_human_administrator)],
                 reporting: Annotated[Session, Depends(get_reporting_session)]) -> list[SourceTokenRead]:
    rows = reporting.scalars(select(ReportingSourceToken).order_by(ReportingSourceToken.source)).all()
    response.headers["Cache-Control"] = "no-store"
    return [SourceTokenRead(source=r.source, token_id=str(r.token_id), created_at=r.created_at) for r in rows]


@router.get("/sources/audit", tags=["reporting-admin"], response_model=list[SourceAuditRead])
def list_source_audit(response: Response,
                      _admin: Annotated[ActorContext, Depends(require_human_administrator)],
                      reporting: Annotated[Session, Depends(get_reporting_session)],
                      source: str | None = Query(default=None, max_length=80),
                      limit: int = Query(default=50, ge=1, le=100)) -> list[SourceAuditRead]:
    query = select(ReportingSourceTokenAudit)
    if source is not None:
        query = query.where(ReportingSourceTokenAudit.source == source)
    rows = reporting.scalars(query.order_by(ReportingSourceTokenAudit.created_at.desc(),
                                            ReportingSourceTokenAudit.audit_id.desc()).limit(limit)).all()
    response.headers["Cache-Control"] = "no-store"
    return [SourceAuditRead(audit_id=str(r.audit_id), source=r.source, token_id=str(r.token_id),
                            actor_user_id=str(r.actor_user_id), action=r.action, created_at=r.created_at) for r in rows]


@router.delete("/sources/{source}/tokens/{token_id}", tags=["reporting-admin"], status_code=204)
def revoke_source(source: str, token_id: UUID,
                  _admin: Annotated[ActorContext, Depends(require_human_administrator)],
                  reporting: Annotated[Session, Depends(get_reporting_session)]) -> Response:
    record = reporting.scalar(select(ReportingSourceToken).where(
        ReportingSourceToken.source == source, ReportingSourceToken.token_id == token_id,
    ).with_for_update())
    if record is not None:
        reporting.add(ReportingSourceTokenAudit(audit_id=uuid4(), source=source, token_id=token_id,
                                                 actor_user_id=_admin.user_id, action="revoke"))
        reporting.delete(record)
        reporting.commit()
    return Response(status_code=204)
