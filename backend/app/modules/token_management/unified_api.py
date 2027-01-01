"""One administrator screen and an issuer-bound API for delegated management."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_database_session
from app.core.logging.request import get_request_id
from app.modules.access.contracts import ActorContext
from app.modules.access.http_guard import require_same_origin
from app.modules.api_tokens.api import require_human_administrator
from app.modules.human_auth.dependencies import get_human_session_token
from app.modules.token_management.api import get_token_management_service
from app.modules.token_management.manual_catalog import ADMIN_PATH, AI_PATH, DISCOVERY, ManualEdit
from app.modules.token_management.manual_service import ManualService
from app.modules.token_management.service import TokenManagementService
from app.modules.token_management.unified import AccessService, Edit, Issue, resolve
from app.modules.token_management.unified_catalog import business_catalog, check_grants


def no_store(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(dependencies=[Depends(no_store)])
Db = Annotated[Session, Depends(get_database_session)]
Config = Annotated[Settings, Depends(get_settings)]
Bearer = Annotated[str, Depends(get_human_session_token)]
Bridge = Annotated[TokenManagementService, Depends(get_token_management_service)]
Administrator = Annotated[ActorContext, Depends(require_human_administrator)]


def require_key(request, db, raw, write=False):
    if not request.headers.get("authorization"):
        raise HTTPException(401, "请提供钥匙")
    result = resolve(db, raw, for_write=write)
    request.state.log_actor = result[0].token_id
    return result


@router.get("/api/v1/ai", tags=["ai-access"])
@router.get("/api/v1/ai/me", tags=["ai-access"])
def identity(request: Request, db: Db, raw: Bearer,
             includeManuals: bool = False,
             service: Literal["centre", "product", "operations", "listing"] | None = None):
    key, grants, expires = require_key(request, db, raw)
    info = {"id": key.token_id.hex, "expiresAt": expires}
    if service is None:
        manuals = ManualService(db).directory(grants, key.delegate, full=includeManuals)
        return {**info, "name": key.name, "delegate": key.delegate, "grants": grants, "manuals": {**DISCOVERY, **manuals},
                "routes": {area: f"/api/v1/ai/{area}/" for area in grants}}
    if service not in grants:
        raise HTTPException(403, "没有该系统的权限")
    return {**info, **grants[service]}


@router.get(AI_PATH, tags=["ai-access"])
def my_manuals(request: Request, db: Db, raw: Bearer, full: bool = False):
    key, grants, _ = require_key(request, db, raw)
    return ManualService(db).directory(grants, key.delegate, full)


@router.get(AI_PATH + "/{slug}", tags=["ai-access"])
def my_manual(slug: str, request: Request, db: Db, raw: Bearer):
    key, grants, _ = require_key(request, db, raw)
    return ManualService(db).read(slug, grants, key.delegate)


@router.get(ADMIN_PATH, tags=["token-management"])
def manuals(db: Db, admin: Administrator):
    return ManualService(db).catalogue()


@router.get(ADMIN_PATH + "/{slug}", tags=["token-management"])
def manual_version(slug: str, db: Db, admin: Administrator, version: int | None = None):
    return ManualService(db).inspect(slug, version)


@router.put(ADMIN_PATH + "/{slug}", tags=["token-management"])
def edit_manual(slug: str, edit: ManualEdit, request: Request, db: Db, admin: Administrator, settings: Config):
    require_same_origin(request, settings)
    return ManualService(db).edit(slug, edit, admin.user_id, get_request_id(request))


@router.get("/api/v1/token-management/unified/catalog", tags=["token-management"])
def catalogue(request: Request, actor: Administrator):
    return business_catalog(request.app)


def administrator(request: Request, db: Db, actor: Administrator, settings: Config):
    if request.method != "GET":
        require_same_origin(request, settings)
    return AccessService(db, actor.user_id, get_request_id(request))


def manager(request: Request, db: Db, raw: Bearer):
    key, _, _ = require_key(request, db, raw)
    if not key.delegate or key.parent_id:
        raise HTTPException(403, "没有管理下属的权限")
    return AccessService(db, key.owner_user_id, get_request_id(request), key)


def secret(settings):
    return settings.api_token_recovery_key.get_secret_value() if settings.api_token_recovery_key else None


def management_routes(prefix, dependency, tag):
    routes = APIRouter(prefix=prefix, tags=[tag])

    def recheck(request, svc):
        # Acquire the issuer row only after remote catalogue calls have returned.
        if svc.parent:
            raw = request.headers["authorization"].partition(" ")[2]
            svc.parent, _, _ = require_key(request, svc.db, raw, write=True)
            if not svc.parent.delegate:
                raise HTTPException(403, "管理权限已收回")

    @routes.get("")
    def records(svc: AccessService = Depends(dependency)):
        return {"items": svc.records()}

    @routes.post("", status_code=201)
    async def issue(request: Request, cmd: Issue, bridge: Bridge, settings: Config,
                    svc: AccessService = Depends(dependency)):
        grants = await check_grants(request.app, cmd, svc, bridge)
        recheck(request, svc)
        return svc.issue(cmd, grants, secret(settings))

    @routes.patch("/{key_id}")
    async def update(request: Request, key_id: UUID, cmd: Edit, bridge: Bridge,
                     svc: AccessService = Depends(dependency)):
        grants = await check_grants(request.app, cmd, svc, bridge)
        recheck(request, svc)
        return svc.update(key_id, cmd, grants)

    @routes.post("/{key_id}/{action}")
    def change(request: Request, key_id: UUID, action: Literal["pause", "resume", "revoke", "reveal"],
               revision: UUID, settings: Config, svc: AccessService = Depends(dependency)):
        recheck(request, svc)
        if action == "reveal":
            return svc.reveal(key_id, revision, secret(settings))
        return svc.change(key_id, revision, action)

    router.include_router(routes)


management_routes("/api/v1/token-management/unified", administrator, "token-management")
management_routes("/api/v1/ai/children", manager, "ai-access")
