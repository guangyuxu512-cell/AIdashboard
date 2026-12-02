from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKeyConstraint, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.reporting.database import ReportingBase


class GroupSnapshot(ReportingBase):
    __tablename__ = "reporting_group_snapshots"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    collection: Mapped[str] = mapped_column(String(200), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    part_count: Mapped[int] = mapped_column(Integer, nullable=False)
    received_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    entry_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("source", "collection", "sequence", name="uq_reporting_group_snapshot_sequence"),)


class GroupSnapshotPart(ReportingBase):
    __tablename__ = "reporting_group_snapshot_parts"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    collection: Mapped[str] = mapped_column(String(200), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    part_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(["source", "collection", "snapshot_id"],
                             ["reporting_group_snapshots.source", "reporting_group_snapshots.collection", "reporting_group_snapshots.snapshot_id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(["source", "event_id"], ["reporting_events.source", "reporting_events.event_id"], ondelete="RESTRICT"),
        UniqueConstraint("source", "event_id", name="uq_reporting_group_snapshot_part_event"),
    )


class GroupSnapshotEntry(ReportingBase):
    __tablename__ = "reporting_group_snapshot_entries"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    collection: Mapped[str] = mapped_column(String(200), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    group_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(200))
    product_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(["source", "collection", "snapshot_id"],
                             ["reporting_group_snapshots.source", "reporting_group_snapshots.collection", "reporting_group_snapshots.snapshot_id"], ondelete="RESTRICT"),
    )


class GroupSnapshotCurrent(ReportingBase):
    __tablename__ = "reporting_group_snapshot_current"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    collection: Mapped[str] = mapped_column(String(200), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(128), nullable=False)
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(["source", "collection", "snapshot_id"],
                             ["reporting_group_snapshots.source", "reporting_group_snapshots.collection", "reporting_group_snapshots.snapshot_id"], ondelete="RESTRICT"),
    )
