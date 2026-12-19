import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.reporting.exceptions import ReportingConflict, ReportingForbidden
from app.modules.reporting.models import LedgerDaily, ReportingEvent
from app.modules.reporting.repository import ReportingRepository
from app.modules.reporting.schemas import EventCreate, LedgerDayDelta, LedgerDayItem, Receipt
from app.modules.reporting.snapshots import accept_snapshot_part


class ReportingService:
    def __init__(self, session: Session):
        self.session = session
        self.repository = ReportingRepository(session)

    def ingest(self, data: EventCreate, token_id: UUID) -> tuple[ReportingEvent, bool]:
        if not self.repository.authorized(data.source, token_id):
            raise ReportingForbidden()
        # Do not add future optional defaults to the fingerprint: a retry of an
        # old producer payload must remain identical after a server upgrade.
        payload = data.model_dump(mode="json", by_alias=True, exclude_unset=True)
        content = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        previous = self.repository.get_event(data.source, data.event_id)
        if previous is not None:
            if previous.digest != digest:
                raise ReportingConflict()
            return previous, True
        row = ReportingEvent(
            source=data.source, event_id=data.event_id, producer_token_id=token_id, event_type=data.event_type,
            occurred_at=data.occurred_at.astimezone(UTC), subject_type=data.subject.type, subject_id=data.subject.id,
            group_id=data.group.id if data.group else None,
            group_actor_id=data.actor.id if data.event_type == "group.status" else None, task_id=data.task_id,
            attempt_id=data.attempt_id, state_sequence=data.detail.get("stateSequence"),
            status=data.status, digest=digest, payload=payload,
        )
        self.session.add(row)
        try:
            self.session.flush()
            self.repository.update_current_work(row)
            self.repository.update_current_actor(row)
            self.repository.update_current_group_actor(row)
            accept_snapshot_part(self.session, data)
            if (data.source == 'operations-center' and data.event_type == 'work.status'
                    and data.action == 'system.activity' and data.subject.type == 'system-activity'
                    and data.task_id == 'operations-activity:' + data.subject.id
                    and data.subject.id == ((data.group.id if data.group else None) or 'unassigned')):
                # These observations are a transient view, not business results.
                from app.modules.reporting.system_activity import prune_old_snapshots
                prune_old_snapshots(self.session, data.task_id, datetime.now(UTC))
            self.session.commit()
            # PostgreSQL/SQLite upserts bypass ORM identity synchronization.
            self.session.expire_all()
            self.session.refresh(row)
            return row, False
        except ReportingConflict:
            self.session.rollback()
            raise
        except IntegrityError:
            self.session.rollback()
            previous = self.repository.get_event(data.source, data.event_id)
            if previous is None:
                raise ReportingConflict() from None
            if previous.digest != digest:
                raise ReportingConflict() from None
            return previous, True

    def ingest_ledger_day(self, data: LedgerDayDelta, token_id: UUID | None) -> Receipt:
        if token_id is None or not self.repository.authorized(data.source, token_id):
            raise ReportingForbidden()
        raw = json.dumps(data.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(raw.encode()).hexdigest()
        duplicate = self.repository.ledger_delta(data.event_id) is not None
        if not duplicate:
            try:
                self.repository.save_ledger_delta(LedgerDaily(
                    **data.model_dump(exclude={"schema_version", "action"}),
                    digest=digest, accepted_at=datetime.now(UTC)))
                self.session.commit()
            except IntegrityError:
                self.session.rollback()
                duplicate = True
        row = self.repository.ledger_delta(data.event_id)
        if row is None or row.digest != digest:
            raise ReportingConflict()
        return Receipt(event_id=str(row.event_id), duplicate=duplicate,
                       accepted_at=row.accepted_at.replace(tzinfo=UTC) if not row.accepted_at.tzinfo else row.accepted_at)

    def ledger_day(self, day: date, kind: str | None) -> list[LedgerDayItem]:
        return [LedgerDayItem(kind=k, state=s, result_type=r, reason=e, outcome=o, count=n)
                for k, s, r, e, o, n in self.repository.ledger_day(day, kind)]

    def daily_summary(self, day: date, source: str | None, page: int = 1, page_size: int = 100):
        zone = ZoneInfo("Asia/Shanghai")
        start = datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)
        end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
        return self.repository.summary(start, end, source, page, page_size)
