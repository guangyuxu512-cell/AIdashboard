from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_database_session
from app.core.exceptions import COMMON_ERROR_RESPONSES, ErrorResponse
from app.core.security import SecretCipher, get_secret_cipher
from app.modules.notifications.service import NotificationService
from app.modules.reporting.api import get_logs
from app.modules.reporting.log_service import LogService
from app.modules.reporting.schemas import Receipt
from app.siyu_log_agent import LogRecord
from app.modules.workers.auth import (
    get_worker_principal,
    get_worker_provisioning_principal,
)
from app.modules.workers.schemas import (
    DeviceRuntimeRead,
    DeviceSkillCapabilityRead,
    SkillCapabilitySnapshotUpsert,
    WorkerHeartbeat,
    WorkerProvisioningRead,
)
from app.modules.workers.service import WorkerPrincipal, WorkerService
from app.modules.workers.watchdog_contract import WatchdogReport
from app.modules.workers.watchdog_service import save_watchdog_report


router = APIRouter(
    prefix="/api/v1/worker",
    tags=["worker"],
    responses={
        **COMMON_ERROR_RESPONSES,
        401: {"model": ErrorResponse, "description": "Worker 身份验证失败"},
    },
)


def get_worker_service(
    session: Annotated[Session, Depends(get_database_session)],
    cipher: Annotated[SecretCipher, Depends(get_secret_cipher)],
) -> WorkerService:
    return WorkerService(
        session,
        notification_service=NotificationService(session, cipher),
    )


@router.get("/provisioning", response_model=WorkerProvisioningRead)
def get_worker_provisioning(
    response: Response,
    principal: Annotated[
        WorkerPrincipal,
        Depends(get_worker_provisioning_principal),
    ],
    service: Annotated[WorkerService, Depends(get_worker_service)],
) -> WorkerProvisioningRead:
    response.headers["Cache-Control"] = "no-store"
    return service.get_provisioning(principal)


@router.post("/heartbeat", response_model=DeviceRuntimeRead)
def heartbeat(
    data: WorkerHeartbeat,
    principal: Annotated[WorkerPrincipal, Depends(get_worker_principal)],
    service: Annotated[WorkerService, Depends(get_worker_service)],
) -> DeviceRuntimeRead:
    return service.heartbeat(principal, data)


@router.put("/watchdog-status", status_code=204)
def put_watchdog_status(
    data: WatchdogReport,
    principal: Annotated[WorkerPrincipal, Depends(get_worker_principal)],
    session: Annotated[Session, Depends(get_database_session)],
) -> Response:
    saved = save_watchdog_report(session, principal.device_id, data)
    headers = {"Cache-Control": "no-store"}
    settings = get_settings()
    if saved is not False:
        headers["X-Device-Software"] = "1"
    if saved is not False and settings.reporting_logs_enabled and settings.reporting_execution_logs_enabled:
        headers["X-Execution-Logs"] = "1"
    return Response(status_code=409 if saved is False else 204, headers=headers)


@router.post("/execution-logs", status_code=201, response_model=Receipt)
def record_execution_log(
    data: LogRecord,
    response: Response,
    principal: Annotated[WorkerPrincipal, Depends(get_worker_principal)],
    service: Annotated[LogService, Depends(get_logs)],
) -> Receipt:
    result = service.device(data, principal.device_id)
    response.status_code = 200 if result.duplicate else 201
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post(
    "/provider-inventory",
    status_code=204,
    include_in_schema=False,
)
def save_provider_inventory(
    principal: Annotated[WorkerPrincipal, Depends(get_worker_principal)],
) -> Response:
    # Compatibility for already-installed Workers: discard old provider reports.
    # No provider state, credentials or shop binding is persisted.
    return Response(status_code=204)


@router.put(
    "/skill-capabilities",
    response_model=list[DeviceSkillCapabilityRead],
)
def sync_skill_capabilities(
    data: SkillCapabilitySnapshotUpsert,
    principal: Annotated[WorkerPrincipal, Depends(get_worker_principal)],
    service: Annotated[WorkerService, Depends(get_worker_service)],
) -> list[DeviceSkillCapabilityRead]:
    return service.sync_skill_capabilities(principal, data)
