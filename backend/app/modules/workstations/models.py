"""Per-device native workstation state; never stores a browser Session."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, String, Uuid, false
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class WorkstationReadiness(Base):
    __tablename__ = "workstation_readiness"
    __table_args__ = (
        CheckConstraint("generation > 0", name="workstation_generation_positive"),
        CheckConstraint("last_sequence >= 0", name="workstation_sequence_nonnegative"),
        CheckConstraint("report_digest IS NULL OR report_digest ~ '^[0-9a-f]{64}$'", name="workstation_digest_format"),
        CheckConstraint("jsonb_typeof(capabilities) = 'array' AND jsonb_array_length(capabilities) <= 32", name="workstation_capabilities_array"),
        CheckConstraint("jsonb_typeof(shops) = 'array' AND jsonb_array_length(shops) <= 500", name="workstation_shops_array"),
        CheckConstraint("NOT inventory_available OR (installation_id IS NOT NULL AND last_inventory_at IS NOT NULL)", name="workstation_inventory_identity"),
    )

    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("devices.device_id", ondelete="RESTRICT"), primary_key=True)
    instance_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    app_version: Mapped[str] = mapped_column(String(64), nullable=False)
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    report_digest: Mapped[str | None] = mapped_column(String(64))
    capabilities: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    inventory_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    installation_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    shops: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    last_inventory_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
