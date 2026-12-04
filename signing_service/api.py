"""Sign request bytes; platform requests and shop sessions remain on the device."""
from __future__ import annotations

import base64
import binascii
import os
import re
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.concurrency import run_in_threadpool

from signing_service.algorithm import generate
from signing_service.auth import DeviceAuthorizer, IdentityUnavailable

MAX_SIGNED_BODY = 4 * 1024 * 1024
MAX_BASE64_BODY = 4 * ((MAX_SIGNED_BODY + 2) // 3)
MAX_BODY = 6 * 1024 * 1024


class SigningInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=16384)
    user_agent: str = Field(min_length=1, max_length=2048)
    body_base64: str = Field(default="", max_length=MAX_BASE64_BODY)
    aid: int = Field(ge=1, le=10000000, strict=True)
    page_id: int = Field(ge=1, le=10000000, strict=True)

    @field_validator("query")
    @classmethod
    def valid_query(cls, value: str) -> str:
        if (not value.isascii() or value.startswith(("?", "http://", "https://"))
                or any(ord(c) < 33 or ord(c) == 127 for c in value)
                or re.search(r"(?:^|&)a_bogus=", value, re.I)):
            raise ValueError("invalid query")
        return value

    @field_validator("user_agent")
    @classmethod
    def valid_user_agent(cls, value: str) -> str:
        if any(c in value for c in "\r\n\x00"):
            raise ValueError("invalid user agent")
        return value

    def body_bytes(self) -> bytes:
        try:
            raw = base64.b64decode(self.body_base64, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("invalid body") from None
        if len(raw) > MAX_SIGNED_BODY:
            raise ValueError("body too large")
        return raw


def create_app(authorizer=None, signer=generate) -> FastAPI:
    identity = authorizer or DeviceAuthorizer(os.environ.get("SIGNER_IDENTITY_ORIGIN", ""))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await identity.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, str]:
        if not getattr(identity, 'configured', True):
            raise HTTPException(503, '设备认证未配置')
        return {"status": "ok"}

    @app.post("/v1/sign")
    async def sign(request: Request, response: Response, authorization: str | None = Header(default=None),
                   device: str | None = Header(default=None, alias="X-Device-ID")) -> dict[str, str]:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "设备认证无效")
        token = authorization[7:]
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
            raise HTTPException(401, "设备认证无效")
        try:
            device_id = UUID(device or "")
        except (ValueError, TypeError):
            raise HTTPException(401, "设备认证无效") from None
        try:
            valid = await identity.authorize(device_id, token)
        except IdentityUnavailable:
            raise HTTPException(503, "设备认证暂不可用") from None
        if not valid:
            raise HTTPException(403, "设备未获授权")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_BODY:
                raise HTTPException(413, "请求过大")
        try:
            fields = SigningInput.model_validate_json(body)
            raw = fields.body_bytes()
        except (ValueError, ValidationError):
            raise HTTPException(422, "签名参数无效") from None
        try:
            signature = await run_in_threadpool(signer, fields.query, fields.user_agent,
                                                body=raw, aid=fields.aid, page_id=fields.page_id)
            if not isinstance(signature, str) or not signature:
                raise ValueError("invalid signature")
        except Exception:
            raise HTTPException(503, "签名暂不可用") from None
        response.headers["Cache-Control"] = "no-store"
        return {"signature": signature}

    return app


app = create_app()
