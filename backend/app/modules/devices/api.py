from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_database_session
from app.core.exceptions import COMMON_ERROR_RESPONSES, ErrorResponse
from app.modules.access.contracts import ActorContext
from app.modules.access.dependencies import require_module_access
from app.modules.access.module_access import ModuleCode
from app.modules.devices.schemas import (
    DeviceCreate, DeviceLocalShopInventoryRead, DeviceRead, DeviceShopOverviewRead, DeviceUpdate,
    SourcingInstallationBinding, SourcingInstallationBindingUpdate,
)
from app.modules.devices.service import DeviceService
from app.modules.devices.models import Device
from app.modules.api_tokens.api import require_human_administrator
from app.modules.token_management.api import get_token_management_service
from app.modules.token_management.service import TokenManagementService
from app.modules.workers.schemas import (
    BusinessSkillCatalogItemRead,
    DeviceRuntimeRead,
    DeviceSkillCapabilityRead,
    WorkerCredentialRead,
    WorkerTokenIssuedRead,
)
from app.modules.workers.service import WorkerService
from app.modules.workers.watchdog_contract import WatchdogOverview
from app.modules.workers.watchdog_service import watchdog_overview
from app.shared.pagination import Page, PaginationParams


router = APIRouter(
    prefix="/api/v1/devices",
    tags=["devices"],
    responses={
        **COMMON_ERROR_RESPONSES,
        404: {"model": ErrorResponse, "description": "设备不存在"},
    },
)


get_device_authorized_actor = require_module_access(ModuleCode.DEVICE)


def get_device_service(
    session: Annotated[Session, Depends(get_database_session)],
) -> DeviceService:
    return DeviceService(session)


def get_worker_service(
    session: Annotated[Session, Depends(get_database_session)],
) -> WorkerService:
    return WorkerService(session)


def to_device_read(
    device: Device,
    runtime: DeviceRuntimeRead | None,
    workstation_runtime=None,
) -> DeviceRead:
    return DeviceRead.model_validate(device).model_copy(
        update={"worker_runtime": runtime, "workstation_runtime": workstation_runtime},
    )


@router.get("", response_model=Page[DeviceRead])
def list_devices(
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    pagination: Annotated[PaginationParams, Depends()],
    service: Annotated[DeviceService, Depends(get_device_service)],
    worker_service: Annotated[WorkerService, Depends(get_worker_service)],
    response: Response,
    q: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    include_workstation: bool = False,
) -> Page[DeviceRead]:
    devices, total = service.list(
        actor=actor,
        offset=pagination.offset,
        limit=pagination.page_size,
        search=q.strip() if q is not None else None,
    )
    runtimes = worker_service.get_runtime_reads(
        [device.device_id for device in devices],
    )
    workstations = service.workstation_runtime_reads(devices) if include_workstation else {}
    if include_workstation:
        response.headers['Cache-Control'] = 'no-store'
    return Page[DeviceRead](
        items=[
            to_device_read(device, runtimes.get(device.device_id), workstations.get(device.device_id))
            for device in devices
        ],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get("/local-shop-overview", response_model=list[DeviceShopOverviewRead])
def list_local_shop_overview(
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    service: Annotated[DeviceService, Depends(get_device_service)],
) -> list[DeviceShopOverviewRead]:
    return service.list_shop_overview(actor)


@router.get('/sourcing-account-overview')
async def sourcing_account_overview(
    _actor: Annotated[ActorContext, Depends(require_human_administrator)],
    bridge: Annotated[TokenManagementService, Depends(get_token_management_service)],
) -> Response:
    # These installations have no central Team binding, so only an administrator may view all.
    return await bridge.forward('operations', 'GET', 'api/v1/sourcing/worker/overview', b'')


@router.get("/watchdog-overview", response_model=list[WatchdogOverview])
def list_watchdog_overview(
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    service: Annotated[DeviceService, Depends(get_device_service)],
    session: Annotated[Session, Depends(get_database_session)],
) -> list[WatchdogOverview]:
    return watchdog_overview(session, service.repository.list_all_for_actor(actor=actor))


@router.get("/sourcing-bindings", response_model=list[SourcingInstallationBinding])
def list_sourcing_bindings(
    actor: Annotated[ActorContext, Depends(require_human_administrator)],
    service: Annotated[DeviceService, Depends(get_device_service)],
) -> list[SourcingInstallationBinding]:
    return [SourcingInstallationBinding(installation_id=row.installation_id, device_id=row.device_id, host_name=row.host_name)
            for row in service.list_sourcing_bindings(actor)]


@router.put("/sourcing-bindings/{installation_id}", status_code=status.HTTP_204_NO_CONTENT)
def set_sourcing_binding(
    installation_id: UUID,
    data: SourcingInstallationBindingUpdate,
    actor: Annotated[ActorContext, Depends(require_human_administrator)],
    service: Annotated[DeviceService, Depends(get_device_service)],
) -> None:
    service.set_sourcing_binding(actor, installation_id, data.device_id, data.host_name)


@router.get("/{device_id}", response_model=DeviceRead)
def get_device(
    device_id: UUID,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    service: Annotated[DeviceService, Depends(get_device_service)],
    worker_service: Annotated[WorkerService, Depends(get_worker_service)],
) -> DeviceRead:
    device = service.get(actor, device_id)
    runtime = worker_service.get_runtime_reads([device_id]).get(device_id)
    return to_device_read(device, runtime)


@router.get("/{device_id}/local-shops", response_model=DeviceLocalShopInventoryRead)
def get_device_local_shops(
    device_id: UUID,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    service: Annotated[DeviceService, Depends(get_device_service)],
    response: Response,
    executor_kind: Literal["worker", "workstation"] = "worker",
) -> DeviceLocalShopInventoryRead:
    if executor_kind == "workstation":
        response.headers['Cache-Control'] = 'no-store'
        return service.get_workstation_local_shops(actor, device_id)
    return service.get_local_shops(actor, device_id)


@router.get(
    "/{device_id}/skill-capabilities",
    response_model=list[DeviceSkillCapabilityRead],
)
def get_device_skill_capabilities(
    device_id: UUID,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    service: Annotated[DeviceService, Depends(get_device_service)],
    worker_service: Annotated[WorkerService, Depends(get_worker_service)],
    response: Response,
    executor_kind: Literal["worker", "workstation"] = "worker",
) -> list[DeviceSkillCapabilityRead]:
    if executor_kind == "workstation":
        response.headers['Cache-Control'] = 'no-store'
        return service.get_workstation_capabilities(actor, device_id)
    service.get(actor, device_id)
    return worker_service.get_skill_capability_reads(device_id)


@router.get(
    "/{device_id}/business-skills",
    response_model=list[BusinessSkillCatalogItemRead],
)
def get_device_business_skills(
    device_id: UUID,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    service: Annotated[DeviceService, Depends(get_device_service)],
    worker_service: Annotated[WorkerService, Depends(get_worker_service)],
) -> list[BusinessSkillCatalogItemRead]:
    service.get(actor, device_id)
    return worker_service.get_business_skill_catalog(device_id)


@router.get(
    "/{device_id}/worker-credential",
    response_model=WorkerCredentialRead,
)
def get_worker_credential(
    device_id: UUID,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    device_service: Annotated[DeviceService, Depends(get_device_service)],
    service: Annotated[WorkerService, Depends(get_worker_service)],
) -> WorkerCredentialRead:
    device_service.get(actor, device_id)
    return service.get_credential(device_id)


@router.post(
    "/{device_id}/worker-credential/issue",
    response_model=WorkerTokenIssuedRead,
)
def issue_worker_credential(
    device_id: UUID,
    response: Response,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    device_service: Annotated[DeviceService, Depends(get_device_service)],
    service: Annotated[WorkerService, Depends(get_worker_service)],
) -> WorkerTokenIssuedRead:
    device_service.get_for_write(actor, device_id)
    response.headers["Cache-Control"] = "no-store"
    return service.issue_credential(device_id)


@router.post(
    "/{device_id}/worker-credential/rotate",
    response_model=WorkerTokenIssuedRead,
)
def rotate_worker_credential(
    device_id: UUID,
    response: Response,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    device_service: Annotated[DeviceService, Depends(get_device_service)],
    service: Annotated[WorkerService, Depends(get_worker_service)],
) -> WorkerTokenIssuedRead:
    device_service.get_for_write(actor, device_id)
    response.headers["Cache-Control"] = "no-store"
    return service.rotate_credential(device_id)


@router.post(
    "/{device_id}/worker-credential/revoke",
    status_code=status.HTTP_204_NO_CONTENT,
)
def revoke_worker_credential(
    device_id: UUID,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    device_service: Annotated[DeviceService, Depends(get_device_service)],
    service: Annotated[WorkerService, Depends(get_worker_service)],
) -> None:
    device_service.get_for_write(actor, device_id)
    service.disable_token(device_id)


@router.post("", response_model=DeviceRead, status_code=status.HTTP_201_CREATED)
def create_device(
    data: DeviceCreate,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    service: Annotated[DeviceService, Depends(get_device_service)],
) -> DeviceRead:
    return to_device_read(service.create(actor, data), None)


@router.patch("/{device_id}", response_model=DeviceRead)
def update_device(
    device_id: UUID,
    data: DeviceUpdate,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    service: Annotated[DeviceService, Depends(get_device_service)],
) -> DeviceRead:
    return to_device_read(service.update(actor, device_id, data), None)


@router.delete("/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_device(
    device_id: UUID,
    actor: Annotated[ActorContext, Depends(get_device_authorized_actor)],
    service: Annotated[DeviceService, Depends(get_device_service)],
) -> None:
    service.remove(actor, device_id)
