"""Read current system activity without treating an old task as live."""
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, Field, TypeAdapter, ValidationError
from sqlalchemy import and_, delete, exists, or_, select
from sqlalchemy.orm import Session

from app.modules.reporting.models import ReportingEvent, ReportingWorkCurrent
from app.modules.reporting.schemas import Contract

_DATETIME_ADAPTER = TypeAdapter(AwareDatetime)


class ActivityCount(Contract):
    working: int = Field(strict=True, ge=0, le=2147483647)
    waiting: int = Field(strict=True, ge=0, le=2147483647)
    unknown: int = Field(strict=True, ge=0, le=2147483647)
    paused: int = Field(default=0, strict=True, ge=0, le=2147483647)


class OperationsActivityDetail(Contract):
    state_sequence: int = Field(strict=True, ge=1)
    aggregate_idle: bool = Field(strict=True)
    counts: dict[Literal['selection', 'writeback', 'collection', 'attributes', 'sourcing'], ActivityCount]
    lease_until: AwareDatetime | None = None


class SystemActivityItem(Contract):
    source: Literal['operations-center', 'product-library']
    group_id: str | None
    counts: dict[str, ActivityCount]
    observed_at: datetime
    idle: bool = False
    working_until: datetime | None = None
    waiting_until: datetime | None = None


class SystemActivityRead(Contract):
    generated_at: datetime
    items: list[SystemActivityItem]


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _expired(count: ActivityCount) -> ActivityCount:
    return ActivityCount(working=0, waiting=0, unknown=count.working + count.waiting + count.unknown,
                         paused=count.paused)


def prune_old_snapshots(session: Session, task_id: str, now: datetime) -> None:
    """Bound only derived system snapshots; keep the live projection and 24h of receipts."""
    event, current = ReportingEvent, ReportingWorkCurrent
    is_current = exists(select(1).where(current.source == event.source, current.event_id == event.event_id))
    session.execute(delete(event).where(
        event.source == 'operations-center', event.event_type == 'work.status',
        event.subject_type == 'system-activity', event.task_id == task_id,
        event.payload['action'].as_string() == 'system.activity',
        event.accepted_at < now - timedelta(hours=24), ~is_current,
    ).execution_options(synchronize_session=False))


def read_system_activity(session: Session, *, now: datetime | None = None,
                         since: datetime | None = None) -> SystemActivityRead:
    now = now or datetime.now(UTC)
    event, current = ReportingEvent, ReportingWorkCurrent
    action = event.payload['action'].as_string()
    query = select(event.payload, event.status, current.occurred_at, current.accepted_at,
                                  current.source, current.group_id, current.task_id).select_from(current).join(
        event, and_(current.source == event.source, current.event_id == event.event_id,
                    current.task_id == event.task_id)).where(or_(
            and_(current.source == 'operations-center', event.subject_type == 'system-activity',
                 action == 'system.activity', current.task_id.startswith('operations-activity:')),
            and_(current.source == 'product-library', event.subject_type == 'product',
                 current.group_id.is_not(None), event.status.in_(('working', 'waiting', 'paused'))),
        ))
    if since is not None:
        # Patrol reads recent activity via the event type/time index. The ledger
        # independently reports every unresolved task, regardless of age.
        query = query.where(event.event_type == 'work.status', event.occurred_at >= since)
    rows = session.execute(query.execution_options(yield_per=500))
    items: list[SystemActivityItem] = []
    library: dict[str, SystemActivityItem] = {}
    for payload, status, occurred, accepted, source, group_id, task_id in rows:
        occurred, accepted = _utc(occurred), _utc(accepted)
        observed = min(occurred, accepted)
        if source == 'operations-center':
            key = group_id or 'unassigned'
            subject = payload.get('subject') if isinstance(payload, dict) else None
            if not isinstance(subject, dict) or subject.get('id') != key or task_id != 'operations-activity:' + key:
                continue
            try:
                detail = OperationsActivityDetail.model_validate(payload.get('detail'))
            except (ValidationError, TypeError):
                continue
            if set(detail.counts) != {'selection', 'writeback', 'collection', 'attributes', 'sourcing'}:
                continue
            if any(value.paused or value.working + value.waiting + value.unknown > 2147483647
                   for value in detail.counts.values()):
                continue
            sums = {key: sum(getattr(value, key) for value in detail.counts.values())
                    for key in ('working', 'waiting', 'unknown')}
            if detail.aggregate_idle:
                # A retired aggregate says only that there is no current work;
                # it is not an individual business success.
                if (status == 'completed' and not sum(sums.values()) and occurred <= now + timedelta(seconds=30)
                        and observed + timedelta(seconds=180) > now):
                    items.append(SystemActivityItem(source=source, group_id=group_id, counts=detail.counts,
                        observed_at=observed, idle=True, waiting_until=observed + timedelta(seconds=180)))
                continue
            if not sum(sums.values()) or status not in ('working', 'waiting'):
                continue
            if (status == 'working') != bool(sums['working']) or detail.lease_until is None:
                continue
            deadline = _utc(detail.lease_until)
            fresh = (occurred <= now + timedelta(seconds=30) and deadline > now
                     and 0 < (deadline - occurred).total_seconds() <= 120)
            counts = detail.counts if fresh else {name: _expired(value) for name, value in detail.counts.items()}
            items.append(SystemActivityItem(source=source, group_id=group_id, counts=counts, observed_at=observed,
                working_until=deadline if fresh and sums['working'] else None,
                waiting_until=deadline if fresh and sums['waiting'] else None))
            continue

        # Product workflow task records have per-attempt leases, but no AI
        # identity. Aggregate them on the group, without fabricating an actor.
        item = library.setdefault(group_id, SystemActivityItem(source=source, group_id=group_id,
            counts={'product': ActivityCount(working=0, waiting=0, unknown=0)}, observed_at=observed))
        item.observed_at = max(item.observed_at, observed)
        detail = payload.get('detail', {}) if isinstance(payload, dict) else {}
        try:
            lease = _DATETIME_ADAPTER.validate_python(detail.get('leaseUntil')) if status == 'working' else None
        except (ValidationError, TypeError, AttributeError):
            lease = None
        fresh = occurred <= now + timedelta(seconds=30)
        if status == 'working':
            deadline = min(_utc(lease), observed + timedelta(seconds=180)) if lease else None
            current_state = 'working' if fresh and deadline and deadline > now else 'unknown'
            if current_state == 'working':
                item.working_until = max(item.working_until or deadline, deadline)
        elif status == 'waiting':
            deadline = observed + timedelta(seconds=120)
            current_state = 'waiting' if fresh and deadline > now else 'unknown'
            if current_state == 'waiting':
                item.waiting_until = max(item.waiting_until or deadline, deadline)
        else:
            current_state = 'paused'
        count = item.counts['product']
        setattr(count, current_state, getattr(count, current_state) + 1)
    items.extend(library.values())
    return SystemActivityRead(generated_at=now, items=items)
