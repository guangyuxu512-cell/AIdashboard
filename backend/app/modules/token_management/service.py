import json
import re
from pathlib import Path

import httpx
from fastapi import HTTPException
from fastapi.responses import Response


_ID = r"[0-9a-f]{32}"
_GRANT_ENDPOINTS = {
    "product": "api/v1/tokens/delete-grants",
    "operations": "api/v1/tokens/delete-grants",
    "listing": "listing/admin/ai-tokens/delete-grants",
    "collector": "collector-api/v1/admin/browsers/delete-grants",
}
_SCOPED_RULES = (
    ("GET", r"api/v1/tokens"),
    ("GET", r"api/v1/tokens/permissions"),
    ("GET", r"api/v1/product-groups"),
    ("POST", r"api/v1/tokens"),
    ("PATCH", rf"api/v1/tokens/{_ID}"),
    ("DELETE", rf"api/v1/tokens/{_ID}"),
    ("POST", rf"api/v1/tokens/{_ID}/reveal"),
)
_COLLECTOR_RULES = (
    ("GET", r"collector-api/v1/admin/browsers"),
    ("POST", rf"collector-api/v1/admin/browsers/{_ID}/submit-token"),
    ("DELETE", rf"collector-api/v1/admin/browsers/{_ID}/submit-token"),
    ("POST", rf"collector-api/v1/admin/browsers/{_ID}/submit-token/reveal"),
    ("PATCH", rf"collector-api/v1/admin/browsers/{_ID}/submit-token/permissions"),
)
_LISTING_RULES = (
    ("GET", r"listing/admin/ai-tokens"),
    ("GET", r"listing/admin/ai-tokens/permissions"),
    ("GET", r"listing/admin/legacy-ai-tokens"),
    ("GET", r"listing/admin/windows"),
    ("POST", r"listing/admin/ai-tokens"),
    ("PATCH", rf"listing/admin/ai-tokens/{_ID}"),
    ("DELETE", rf"listing/admin/ai-tokens/{_ID}"),
    ("POST", rf"listing/admin/ai-tokens/{_ID}/reveal"),
    ("POST", rf"listing/admin/legacy-ai-tokens/{_ID}/reveal"),
)
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_ERROR_BYTES = 4096
_GRANT_DENIED_DETAIL = "不能分配自己没有的权限"


async def _known_grant_denial(upstream: httpx.Response) -> bool:
    """Recognize one bounded business error without forwarding upstream data."""
    if "application/json" not in upstream.headers.get("content-type", "").lower():
        return False
    data = bytearray()
    async for chunk in upstream.aiter_bytes():
        if len(data) + len(chunk) > _MAX_ERROR_BYTES:
            return False
        data.extend(chunk)
    try:
        body = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return False
    return isinstance(body, dict) and body.get("detail") == _GRANT_DENIED_DETAIL


def allowed_path(service: str, method: str, path: str) -> bool:
    if service == 'operations' and method == 'GET' and path == 'api/v1/sourcing/worker/overview':
        return True
    rules = _SCOPED_RULES if service in {"product", "operations"} else (
        _COLLECTOR_RULES if service == "collector" else _LISTING_RULES if service == "listing" else ()
    )
    return any(method == verb and re.fullmatch(pattern, path) for verb, pattern in rules)


class TokenManagementService:
    def __init__(self, origin: str | None, credentials_file: Path | None, *, listing_origin: str | None = None, transport=None):
        self._origin = origin
        self._listing_origin = listing_origin
        self._credentials_file = credentials_file
        self._transport = transport

    def _credential(self, service: str) -> str:
        try:
            if self._credentials_file is None or self._credentials_file.stat().st_size > 32768:
                raise ValueError
            document = json.loads(self._credentials_file.read_text(encoding="utf-8"))
            value = document[service]
            if not isinstance(value, str) or not value or len(value) > 4096:
                raise ValueError
            if not value.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in value):
                raise ValueError
            return value
        except (OSError, KeyError, TypeError, ValueError):
            raise HTTPException(503, "该服务暂不可用，请检查服务连接") from None

    async def forward(self, service: str, method: str, path: str, body: bytes) -> Response:
        if not allowed_path(service, method, path):
            raise HTTPException(404, "接口不存在")
        return await self._send(service, method, path, body)

    async def delete_grants(self, service: str, refs: list[str], *, check_only: bool) -> dict:
        # Deliberately not exposed through the generic proxy.
        body = json.dumps({"refs": refs, "checkOnly": check_only}).encode()
        reply = await self._send(service, "POST", _GRANT_ENDPOINTS[service], body)
        if reply.status_code != 200:
            raise HTTPException(reply.status_code, "授权未确认")
        try:
            result = json.loads(reply.body)
        except ValueError:
            result = None
        if not isinstance(result, dict):
            raise HTTPException(502, "授权未确认")
        return result

    async def _send(self, service: str, method: str, path: str, body: bytes) -> Response:
        origin = self._listing_origin if service == "listing" else self._origin
        if not origin:
            raise HTTPException(503, "该服务暂不可用，请检查服务连接")
        credential = self._credential(service)
        url = f"{origin}/{path}" if service == "listing" else f"{origin}/token-admin/_{service}/{path}"
        headers = {"Accept": "application/json"}
        if service == "listing":
            headers["X-Listing-Admin-Key"] = credential
            headers["Origin"] = "https://pdc.mysiyuai.top"
        else:
            headers["Authorization"] = f"Bearer {credential}"
        if body:
            headers["Content-Type"] = "application/json"
        try:
            async with httpx.AsyncClient(
                timeout=12.0, follow_redirects=False, trust_env=False, transport=self._transport,
            ) as client:
                async with client.stream(method, url, headers=headers, content=body) as upstream:
                    code = upstream.status_code
                    if (code == 403 and service in {"product", "operations"}
                            and method in {"POST", "PATCH"}
                            and re.fullmatch(rf"api/v1/tokens(?:/{_ID})?", path)
                            and await _known_grant_denial(upstream)):
                        return Response(
                            content='{"code":"TOKEN_GRANT_EXCEEDS_AUTHORITY"}', status_code=409,
                            media_type="application/json", headers={"Cache-Control": "no-store"},
                        )
                    if code in (401, 403):
                        raise HTTPException(503, "该服务暂不可用，请检查服务连接")
                    if not 200 <= code < 300:
                        if not 400 <= code < 500:
                            code = 502
                        return Response(
                            content='{"detail":"服务请求未能完成"}', status_code=code,
                            media_type="application/json", headers={"Cache-Control": "no-store"},
                        )
                    if code == 204:
                        return Response(status_code=204, headers={"Cache-Control": "no-store"})
                    if "application/json" not in upstream.headers.get("content-type", "").lower():
                        raise HTTPException(502, "服务返回格式不正确")
                    data = bytearray()
                    async for chunk in upstream.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > _MAX_RESPONSE_BYTES:
                            raise HTTPException(502, "服务返回数据过大")
                    return Response(
                        content=bytes(data), status_code=code, media_type="application/json",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
                    )
        except httpx.HTTPError:
            raise HTTPException(502, "该服务暂时无法连接") from None
