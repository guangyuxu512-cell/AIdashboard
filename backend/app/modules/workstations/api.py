"""Device-authenticated workstation reporting and application-scoped discovery."""
from typing import Annotated
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_database_session
from app.modules.sessions.application_auth import ApplicationAuthenticator, ApplicationPrincipal
from app.modules.workers.auth import get_worker_principal
from app.modules.workers.precheck_api import bearer, require_precheck_application
from app.modules.workers.precheck_service import PrecheckUnavailable, WorkerPrecheckService
from app.modules.workers.service import WorkerPrincipal
from app.modules.workstations.precheck import WorkstationPrecheckView
from app.modules.workstations.schemas import (DeviceIdentityRead, ExecutorDeviceShop, RegistrationReceipt, ReportReceipt,
    WorkstationIdentity, WorkstationRegistration, WorkstationReport)
from app.modules.workstations.service import WorkstationService


router = APIRouter(prefix="/api/v1/workstations", tags=["workstations"])
application_router = APIRouter(prefix="/internal/applications/v1/workstations", tags=["application-workstations"])


def get_workstation_service(session: Annotated[Session, Depends(get_database_session)]) -> WorkstationService:
    return WorkstationService(session)


def _workstation_enabled(settings: Settings) -> bool:
    value = settings.application_workstation_precheck_enabled
    return settings.application_worker_precheck_enabled if value is None else value


def _require_workstation_enabled(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not _workstation_enabled(settings):
        raise PrecheckUnavailable()


def _workstation_authenticator(settings: Annotated[Settings, Depends(get_settings)]) -> ApplicationAuthenticator:
    return ApplicationAuthenticator(enabled=_workstation_enabled(settings), path=(
        settings.application_workstation_precheck_clients_file
        or settings.application_worker_precheck_clients_file
        or settings.application_shop_session_clients_file))


def require_workstation_application(
    request: Request,
    auth: Annotated[ApplicationAuthenticator, Depends(_workstation_authenticator)],
    authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    client_id: Annotated[str | None, Header(alias="X-Application-ID")] = None,
) -> ApplicationPrincipal:
    return require_precheck_application(request, auth, authorization, client_id)


def _workstation_precheck_service(
    session: Annotated[Session, Depends(get_database_session)],
    auth: Annotated[ApplicationAuthenticator, Depends(_workstation_authenticator)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> WorkerPrecheckService:
    return WorkerPrecheckService(session, auth, settings)


@router.get("/identity", response_model=DeviceIdentityRead)
def identity(response: Response,
             principal: Annotated[WorkerPrincipal, Depends(get_worker_principal)],
             service: Annotated[WorkstationService, Depends(get_workstation_service)],
             instance_id: UUID | None = None,
             generation: Annotated[int | None, Query(ge=1)] = None) -> DeviceIdentityRead:
    response.headers["Cache-Control"] = "no-store"
    value = service.identity(principal.device_id)
    if (instance_id is None) != (generation is None):
        raise HTTPException(status_code=422, detail="工作站实例不完整")
    if instance_id is not None and generation is not None:
        service.require_live_instance(principal.device_id,
            WorkstationIdentity(instance_id=instance_id, generation=generation))
    return value


@router.post("/register", response_model=RegistrationReceipt)
def register(data: WorkstationRegistration, response: Response,
             principal: Annotated[WorkerPrincipal, Depends(get_worker_principal)],
             service: Annotated[WorkstationService, Depends(get_workstation_service)]) -> RegistrationReceipt:
    response.headers["Cache-Control"] = "no-store"
    return service.register(principal.device_id, data)


@router.put("/readiness", response_model=ReportReceipt)
def report(data: WorkstationReport, response: Response,
           principal: Annotated[WorkerPrincipal, Depends(get_worker_principal)],
           service: Annotated[WorkstationService, Depends(get_workstation_service)]) -> ReportReceipt:
    response.headers["Cache-Control"] = "no-store"
    return service.report(principal.device_id, data)


@router.post("/release", status_code=status.HTTP_204_NO_CONTENT)
def release(data: WorkstationIdentity,
            principal: Annotated[WorkerPrincipal, Depends(get_worker_principal)],
            service: Annotated[WorkstationService, Depends(get_workstation_service)]) -> Response:
    service.release(principal.device_id, data)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"})


@application_router.get("/precheck-device-shops", response_model=list[ExecutorDeviceShop],
                        dependencies=[Depends(_require_workstation_enabled)])
def precheck_device_shops(response: Response,
                          principal: Annotated[ApplicationPrincipal, Depends(require_workstation_application)],
                          session: Annotated[Session, Depends(get_database_session)],
                          legacy: Annotated[WorkerPrecheckService, Depends(_workstation_precheck_service)],
                          device_id: UUID, executor_kind: Literal["worker", "workstation"]) -> list[dict]:
    response.headers["Cache-Control"] = "no-store"
    return WorkstationPrecheckView(session, legacy).list(principal, device_id=device_id, executor_kind=executor_kind)
