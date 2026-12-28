from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.modules.access.contracts import ActorContext
from app.modules.access.exceptions import SuperAccountRequiredError
from app.modules.access.repository import TeamResourceAccessRepository
from app.modules.devices.exceptions import (
    DeviceHasActiveTasksError,
    DeviceNotFoundError,
)
from app.modules.devices.models import Device
from app.modules.devices.repository import DeviceRepository
from app.modules.devices.schemas import (
    DeviceCreate, DeviceLocalShopInventoryRead, DeviceLocalShopRead, DeviceShopOverviewRead, DeviceUpdate,
    DeviceWorkstationRuntimeRead,
)
from app.modules.tasks.repository import TaskRepository
from app.modules.workers.repository import WorkerRepository
from app.modules.workers.precheck_models import WorkerRpaShopInventory
from app.modules.workers.session_health import merge_session_observations, worker_session_observation
from app.modules.workers.service import WorkerService
from app.modules.workstations.models import WorkstationReadiness
from app.modules.workstations.repository import WorkstationRepository
from app.modules.workstations.service import HEARTBEAT_TIMEOUT_SECONDS, INVENTORY_TIMEOUT_SECONDS
from app.modules.tasks.models import Task


class DeviceService:
    def __init__(
        self,
        session: Session,
        repository: DeviceRepository | None = None,
        task_repository: TaskRepository | None = None,
        worker_repository: WorkerRepository | None = None,
        resource_access_repository: TeamResourceAccessRepository | None = None,
    ) -> None:
        self.session = session
        self.repository = repository or DeviceRepository(session)
        self.task_repository = task_repository or TaskRepository(session)
        self.worker_repository = worker_repository or WorkerRepository(session)
        self.resource_access_repository = (
            resource_access_repository or TeamResourceAccessRepository(session)
        )

    def list(
        self,
        *,
        actor: ActorContext,
        offset: int,
        limit: int,
        search: str | None = None,
    ) -> tuple[list[Device], int]:
        return (
            self.repository.list(
                actor=actor,
                offset=offset,
                limit=limit,
                search=search,
            ),
            self.repository.count(actor=actor, search=search),
        )

    def get(self, actor: ActorContext, device_id: UUID) -> Device:
        device = self.repository.get_for_actor(actor=actor, device_id=device_id)
        if device is None:
            raise DeviceNotFoundError()
        return device

    @staticmethod
    def _native_online(device: Device, record: WorkstationReadiness | None, now: datetime) -> bool:
        return bool(device.enabled and record is not None and record.released_at is None
            and record.last_seen_at is not None
            and now - timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS) <= record.last_seen_at <= now)

    def workstation_runtime_reads(self, devices: list[Device]) -> dict[UUID, DeviceWorkstationRuntimeRead]:
        """Project only devices already selected under the caller's access scope."""
        rows = {row.device_id: row for row in WorkstationRepository(self.session).get_many(
            [device.device_id for device in devices])}
        now = datetime.now(UTC)
        return {device.device_id: DeviceWorkstationRuntimeRead(
            device_id=device.device_id, app_version=record.app_version,
            connection_status="online" if self._native_online(device, record, now) else "offline",
            last_seen_at=record.last_seen_at, instance_id=record.instance_id, generation=record.generation,
        ) for device in devices if (record := rows.get(device.device_id)) is not None}

    def get_workstation_local_shops(self, actor: ActorContext, device_id: UUID) -> DeviceLocalShopInventoryRead:
        device = self.get(actor, device_id)
        record = self.session.get(WorkstationReadiness, device_id)
        if record is None or record.last_inventory_at is None:
            return DeviceLocalShopInventoryRead(device_id=device_id, available=False, last_discovered_at=None, shops=[])
        now = datetime.now(UTC)
        current = bool(self._native_online(device, record, now) and record.inventory_available
            and now - timedelta(seconds=INVENTORY_TIMEOUT_SECONDS) <= record.last_inventory_at <= now)
        snapshot = SimpleNamespace(available=current, last_discovered_at=record.last_inventory_at, shops=record.shops)
        result = self._project_local_shops(device_id, snapshot)
        if current:
            return result
        # Retain the last seen shops while ensuring an expired snapshot cannot
        # be treated as an eligible session by a caller.
        return result.model_copy(update={"available": False, "shops": [
            shop.model_copy(update={"session_status": "unknown", "compass_session_status": "unknown",
                                    "compass_session_verified": None}) for shop in result.shops]})

    def get_workstation_capabilities(self, actor: ActorContext, device_id: UUID) -> list[dict]:
        device = self.get(actor, device_id)
        record = self.session.get(WorkstationReadiness, device_id)
        if not self._native_online(device, record, datetime.now(UTC)):
            return []
        # Only capability IDs with a defined business contract are projected;
        # no capability is invented when the workstation did not report it.
        names = {"douyin.compass_selection": "罗盘选品", "douyin.merchant_products": "抖店商品管理",
                 "douyin.marketing": "抖店营销"}
        return [{"device_id": device_id, "skill_id": item["skill_id"],
                 "display_name": names[item["skill_id"]], "runtime": "rpa", "provider": None,
                 "version": item["version"], "classification": "business", "input_schema": None,
                 "updated_at": record.last_seen_at}
                for item in record.capabilities if item.get("skill_id") in names]

    def list_shop_overview(self, actor: ActorContext) -> list[DeviceShopOverviewRead]:
        return self._shop_overview(actor, self.repository.list_all_for_actor(actor=actor))

    def inspection_snapshots(self, actor: ActorContext):
        from app.modules.workers.watchdog_service import watchdog_overview
        devices = [row for row in self.repository.list_all_for_actor(actor=actor) if row.enabled]
        return (watchdog_overview(self.session, devices), self.workstation_runtime_reads(devices),
                self._shop_overview(actor, devices))

    def _shop_overview(self, actor: ActorContext, devices: list[Device]) -> list[DeviceShopOverviewRead]:
        runtimes = WorkerService(self.session, repository=self.worker_repository).get_runtime_reads(
            [device.device_id for device in devices],
        )
        workstations = {row.device_id: row for row in self.session.scalars(
            select(WorkstationReadiness).where(WorkstationReadiness.device_id.in_(
                [device.device_id for device in devices])))} if devices else {}
        now = datetime.now(UTC)
        result = []
        for device in devices:
            runtime = runtimes.get(device.device_id)
            workstation = workstations.get(device.device_id)
            legacy_current = bool(runtime and runtime.connection_status == "online"
                                  and now - timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS) <= runtime.last_seen_at <= now)
            # The overview may show the native workstation's own snapshot once
            # the old Worker is offline. The legacy per-device API remains
            # Worker-only, so existing operations callers are not re-routed.
            if not legacy_current and workstation and workstation.last_inventory_at:
                native_current = bool(device.enabled and workstation.released_at is None and workstation.last_seen_at
                    and now - timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS) <= workstation.last_seen_at <= now)
                inventory_current = bool(native_current and workstation.inventory_available
                    and now - timedelta(seconds=INVENTORY_TIMEOUT_SECONDS) <= workstation.last_inventory_at <= now)
                snapshot = SimpleNamespace(available=inventory_current,
                    last_discovered_at=workstation.last_inventory_at, shops=workstation.shops)
                inventory = self._project_local_shops(device.device_id, snapshot)
                if not inventory_current:
                    inventory = inventory.model_copy(update={"available": False, "shops": [
                        shop.model_copy(update={"session_status": "unknown", "compass_session_status": "unknown",
                                                "compass_session_verified": None})
                        for shop in inventory.shops]})
            else:
                inventory = self.get_local_shops(actor, device.device_id)
            result.append(DeviceShopOverviewRead(
                **inventory.model_dump(), device_name=device.display_name,
                device_enabled=device.enabled, worker_runtime=runtime,
            ))
        return result

    def list_sourcing_bindings(self, actor: ActorContext):
        self._require_super_account(actor)
        return self.repository.list_sourcing_bindings()

    def set_sourcing_binding(self, actor: ActorContext, installation_id: UUID, device_id: UUID, host_name: str) -> None:
        self.get_for_write(actor, device_id)
        self.repository.set_sourcing_binding(installation_id, device_id, host_name)
        self.session.commit()

    def get_for_write(self, actor: ActorContext, device_id: UUID) -> Device:
        self._require_super_account(actor)
        device = self.repository.get_for_update(device_id)
        if device is None:
            raise DeviceNotFoundError()
        return device

    def get_local_shops(
        self, actor: ActorContext, device_id: UUID,
    ) -> DeviceLocalShopInventoryRead:
        # Check the existing device/team authorization before reading inventory.
        self.get(actor, device_id)
        inventory = self.session.get(WorkerRpaShopInventory, device_id)
        return self._project_local_shops(device_id, inventory)

    def _project_local_shops(self, device_id: UUID, inventory) -> DeviceLocalShopInventoryRead:
        if inventory is None:
            return DeviceLocalShopInventoryRead(
                device_id=device_id, available=False, last_discovered_at=None, shops=[],
            )
        now = datetime.now(UTC)
        recent = self.session.execute(
            select(Task.input_json, Task.status, Task.error_code, Task.finished_at)
            .where(
                Task.target_device_id == device_id,
                Task.skill_id == "douyin.category_schema",
                or_(
                    and_(Task.status == "success", Task.finished_at >= now - timedelta(minutes=30)),
                    and_(Task.status == "failed", Task.error_code == "SHOP_SESSION_EXPIRED"),
                ),
            )
            .order_by(Task.finished_at.desc().nullslast(), Task.created_at.desc())
        ).all()
        observations = {}
        for params, state, error, finished_at in recent:
            key = (params.get("local_shop_id"), params.get("platform_shop_id"), params.get("_session_revision"))
            if not all(isinstance(value, str) and value for value in key):
                continue
            if not finished_at or finished_at.tzinfo is None:
                continue
            if state == "success":
                status = "valid" if finished_at >= now - timedelta(minutes=30) else "unknown"
                observations.setdefault(key, (status, finished_at))
            elif state == "failed" and error == "SHOP_SESSION_EXPIRED":
                # A late success from the same snapshot cannot undo a clear
                # expiry; the dispatcher also waits for a new RPA snapshot.
                previous = observations.get(key)
                if previous is None or previous[0] != "invalid":
                    observations[key] = ("invalid", finished_at)
        shops = []
        for shop in inventory.shops:
            local_id, platform_id = shop.get("localShopId"), shop.get("platformShopId")
            name, platform = shop.get("shopName"), shop.get("platform")
            if not isinstance(local_id, str) or not isinstance(name, str) or not isinstance(platform, str):
                continue
            if shop.get("sessionStored") is not True:
                state, observed_at = "reauthorization_required", inventory.last_discovered_at
                compass_state, compass_at = "reauthorization_required", None
                previous = shop.get("compassSessionVerified")
                compass_verified = previous if type(previous) is bool else None
            else:
                state, observed_at = observations.get(
                    (local_id, platform_id, shop.get("sessionRevision")), ("unknown", None),
                )
                reported = worker_session_observation(shop, now=now)
                state, observed_at = merge_session_observations(
                    (state, observed_at) if observed_at else None, reported,
                ) or ("unknown", None)
                compass_state, compass_at = worker_session_observation(shop, now=now, compass=True) or ("unknown", None)
                # An old success is not a current validation. Keep its time
                # visible so an unchecked snapshot is distinguishable from a
                # previously working one awaiting revalidation.
                if state == "unknown":
                    previous_check = worker_session_observation(shop, now=now, include_expired_valid=True)
                    if previous_check and previous_check[0] == "valid":
                        observed_at = previous_check[1]
                if compass_state == "unknown":
                    previous_check = worker_session_observation(shop, now=now, compass=True, include_expired_valid=True)
                    if previous_check and previous_check[0] == "valid":
                        compass_at = previous_check[1]
                previous = shop.get("compassSessionVerified")
                # Preserve the old snapshot flag for older Workers; a recent local
                # observation is more authoritative for downstream selection.
                compass_verified = (True if compass_state == "valid" else False if compass_state == "invalid"
                                    else previous if type(previous) is bool else None)
            shops.append(DeviceLocalShopRead(
                local_shop_id=local_id, platform_shop_id=platform_id,
                shop_name=name, platform=platform, session_status=state,
                compass_session_verified=compass_verified, status_observed_at=observed_at,
                compass_session_status=compass_state, compass_status_observed_at=compass_at,
            ))
        available = bool(
            inventory.available
            and inventory.last_discovered_at >= now - timedelta(minutes=5)
        )
        return DeviceLocalShopInventoryRead(
            device_id=device_id, available=available,
            last_discovered_at=inventory.last_discovered_at, shops=shops,
        )

    def create(self, actor: ActorContext, data: DeviceCreate) -> Device:
        self._require_super_account(actor)
        team_id = actor.require_team_id()
        device = Device(
            **data.model_dump(),
            team_id=team_id,
            created_by_user_id=actor.user_id,
        )
        self.repository.add(device)
        self.session.flush()
        self.resource_access_repository.replace_device_ids(
            team_id,
            [
                *self.resource_access_repository.list_device_ids(team_id),
                device.device_id,
            ],
        )
        self.session.commit()
        self.session.refresh(device)
        return device

    def update(
        self,
        actor: ActorContext,
        device_id: UUID,
        data: DeviceUpdate,
    ) -> Device:
        device = self.get_for_write(actor, device_id)
        for field, value in data.model_dump(exclude_unset=True).items():
            setattr(device, field, value)
        self.session.commit()
        self.session.refresh(device)
        return device

    def remove(self, actor: ActorContext, device_id: UUID) -> None:
        device = self.get_for_write(actor, device_id)
        if self.task_repository.has_active_for_device(device_id):
            self.session.rollback()
            raise DeviceHasActiveTasksError()

        device.enabled = False
        device.deleted_at = datetime.now(UTC)
        self.worker_repository.disable_credentials_by_device(device_id)
        self.session.commit()

    @staticmethod
    def _require_super_account(actor: ActorContext) -> None:
        if not actor.is_super_account:
            raise SuperAccountRequiredError()
