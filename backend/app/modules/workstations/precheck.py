"""Authorized, versioned view for product-owned executor selection."""
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.modules.devices.models import Device
from app.modules.sessions.application_auth import ApplicationPrincipal
from app.modules.tasks.models import Task
from app.modules.workers.precheck_contract import PRECHECK_KIND, mapped_shop_id, supports_category_lookup
from app.modules.workers.precheck_service import WorkerPrecheckService
from app.modules.workers.session_health import worker_session_observation
from app.modules.workstations.repository import WorkstationRepository
from app.modules.workstations.service import HEARTBEAT_TIMEOUT_SECONDS, INVENTORY_TIMEOUT_SECONDS


class WorkstationPrecheckView:
    def __init__(self, session: Session, legacy: WorkerPrecheckService):
        self.session = session
        self.legacy = legacy
        self.repository = WorkstationRepository(session)

    def list(self, principal: ApplicationPrincipal, *, device_id: UUID | None = None,
             executor_kind: Literal["worker", "workstation"] | None = None,
             now: datetime | None = None) -> list[dict]:
        grant = self.legacy._grant(principal)
        now = now or datetime.now(UTC)
        result = []
        if executor_kind in (None, "worker"):
            for item in self.legacy.available_device_shops(principal, device_id=device_id):
                value = dict(item)
                value["executor_kind"] = "worker"
                value["executor_version"] = value.pop("worker_version")
                value["instance_id"] = None
                value["generation"] = None
                result.append(value)
        if executor_kind == "worker":
            return result
        device_scope = (Device.device_id.not_in(grant.excluded_precheck_devices)
                        if grant.all_precheck_devices else Device.device_id.in_(grant.device_ids))
        if device_id is not None:
            device_scope = and_(device_scope, Device.device_id == device_id)
        rows = self.repository.ready_for_precheck(device_scope,
            heartbeat_after=now - timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS),
            inventory_after=now - timedelta(seconds=INVENTORY_TIMEOUT_SECONDS), now=now)
        if rows:
            device_ids = [device.device_id for device, _ in rows]
            local_key = Task.input_json["local_shop_id"].astext
            platform_key = Task.input_json["platform_shop_id"].astext
            revision_key = Task.input_json["_session_revision"].astext
            failed = self.session.execute(select(Task.target_device_id, local_key, platform_key, revision_key)
                .where(Task.target_device_id.in_(device_ids), Task.skill_id == PRECHECK_KIND,
                       revision_key.is_not(None), Task.status == "failed", Task.error_code == "SHOP_SESSION_EXPIRED")
                .distinct()).all()
            invalid = {(device_id, local_id, platform_id, revision)
                       for device_id, local_id, platform_id, revision in failed}
            for device, workstation in rows:
                capability = next((c for c in workstation.capabilities
                                   if c.get("skill_id") == PRECHECK_KIND), None)
                version = capability.get("version") if capability else None
                if not isinstance(version, str) or not supports_category_lookup(version):
                    continue
                for shop in workstation.shops:
                    local_id, platform_id = shop.get("localShopId"), shop.get("platformShopId")
                    revision = shop.get("sessionRevision")
                    if (shop.get("platform") != "douyin" or shop.get("sessionStored") is not True
                            or not isinstance(local_id, str) or not local_id
                            or not isinstance(platform_id, str) or not platform_id
                            or not isinstance(revision, str) or not revision
                            or shop.get("sessionStatus") == "invalid"
                            or (device.device_id, local_id, platform_id, revision) in invalid
                            or not self.legacy._authorized_shop(grant, device.device_id, local_id, platform_id)):
                        continue
                    observation = worker_session_observation(shop, now=now)
                    result.append({"device_id": device.device_id, "local_shop_id": local_id,
                        "platform_shop_id": platform_id, "shop_id": mapped_shop_id(platform_id),
                        "display_name": str(shop.get("shopName") or "店铺")[:200], "platform": "douyin",
                        "session_status": "valid" if observation and observation[0] == "valid" else "captured",
                        "session_revision": revision, "capability_version": version,
                        "executor_kind": "workstation", "executor_version": workstation.app_version,
                        "instance_id": workstation.instance_id, "generation": workstation.generation})
        return sorted(result, key=lambda value: (str(value["device_id"]), str(value["shop_id"]),
                                                  value["local_shop_id"], value["executor_kind"]))
