"""Persist only the latest health snapshot, independent of Worker heartbeat."""
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.devices.models import Device
from app.modules.devices.exceptions import DeviceNotFoundError
from app.modules.workers.watchdog_contract import WatchdogItem, WatchdogOverview, WatchdogReport
from app.modules.workers.watchdog_models import DeviceWatchdogProcessDetails, DeviceWatchdogStatus


def save_watchdog_report(session: Session, device_id: UUID, report: WatchdogReport) -> bool:
    device = session.get(Device, device_id)
    if device is None or not device.enabled or device.deleted_at is not None:
        raise DeviceNotFoundError()
    received_at = datetime.now(UTC)
    # A broken device clock must not fence this device's future reports forever.
    if report.sequence is not None and report.sequence > int((received_at.timestamp() + 300) * 1_000_000_000):
        return False
    ordinary = [item.model_copy(update={"kind": "task_app"}) if item.kind == "listing" else item
                for item in report.items if item.kind != "listing_window"]
    windows = [item.model_dump(mode="json", exclude_none=True) for item in report.items if item.kind == "listing_window"]
    process_states = {item.id: item.process_state for item in ordinary if item.process_state is not None}
    values = {"device_id": device_id, "version": report.version, "report_sequence": report.sequence,
              "items": [item.model_dump(mode="json", exclude_none=True, exclude={"process_state"}) for item in ordinary],
              "listing_windows": windows, "listing_windows_received_at": received_at if windows else None,
              "last_seen_at": received_at}
    statement = insert(DeviceWatchdogStatus).values(**values)
    if report.sequence is None:
        # Old versions can take over after a five-minute outage, but cannot
        # overwrite a fresh sequenced snapshot during a rolling upgrade.
        allowed = or_(DeviceWatchdogStatus.report_sequence.is_(None),
                      DeviceWatchdogStatus.last_seen_at < received_at - timedelta(minutes=5))
        next_sequence = DeviceWatchdogStatus.report_sequence
    else:
        allowed = or_(DeviceWatchdogStatus.report_sequence.is_(None),
                      DeviceWatchdogStatus.report_sequence < report.sequence)
        next_sequence = report.sequence
    statement = statement.on_conflict_do_update(index_elements=[DeviceWatchdogStatus.device_id],
        set_={**{key: values[key] for key in ("version", "items", "listing_windows", "listing_windows_received_at", "last_seen_at")},
              "report_sequence": next_sequence},
        where=and_(DeviceWatchdogStatus.last_seen_at <= received_at, allowed))
    updated = session.execute(statement.returning(DeviceWatchdogStatus.device_id, DeviceWatchdogStatus.report_sequence)).one_or_none()
    if updated is not None:
        # The row lock held by the accepted upsert also serializes this sidecar.
        # A rejected or delayed report must never overwrite newer process details.
        details = insert(DeviceWatchdogProcessDetails).values(
            device_id=device_id, snapshot_received_at=received_at,
            report_sequence=updated.report_sequence, process_states=process_states,
        )
        session.execute(details.on_conflict_do_update(
            index_elements=[DeviceWatchdogProcessDetails.device_id],
            set_={"snapshot_received_at": received_at, "report_sequence": updated.report_sequence,
                  "process_states": process_states},
        ))
    session.commit()
    return updated is not None


def watchdog_overview(session: Session, devices: list[Device], *, now: datetime | None = None) -> list[WatchdogOverview]:
    if not devices:
        return []
    snapshots = {row.device_id: row for row in session.scalars(select(DeviceWatchdogStatus).where(
        DeviceWatchdogStatus.device_id.in_([device.device_id for device in devices])))}
    pending_ids = [device_id for device_id, row in snapshots.items() if any(
        value.get("kind") == "task_app" and value.get("state") == "uncertain"
        for value in row.items if isinstance(value, dict)
    )]
    details = {row.device_id: row for row in session.scalars(select(DeviceWatchdogProcessDetails).where(
        DeviceWatchdogProcessDetails.device_id.in_(pending_ids)))} if pending_ids else {}
    current = now or datetime.now(UTC)
    result = []
    for device in devices:
        row = snapshots.get(device.device_id)
        state = "not_configured" if row is None else (
            "online" if device.enabled and current - timedelta(seconds=90) <= row.last_seen_at <= current else "offline")
        items = []
        ordinary = row.items if row else []
        windows = getattr(row, "listing_windows", []) if row else []
        windows_current = bool(row and getattr(row, "listing_windows_received_at", None) == row.last_seen_at)
        detail = details.get(device.device_id)
        details_current = bool(row and detail and detail.snapshot_received_at == row.last_seen_at
                               and detail.report_sequence == row.report_sequence)
        for value in [*ordinary, *windows]:
            item = WatchdogItem.model_validate(value)
            if details_current and item.kind == "task_app" and item.state == "uncertain":
                process = detail.process_states.get(item.id)
                if process in {"running", "busy", "offline", "diagnostic", "starting", "error"}:
                    item = item.model_copy(update={"process_state": process})
            if item.kind == "listing_window" and item.state != "unknown":
                age = (current - item.observed_at).total_seconds() if item.observed_at else None
                if not windows_current or state != "online" or age is None or not -30 <= age <= 300:
                    item = item.model_copy(update={"state": "unknown"})
            items.append(item)
        result.append(WatchdogOverview(device_id=device.device_id, device_name=device.display_name,
            device_enabled=device.enabled, connection_status=state, version=row.version if row else None,
            last_seen_at=row.last_seen_at if row else None, items=items))
    return result
