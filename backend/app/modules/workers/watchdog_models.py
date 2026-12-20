"""Last watchdog report for an already-authorized device."""
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class DeviceWatchdogStatus(Base):
    __tablename__ = "device_watchdog_status"
    __table_args__ = (
        CheckConstraint("jsonb_typeof(items) = 'array'", name="items_array"),
        CheckConstraint("jsonb_array_length(items) <= 100", name="items_limit"),
        CheckConstraint("jsonb_typeof(listing_windows) = 'array' AND jsonb_array_length(listing_windows) <= 1000", name="listing_windows_limit"),
        CheckConstraint("report_sequence IS NULL OR report_sequence > 0", name="report_sequence_positive"),
    )

    device_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("devices.device_id", ondelete="RESTRICT"), primary_key=True,
    )
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    listing_windows: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, server_default="[]")
    listing_windows_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    report_sequence: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DeviceWatchdogProcessDetails(Base):
    """Optional process details tied to exactly one accepted watchdog snapshot."""

    __tablename__ = "device_watchdog_process_details"
    __table_args__ = (
        CheckConstraint("jsonb_typeof(process_states) = 'object'", name="process_states_object"),
        CheckConstraint("report_sequence IS NULL OR report_sequence > 0", name="report_sequence_positive"),
    )

    device_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("device_watchdog_status.device_id", ondelete="CASCADE"),
        primary_key=True,
    )
    snapshot_received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    report_sequence: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    process_states: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False)


class DeviceSoftware(Base):
    """Per-device desired policy and last acknowledgement, separate from legacy heartbeats."""

    __tablename__ = "device_software"

    device_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("devices.device_id", ondelete="CASCADE"), primary_key=True,
    )
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    policy: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    client_policy: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    changed_by: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    report_sequence: Mapped[int | None] = mapped_column(BigInteger)
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    observed: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
