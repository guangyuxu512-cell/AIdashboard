"""Persist only the latest health snapshot, independent of Worker heartbeat."""
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.devices.models import Device
from app.modules.devices.exceptions import DeviceNotFoundError
from app.modules.workers.watchdog_contract import WatchdogItem, WatchdogOverview, WatchdogReport
from app.modules.workers.watchdog_models import DeviceWatchdogStatus


def save_watchdog_report(session: Session, device_id: UUID, report: WatchdogReport) -> None:
    device = session.get(Device, device_id)
    if device is None or not device.enabled or device.deleted_at is not None:
        raise DeviceNotFoundError()
    values = {"device_id": device_id, "version": report.version,
              "items": [item.model_dump(mode="json", exclude_none=True) for item in report.items], "last_seen_at": datetime.now(UTC)}
    statement = insert(DeviceWatchdogStatus).values(**values)
    session.execute(statement.on_conflict_do_update(index_elements=[DeviceWatchdogStatus.device_id],
        set_={key: values[key] for key in ("version", "items", "last_seen_at")}))
    session.commit()


def watchdog_overview(session: Session, devices: list[Device], *, now: datetime | None = None) -> list[WatchdogOverview]:
    if not devices:
        return []
    snapshots = {row.device_id: row for row in session.scalars(select(DeviceWatchdogStatus).where(
        DeviceWatchdogStatus.device_id.in_([device.device_id for device in devices])))}
    current = now or datetime.now(UTC)
    result = []
    for device in devices:
        row = snapshots.get(device.device_id)
        state = "not_configured" if row is None else (
            "online" if device.enabled and current - timedelta(seconds=90) <= row.last_seen_at <= current else "offline")
        items = []
        for value in row.items if row else []:
            item = WatchdogItem.model_validate(value)
            if item.kind == "listing_window" and item.state != "unknown":
                age = (current - item.observed_at).total_seconds() if item.observed_at else None
                if state != "online" or age is None or not -30 <= age <= 300:
                    item = item.model_copy(update={"state": "unknown"})
            items.append(item)
        result.append(WatchdogOverview(device_id=device.device_id, device_name=device.display_name,
            device_enabled=device.enabled, connection_status=state, version=row.version if row else None,
            last_seen_at=row.last_seen_at if row else None, items=items))
    return result
