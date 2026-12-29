"""Validate requested business permissions against the live native catalogues."""
import json
from uuid import UUID

from fastapi import HTTPException

from app.modules.api_tokens.catalog import permissions_catalog
from app.modules.api_tokens.service import ApiTokenService
from app.modules.token_management.unified import KeyChange


def business_catalog(app):
    # Human administration, connector credentials and source-bound writers stay separate.
    return [item for item in permissions_catalog(app) if (
        item["module"] in {"tasks", "schedules", "assets", "operating-dashboard"}
        or (item["module"] == "devices" and item["id"].startswith("GET ") and "credential" not in item["id"])
        or item["id"] in {"GET /api/v1/reporting/inspection", "GET /api/v1/auth/me",
                          "GET /api/v1/access/me/teams"}
    )]


async def fetch(bridge, area, path):
    response = await bridge.forward(area, "GET", path, b"")
    if response.status_code != 200:
        raise HTTPException(503, "无法核对可用权限")
    return json.loads(response.body)


async def check_grants(app, cmd: KeyChange, svc, bridge):
    grants = {}
    for area, grant in cmd.grants.items():
        permissions = sorted(set(grant.permissions))
        scope = None if grant.scope is None else sorted(set(grant.scope))
        if area == "centre":
            try:
                teams = [UUID(t) for t in scope] if scope else None
            except ValueError:
                raise HTTPException(422, "团队不存在") from None
            permissions, scope = ApiTokenService._validate(permissions, teams, cmd.expiresAt,
                                                           business_catalog(app))
            ApiTokenService(svc.db)._validate_teams(teams)
        elif area in {"operations", "product", "listing"}:
            if svc.parent:
                # Check the issuer before doing any privileged service lookups.
                svc.check(cmd, {area: {"permissions": permissions, "scope": scope}}, svc.parent)
            listing = area == "listing"
            path = "listing/admin/ai-tokens/permissions" if listing else "api/v1/tokens/permissions"
            data = await fetch(bridge, area, path)
            allowed = {i["id"] for i in data["items"] if (listing or i.get("canGrant") is True)
                       and not i["id"].startswith("token.") and not i["id"].endswith(".worker")}
            if not set(permissions) <= allowed:
                raise HTTPException(403, "不能分配该权限")
            if not listing:
                if area == "operations" and scope and any(p.startswith("marketing.") for p in permissions):
                    raise HTTPException(422, "优惠仍需按店铺权限执行，不能限定候选分组")
                limit = data["groupIds"]
                if limit is not None and (scope is None or not set(scope) <= set(limit)):
                    raise HTTPException(403, "超出分组范围")
                if data.get("expiresAt") is not None and (
                    not cmd.expiresAt or cmd.expiresAt.timestamp() > data["expiresAt"]
                ):
                    raise HTTPException(403, "超出授权期限")
            if scope:
                if listing:
                    windows = await fetch(bridge, area, "listing/admin/windows")
                    valid = {w["windowId"] for w in windows["windows"]}
                else:
                    groups = await fetch(bridge, area, "api/v1/product-groups")
                    valid = {g["groupId"] for g in groups["groups"]} | {"ungrouped"}
                if not set(scope) <= valid:
                    raise HTTPException(422, "分组或窗口不存在，请刷新")
        else:
            raise HTTPException(422, "未知业务")
        grants[area] = {"permissions": permissions, "scope": scope}
    return grants
