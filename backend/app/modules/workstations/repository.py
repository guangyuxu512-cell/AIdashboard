"""Persistence and locking for native workstation reports."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.devices.models import Device
from app.modules.workstations.models import WorkstationReadiness


class WorkstationRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_device(self, device_id: UUID) -> Device | None:
        return self.session.scalar(select(Device).where(Device.device_id == device_id))

    def lock_device(self, device_id: UUID) -> Device | None:
        return self.session.scalar(select(Device).where(Device.device_id == device_id).with_for_update())

    def get_for_update(self, device_id: UUID) -> WorkstationReadiness | None:
        return self.session.scalar(select(WorkstationReadiness).where(
            WorkstationReadiness.device_id == device_id).with_for_update())

    def get_many(self, device_ids: list[UUID]) -> list[WorkstationReadiness]:
        if not device_ids:
            return []
        return list(self.session.scalars(select(WorkstationReadiness).where(
            WorkstationReadiness.device_id.in_(device_ids))))

    def add(self, record: WorkstationReadiness) -> None:
        self.session.add(record)

    def ready_for_precheck(self, device_scope, *, heartbeat_after: datetime, inventory_after: datetime,
                           now: datetime):
        return self.session.execute(
            select(Device, WorkstationReadiness)
            .join(WorkstationReadiness, WorkstationReadiness.device_id == Device.device_id)
            .where(device_scope, Device.enabled.is_(True), Device.deleted_at.is_(None),
                   WorkstationReadiness.released_at.is_(None),
                   WorkstationReadiness.last_seen_at >= heartbeat_after,
                   WorkstationReadiness.last_seen_at <= now,
                   WorkstationReadiness.inventory_available.is_(True),
                   WorkstationReadiness.last_inventory_at >= inventory_after,
                   WorkstationReadiness.last_inventory_at <= now)
        ).all()
