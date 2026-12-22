from datetime import date, datetime
from uuid import UUID

from sqlalchemy import JSON, BigInteger, Date, DateTime, Integer, ForeignKeyConstraint, Index, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.reporting.database import ReportingBase


class ReportingSourceToken(ReportingBase):
    __tablename__ = "reporting_source_tokens"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    token_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ReportingSourceTokenAudit(ReportingBase):
    __tablename__ = "reporting_source_token_audit"
    audit_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    source: Mapped[str] = mapped_column(String(80), nullable=False)
    token_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    __table_args__ = (Index("ix_reporting_source_token_audit_source_date", "source", "created_at"),)


class ReportingEvent(ReportingBase):
    __tablename__ = "reporting_events"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    producer_token_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    subject_type: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(200), nullable=False)
    group_id: Mapped[str | None] = mapped_column(String(200))
    group_actor_id: Mapped[str | None] = mapped_column(String(200))
    task_id: Mapped[str | None] = mapped_column(String(200))
    attempt_id: Mapped[str | None] = mapped_column(String(200))
    state_sequence: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)

    __table_args__ = (
        Index("ix_reporting_events_source_date", "source", "occurred_at", "event_id"),
        Index("ix_reporting_events_group_date", "source", "group_id", "occurred_at"),
        Index("ix_reporting_events_type_date", "event_type", "occurred_at", "source"),
        Index("ix_reporting_events_subject_date", "source", "subject_type", "subject_id", "occurred_at"),
        Index("ix_reporting_events_work", "source", "event_type", "task_id", "occurred_at"),
        Index("ix_reporting_events_token_date", "producer_token_id", "occurred_at"),
        Index("uq_reporting_work_sequence", "source", "task_id", "state_sequence", unique=True,
              postgresql_where=text("event_type = 'work.status' AND state_sequence IS NOT NULL"),
              sqlite_where=text("event_type = 'work.status' AND state_sequence IS NOT NULL")),
        Index("uq_reporting_actor_sequence", "source", "subject_id", "state_sequence", unique=True,
              postgresql_where=text("event_type = 'actor.status' AND state_sequence IS NOT NULL"),
              sqlite_where=text("event_type = 'actor.status' AND state_sequence IS NOT NULL")),
        Index("uq_reporting_group_actor_sequence", "source", "group_id", "group_actor_id", "state_sequence", unique=True,
              postgresql_where=text("event_type = 'group.status'"),
              sqlite_where=text("event_type = 'group.status'")),
    )


class ReportingWorkCurrent(ReportingBase):
    """Transactional projection of the newest event for one work task."""
    __tablename__ = "reporting_work_current"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    group_id: Mapped[str | None] = mapped_column(String(200))
    state_sequence: Mapped[int | None] = mapped_column(BigInteger)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(["source", "event_id"], ["reporting_events.source", "reporting_events.event_id"], ondelete="RESTRICT"),
        Index("ix_reporting_work_current_source_group_date", "source", "group_id", "occurred_at"),
        Index("ix_reporting_work_current_group_date", "group_id", "occurred_at"),
    )


class ReportingActorCurrent(ReportingBase):
    """Latest self-reported AI presence, independent from individual tasks."""
    __tablename__ = "reporting_actor_current"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    state_sequence: Mapped[int | None] = mapped_column(BigInteger)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(["source", "event_id"], ["reporting_events.source", "reporting_events.event_id"], ondelete="RESTRICT"),
        Index("ix_reporting_actor_current_date", "occurred_at"),
    )


class ReportingGroupActorCurrent(ReportingBase):
    """One AI's latest self-reported work state for one group."""
    __tablename__ = "reporting_group_actor_current"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    group_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    state_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(["source", "event_id"], ["reporting_events.source", "reporting_events.event_id"], ondelete="RESTRICT"),
        Index("ix_reporting_group_actor_current_date", "source", "group_id", "occurred_at"),
    )


class LedgerDaily(ReportingBase):
    """One immutable delta for a disjoint set of completed tasks, no per-item IDs."""
    __tablename__ = "reporting_ledger_daily"
    __table_args__ = (Index("ix_reporting_ledger_day", "source", "day", "kind"),)
    event_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    source: Mapped[str] = mapped_column(String(80))
    day: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(16))
    result_type: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32))
    outcome: Mapped[str] = mapped_column(String(32))
    count: Mapped[int] = mapped_column(Integer)
    digest: Mapped[str] = mapped_column(String(64))
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ReportingLog(ReportingBase):
    __tablename__ = "reporting_logs"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    level: Mapped[str] = mapped_column(String(12), nullable=False)
    ledger_task_id: Mapped[UUID | None] = mapped_column(Uuid())
    request_id: Mapped[UUID | None] = mapped_column(Uuid())
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    producer_token_id: Mapped[UUID | None] = mapped_column(Uuid())
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    __table_args__ = (
        Index("ix_log_time", "occurred_at", "source", "event_id"),
        Index("ix_log_source_time", "source", "occurred_at", "event_id"),
        Index("ix_log_expiry", "expires_at"),
        Index("ix_log_ledger", "ledger_task_id", "occurred_at"),
        Index("ix_log_request", "request_id"),
        Index("ix_log_task_time", text("(payload ->> 'taskId')"), "occurred_at"),
    )
