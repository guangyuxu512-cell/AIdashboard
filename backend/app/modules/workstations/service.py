"""A device-local executor reports readiness; the center does not dispatch work."""
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.modules.devices.exceptions import DeviceNotFoundError
from app.modules.workers.inventory_snapshot import merge_shop_snapshot
from app.modules.workstations.models import WorkstationReadiness
from app.modules.workstations.repository import WorkstationRepository
from app.modules.workstations.schemas import (DeviceIdentityRead, RegistrationReceipt, ReportReceipt, WorkstationIdentity,
                                                WorkstationRegistration, WorkstationReport)


HEARTBEAT_TIMEOUT_SECONDS = 90
INVENTORY_TIMEOUT_SECONDS = 300


class WorkstationInstanceActive(AppError):
    code, message, status_code = "WORKSTATION_INSTANCE_ACTIVE", "此设备已有活动的工作站实例", 409


class WorkstationStaleReport(AppError):
    code, message, status_code = "WORKSTATION_STALE_REPORT", "工作站实例或状态版本已过期", 409


class WorkstationService:
    def __init__(self, session: Session):
        self.session = session
        self.repository = WorkstationRepository(session)

    def _lock_enabled_device(self, device_id: UUID) -> None:
        device = self.repository.lock_device(device_id)
        if device is None or not device.enabled or device.deleted_at is not None:
            raise DeviceNotFoundError()

    def identity(self, device_id: UUID) -> DeviceIdentityRead:
        device = self.repository.get_device(device_id)
        if device is None or not device.enabled or device.deleted_at is not None:
            raise DeviceNotFoundError()
        return DeviceIdentityRead(device_id=device.device_id, device_enabled=True)

    def require_live_instance(self, device_id: UUID, identity: WorkstationIdentity, *,
                              now: datetime | None = None) -> None:
        """Fence a native claim to the device's currently reporting process."""
        now = now or datetime.now(UTC)
        records = self.repository.get_many([device_id])
        record = records[0] if records else None
        self._check_identity(record, identity)
        if (record is None or record.last_seen_at is None
                or not now - timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS) <= record.last_seen_at <= now):
            raise WorkstationStaleReport()

    def register(self, device_id: UUID, data: WorkstationRegistration, *, now: datetime | None = None) -> RegistrationReceipt:
        now = now or datetime.now(UTC)
        self._lock_enabled_device(device_id)
        record = self.repository.get_for_update(device_id)
        if record is None:
            record = WorkstationReadiness(device_id=device_id, instance_id=data.instance_id, generation=1,
                app_version=data.app_version, registered_at=now, last_sequence=0, capabilities=[],
                inventory_available=False, shops=[])
            self.repository.add(record)
        elif record.instance_id == data.instance_id:
            if record.released_at is not None or record.app_version != data.app_version:
                raise WorkstationStaleReport()
            # Retried registration is an acknowledgement, not a new heartbeat.
        else:
            last_contact = record.last_seen_at or record.registered_at
            if record.released_at is None and last_contact >= now - timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS):
                raise WorkstationInstanceActive()
            record.instance_id = data.instance_id
            record.generation += 1
            record.app_version = data.app_version
            record.registered_at = now
            record.last_seen_at = None
            record.released_at = None
            record.last_sequence = 0
            record.report_digest = None
            record.capabilities = []
            record.inventory_available = False
        self.session.commit()
        return RegistrationReceipt(device_id=device_id, instance_id=record.instance_id,
            generation=record.generation, heartbeat_timeout_seconds=HEARTBEAT_TIMEOUT_SECONDS)

    def report(self, device_id: UUID, data: WorkstationReport, *, now: datetime | None = None) -> ReportReceipt:
        now = now or datetime.now(UTC)
        self._lock_enabled_device(device_id)
        record = self.repository.get_for_update(device_id)
        self._check_identity(record, data)
        assert record is not None
        encoded = json.dumps(data.model_dump(mode="json", by_alias=True), sort_keys=True,
                             separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        if data.sequence <= record.last_sequence:
            if (data.sequence == record.last_sequence and record.report_digest is not None
                    and hmac.compare_digest(digest, record.report_digest) and record.last_seen_at is not None):
                return ReportReceipt(duplicate=True, last_seen_at=record.last_seen_at)
            raise WorkstationStaleReport()
        record.last_sequence = data.sequence
        record.report_digest = digest
        record.last_seen_at = now
        record.capabilities = [capability.model_dump() for capability in data.capabilities]
        if data.inventory is not None:
            record.inventory_available = data.inventory.available
            if data.inventory.available:
                record.shops = merge_shop_snapshot(data.inventory, record.installation_id, record.shops,
                                                   now=now, workstation_invalid_precedence=True)
                record.installation_id = data.inventory.installation_id
                record.last_inventory_at = now
        self.session.commit()
        return ReportReceipt(duplicate=False, last_seen_at=now)

    def release(self, device_id: UUID, data: WorkstationIdentity, *, now: datetime | None = None) -> None:
        self._lock_enabled_device(device_id)
        record = self.repository.get_for_update(device_id)
        if record is None or record.instance_id != data.instance_id or record.generation != data.generation:
            raise WorkstationStaleReport()
        if record.released_at is None:
            record.released_at = now or datetime.now(UTC)
            record.inventory_available = False
            self.session.commit()

    @staticmethod
    def _check_identity(record: WorkstationReadiness | None, data: WorkstationIdentity) -> None:
        if (record is None or record.instance_id != data.instance_id or record.generation != data.generation
                or record.released_at is not None):
            raise WorkstationStaleReport()
