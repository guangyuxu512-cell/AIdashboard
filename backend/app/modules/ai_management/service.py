from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ValidationError

from app.core.config import Settings


class AiManagementService:
    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None):
        self.origin = settings.ai_directory_origin
        self.token = settings.ai_directory_token
        self.transport = transport
        self.production = settings.runtime_environment == "production"

    @property
    def configured(self) -> bool:
        if not self.origin or self.token is None or not self.token.get_secret_value():
            return False
        url = urlsplit(self.origin)
        schemes = {"https"} if self.production else {"http", "https"}
        return bool(
            url.scheme in schemes and url.hostname and
            not (url.username or url.password or url.query or url.fragment) and url.path in {"", "/"}
        )

    async def request[Model: BaseModel](
        self, method: str, route: str, response_model: type[Model],
        *, params: dict | None = None, body: dict | None = None,
        include_connected: bool = False,
    ) -> Model:
        if not self.configured or self.token is None:
            raise HTTPException(503, "AI 服务未连接")
        try:
            async with httpx.AsyncClient(
                base_url=self.origin, transport=self.transport,
                timeout=httpx.Timeout(12, connect=4), trust_env=False, follow_redirects=False,
                headers={"Authorization": f"Bearer {self.token.get_secret_value()}"},
            ) as client:
                response = await client.request(method, "/api/admin/overview/" + route, params=params, json=body)
            if response.status_code == 409:
                raise HTTPException(409, "岗位绑定已变更，请刷新后重新打开对话")
            if response.status_code == 403:
                raise HTTPException(403, "岗位未启用或会话需要复核")
            if response.status_code == 404 and route != "roles":
                # A Hub without this adapter must be reported as unavailable.
                code = response.json().get("error", {}).get("code")
                if code in {"account_not_found", "workflow_not_found"}:
                    raise HTTPException(404, "岗位或消息记录已不存在")
            response.raise_for_status()
            data = response.json()
            if include_connected:
                data = {**data, "connected": True}
            return response_model.model_validate(data)
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, ValidationError):
            raise HTTPException(503, "AI 服务暂不可读，请稍后刷新") from None
