import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_database_session
from app.core.logging.request import get_request_id
from app.modules.access.contracts import ActorContext
from app.modules.access.http_guard import require_same_origin
from app.modules.api_tokens.api import require_human_administrator
from app.modules.token_management.owners import Assignment, OwnerService, Removal, inventory
from app.modules.token_management.service import TokenManagementService, allowed_path


router = APIRouter(prefix="/api/v1/token-management", tags=["token-management"])
_MAX_REQUEST_BYTES = 65536


def get_token_management_service(settings: Annotated[Settings, Depends(get_settings)]) -> TokenManagementService:
    return TokenManagementService(
        settings.token_manager_proxy_origin, settings.token_manager_credentials_file,
        listing_origin=settings.token_manager_listing_origin,
    )


@router.get("/owners")
def get_owners(response: Response, _actor: Annotated[ActorContext, Depends(require_human_administrator)],
               db: Annotated[Session, Depends(get_database_session)]):
    response.headers["Cache-Control"] = "no-store"
    return {"items": inventory(db)}


def owner_writer(
    request: Request, response: Response,
    actor: Annotated[ActorContext, Depends(require_human_administrator)],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_database_session)],
    bridge: Annotated[TokenManagementService, Depends(get_token_management_service)],
) -> OwnerService:
    require_same_origin(request, settings)
    response.headers["Cache-Control"] = "no-store"
    return OwnerService(db, bridge, actor.user_id, get_request_id(request))


@router.post("/owners")
async def save_owner(command: Assignment, service: Annotated[OwnerService, Depends(owner_writer)]):
    return await service.assign(command)


@router.post("/owners/delete")
async def delete_owner(command: Removal, service: Annotated[OwnerService, Depends(owner_writer)]):
    return await service.remove(command)


@router.api_route("/{service}/{path:path}", methods=["GET", "POST", "PATCH", "DELETE"])
async def manage(
    service: str,
    path: str,
    request: Request,
    _actor: Annotated[ActorContext, Depends(require_human_administrator)],
    settings: Annotated[Settings, Depends(get_settings)],
    bridge: Annotated[TokenManagementService, Depends(get_token_management_service)],
) -> Response:
    if request.url.query or not allowed_path(service, request.method, path):
        raise HTTPException(404, "接口不存在")
    if request.method != "GET":
        require_same_origin(request, settings)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > _MAX_REQUEST_BYTES:
            raise HTTPException(413, "请求过大")
    if body:
        if request.method == "GET" or request.headers.get("content-type", "").split(";", 1)[0].strip() != "application/json":
            raise HTTPException(415, "请求格式不正确")
        try:
            json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(400, "请求格式不正确") from None
    return await bridge.forward(service, request.method, path, bytes(body))
