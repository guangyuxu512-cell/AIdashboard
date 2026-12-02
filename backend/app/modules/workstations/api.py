"""Device-authenticated workstation reporting and application-scoped discovery."""
from typing import Annotated
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_database_session
from app.modules.sessions.application_auth import ApplicationPrincipal
from app.modules.workers.auth import get_worker_principal
from app.modules.workers.precheck_api import _enabled, _service, require_precheck_application
from app.modules.workers.precheck_service import WorkerPrecheckService
from app.modules.workers.service import WorkerPrincipal
from app.modules.workstations.precheck import WorkstationPrecheckView
from app.modules.workstations.schemas import (DeviceIdentityRead, ExecutorDeviceShop, RegistrationReceipt, ReportReceipt,
    WorkstationIdentity, WorkstationRegistration, WorkstationReport)
from app.modules.workstations.service import WorkstationService


router = APIRouter(prefix="/api/v1/workstations", tags=["workstations"])
application_router = APIRouter(prefix="/internal/applications/v1/workstations", tags=["application-workstations"])


def get_workstation_service(session: Annotated[Session, Depends(get_database_session)]) -> WorkstationService:
    return WorkstationService(session)


@router.get("/identity", response_model=DeviceIdentityRead)
def identity(response: Response,
             principal: Annotated[WorkerPrincipal, Depends(get_worker_principal)],
             service: Annotated[WorkstationService, Depends(get_workstation_service)]) -> DeviceIdentityRead:
    response.headers["Cache-Control"] = "no-store"
    return service.identity(principal.device_id)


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
                        dependencies=[Depends(_enabled)])
def precheck_device_shops(response: Response,
                          principal: Annotated[ApplicationPrincipal, Depends(require_precheck_application)],
                          session: Annotated[Session, Depends(get_database_session)],
                          legacy: Annotated[WorkerPrecheckService, Depends(_service)],
                          device_id: UUID, executor_kind: Literal["worker", "workstation"]) -> list[dict]:
    response.headers["Cache-Control"] = "no-store"
    return WorkstationPrecheckView(session, legacy).list(principal, device_id=device_id, executor_kind=executor_kind)
