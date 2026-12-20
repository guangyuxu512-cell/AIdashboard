"""Optional, device-scoped rollout policies. The device never receives commands or paths."""
import base64
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.database import get_database_session
from app.modules.access.contracts import ActorContext
from app.modules.api_tokens.api import require_human_administrator
from app.modules.devices.service import DeviceService
from app.modules.workers.auth import get_worker_principal
from app.modules.workers.capability_package_api import _read_artifact
from app.modules.workers.service import WorkerPrincipal
from app.modules.workers.watchdog_models import DeviceSoftware, DeviceWatchdogStatus


SessionDep = Annotated[Session, Depends(get_database_session)]
Admin = Annotated[ActorContext, Depends(require_human_administrator)]
Worker = Annotated[WorkerPrincipal, Depends(get_worker_principal)]
Product = Literal["listing-tool", "siyu-watchdog"]
Version = Annotated[str, Field(pattern=r"^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$")]
State = Literal["local", "off", "missing", "ready", "current", "waiting", "busy", "review",
                "pending_exit", "updating", "rolled_back", "failed", "not_running", "unverified"]
_PRODUCTS = ("listing-tool", "siyu-watchdog")
_NO_CACHE = {"Cache-Control": "no-store"}


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(default=0, ge=0, le=2**53-1)
    listing: Literal["local", "managed", "off"] = "local"
    auto_update: bool = False
    restart: bool = False
    guard_update: bool = False

    @model_validator(mode="after")
    def respect_selection(self):
        if self.listing != "managed" and (self.auto_update or self.restart):
            raise ValueError("Select listing management first")
        return self


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    sequence: int = Field(gt=0, le=2**63-1)
    guard: Version
    guard_state: State
    listing: Version | None
    listing_state: State
    listing_running: bool | None


def _policy(row: DeviceSoftware | None) -> Policy:
    return Policy(revision=row.revision, **row.policy) if row else Policy()


def _offer(root: Path | None, product: str) -> dict | None:
    if root is None:
        return None
    directory = root / product
    if root.is_symlink() or directory.is_symlink():
        return None
    try:
        raw = _read_artifact(directory, "release.json", 16384)
    except HTTPException as error:
        if error.status_code == 404:
            return None
        raise
    meta = json.loads(raw)
    if (meta["product"] != product or not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", meta["version"])
            or not re.fullmatch("[0-9a-f]{64}", meta["sha256"])):
        raise ValueError("Invalid software release")
    return meta


def _released(root: Path, device: UUID, policy: Policy, product: str, meta: dict) -> bool:
    # Release-gate run publishes one short-lived grant per device and exact signed archive.
    try:
        grant = json.loads(_read_artifact(root / product, f"targets/{device}.json", 2048))
        return (grant["device"] == str(device) and grant["revision"] == policy.revision
                and grant["sha256"] == meta["sha256"] and 0 < grant["until"] - time.time() <= 900)
    except (HTTPException, TypeError, KeyError, ValueError):
        return False


def _plan(root: Path | None, device: UUID, policy: Policy) -> dict:
    releases = {}
    for product, enabled in zip(_PRODUCTS, (policy.listing == "managed", policy.guard_update)):
        if not enabled or root is None:
            continue
        try:
            meta = _offer(root, product)
            if not meta:
                continue
            entry = {"version": meta["version"], "approved": False}
            if _released(root, device, policy, product, meta):
                for name in ("release.json", "release.sig", "publisher.pub.xml"):
                    entry[name] = base64.b64encode(_read_artifact(root / product, name, 16384)).decode("ascii")
                entry["approved"] = True
            releases[product] = entry
        except (HTTPException, ValueError, TypeError, KeyError):
            releases[product] = {"approved": False, "invalid": True}
    return {"device": str(device), "policy": policy.model_dump(), "releases": releases}


def build_software_router(package_directory: Path | None) -> APIRouter:
    router = APIRouter(tags=["device software"])
    root = package_directory / "managed" if package_directory else None
    admin = "/api/v1/devices/{device_id}/software"
    worker = "/api/v1/worker/software"

    @router.get(admin)
    def read(device_id: UUID, actor: Admin, session: SessionDep, response: Response):
        DeviceService(session).get(actor, device_id)
        row = session.get(DeviceSoftware, device_id)
        versions = {}
        for product in _PRODUCTS:
            try:
                versions[product] = (_offer(root, product) or {}).get("version")
            except (ValueError, KeyError, TypeError, HTTPException):
                versions[product] = None
        response.headers.update(_NO_CACHE)
        return {"policy": _policy(row), "latest": versions, "observed": row.observed if row else None,
                "observed_at": row.observed_at if row else None}

    @router.put(admin)
    def save(device_id: UUID, data: Policy, actor: Admin, session: SessionDep):
        device = DeviceService(session).get(actor, device_id)
        if not device.enabled:
            raise HTTPException(409, "Device disabled")
        values = dict(revision=data.revision + 1, policy=data.model_dump(exclude={"revision"}),
                      changed_by=actor.user_id, changed_at=datetime.now(UTC))
        statement = insert(DeviceSoftware).values(device_id=device_id, **values)
        if data.revision and session.get(DeviceSoftware, device_id) is None:
            raise HTTPException(409, "Software policy changed")
        saved = session.scalar(statement.on_conflict_do_update(
            index_elements=[DeviceSoftware.device_id], set_=values,
            where=DeviceSoftware.revision == data.revision).returning(DeviceSoftware.revision))
        if saved is None:
            raise HTTPException(409, "Software policy changed")
        session.commit()
        session.expire_all()
        return _policy(session.get(DeviceSoftware, device_id))

    @router.get(worker)
    def plan(principal: Worker, session: SessionDep, response: Response):
        response.headers.update(_NO_CACHE)
        return _plan(root, principal.device_id, _policy(session.get(DeviceSoftware, principal.device_id)))

    @router.get(worker + "/{product}/{digest}")
    def package(product: Product, digest: str, principal: Worker, session: SessionDep):
        policy = _policy(session.get(DeviceSoftware, principal.device_id))
        entry = _plan(root, principal.device_id, policy)["releases"].get(product, {})
        if (not entry.get("approved") or not re.fullmatch("[a-f0-9]{64}", digest)
                or json.loads(base64.b64decode(entry["release.json"]))["sha256"] != digest):
            raise HTTPException(404, "Release unavailable")
        folder = root / product / "packages"
        path = folder / (digest + ".zip")
        if (any(p.is_symlink() for p in (root, folder.parent, folder, path)) or not path.is_file()
                or not 0 < path.stat().st_size <= 512 * 1024 * 1024):
            raise HTTPException(404, "Release unavailable")
        return FileResponse(path, media_type="application/zip", headers=_NO_CACHE)

    @router.put(worker)
    def acknowledge(data: Observation, principal: Worker, session: SessionDep):
        device_id = principal.device_id
        heartbeat = session.get(DeviceWatchdogStatus, device_id)
        if (not heartbeat or data.guard != heartbeat.version or heartbeat.report_sequence is None
                or data.sequence != heartbeat.report_sequence):
            raise HTTPException(409, "Heartbeat required")
        values = dict(observed=data.model_dump(), observed_at=datetime.now(UTC), report_sequence=data.sequence)
        statement = insert(DeviceSoftware).values(device_id=device_id, policy=_policy(None).model_dump(exclude={"revision"}),
                                                  revision=0, **values)
        if data.revision and not session.get(DeviceSoftware, device_id):
            raise HTTPException(409, "Unknown policy")
        saved = session.scalar(statement.on_conflict_do_update(
            index_elements=[DeviceSoftware.device_id], set_=values,
            where=(DeviceSoftware.revision == data.revision) & (DeviceSoftware.report_sequence.is_(None)
                  | (DeviceSoftware.report_sequence < data.sequence))).returning(DeviceSoftware.device_id))
        if not saved:
            raise HTTPException(409, "Stale software status")
        session.commit()
        return Response(status_code=204, headers=_NO_CACHE)

    return router
