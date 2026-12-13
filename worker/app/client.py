from datetime import datetime
import asyncio
import base64
import hashlib
import json
import os
import re
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from app.config import WorkerSettings
from app.contracts import (
    RuntimeEvent,
    SkillCapabilitySnapshot,
    WorkerTask,
)


class WorkerApiError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status_code = status_code


def _selection_terminal_payload(*, status: str, result: dict[str, Any] | None,
                                error_code: str | None, error_message: str | None) -> bytes:
    return json.dumps({'status': status, 'result': result, 'error_code': error_code,
                       'error_message': error_message}, ensure_ascii=False,
                      sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _selection_ack_code(status: str, error_code: str | None) -> str | None:
    return ((error_code if error_code and re.fullmatch(r'[A-Z][A-Z0-9_]{2,63}', error_code)
             else 'SELECTION_FAILED') if status == 'failed' else None)


class WorkerApiClient:
    def __init__(
        self,
        settings: WorkerSettings,
        client: httpx.AsyncClient | None = None,
        product_client: httpx.AsyncClient | None = None,
        operations_client: httpx.AsyncClient | None = None,
        operations_direct_client: httpx.AsyncClient | None = None,
        signing_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._inventory_health_retry_at = 0.0
        self._inventory_supported_level = 2
        self._direct_attempts: dict[UUID, int] = {}
        self._direct_precheck_inputs: dict[UUID, dict[str, Any]] = {}
        self._operations_direct_attempts: dict[UUID, int] = {}
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(
            base_url=str(settings.server_url).rstrip("/"),
            timeout=settings.request_timeout_seconds,
            headers={
                "Authorization": (
                    f"Bearer {settings.device_token.get_secret_value()}"
                ),
                "X-Device-ID": str(settings.device_id),
            },
        )
        self._owns_product_client = product_client is None
        self.operations_client = operations_client
        operations_origin = str(settings.operations_direct_origin).rstrip('/') if settings.operations_direct_origin else None
        if operations_origin is None and str(settings.server_url).rstrip('/') in {
            'https://119.29.188.118', 'https://center.mysiyuai.top',
        }:
            operations_origin = 'https://center.mysiyuai.top/operations'
        self._operations_direct_origin = operations_origin
        self._owns_operations_direct_client = operations_direct_client is None
        self.operations_direct_client = operations_direct_client
        if self.operations_direct_client is None and operations_origin is not None:
            self.operations_direct_client = httpx.AsyncClient(
                timeout=settings.request_timeout_seconds, follow_redirects=False, trust_env=False)
        product_origin = str(settings.product_precheck_origin).rstrip("/") if settings.product_precheck_origin else None
        if product_origin is None and str(settings.server_url).rstrip("/") in {
            "https://119.29.188.118",  # Existing installations keep their stored address.
            "https://center.mysiyuai.top",
        }:
            product_origin = "https://pdc.mysiyuai.top"
        self.product_client = product_client
        if self.product_client is None and product_origin is not None:
            self.product_client = httpx.AsyncClient(
                base_url=product_origin, timeout=settings.request_timeout_seconds, follow_redirects=False,
                headers={"Authorization": f"Bearer {settings.device_token.get_secret_value()}",
                         "X-Device-ID": str(settings.device_id)},
            )
        signing_origin = str(settings.signing_service_origin).rstrip('/') if settings.signing_service_origin else None
        if signing_origin is None and str(settings.server_url).rstrip('/') in {
            'https://119.29.188.118', 'https://center.mysiyuai.top',
        }:
            signing_origin = 'https://center.mysiyuai.top/signing'
        self._signing_origin = signing_origin
        self._owns_signing_client = signing_client is None
        self.signing_client = signing_client
        if self.signing_client is None and signing_origin is not None:
            self.signing_client = httpx.AsyncClient(timeout=settings.request_timeout_seconds,
                                                    follow_redirects=False, trust_env=False)

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()
        if self._owns_product_client and self.product_client is not None:
            await self.product_client.aclose()
        if self._owns_operations_direct_client and self.operations_direct_client is not None:
            await self.operations_direct_client.aclose()
        if self._owns_signing_client and self.signing_client is not None:
            await self.signing_client.aclose()

    async def heartbeat(
        self,
        *,
        worker_version: str,
        started_at: datetime,
    ) -> None:
        response = await self.client.post(
            "/api/v1/worker/heartbeat",
            json={
                "worker_version": worker_version,
                "started_at": started_at.isoformat(),
            },
        )
        self._raise_for_error(response)

    async def claim(self) -> WorkerTask | None:
        response = await self.client.post("/api/v1/worker/tasks/claim")
        if response.status_code == 204:
            return None
        self._raise_for_error(response)
        return WorkerTask.model_validate(response.json())

    async def claim_precheck(self) -> WorkerTask | None:
        # A distinct endpoint makes a new Worker safe against an old Backend:
        # an unknown route cannot accidentally claim an ordinary RPA task.
        response = await self.client.post("/api/v1/worker/tasks/claim-precheck")
        if response.status_code in {204, 404}:
            return None
        self._raise_for_error(response)
        task = WorkerTask.model_validate(response.json())
        if task.skill_id != "douyin.category_schema":
            raise WorkerApiError("WORKER_CLAIM_INVALID", "预检领取返回了其他任务", 0)
        return task

    def _direct_headers(self, attempt: int | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.settings.device_token.get_secret_value()}",
                   "X-Device-ID": str(self.settings.device_id)}
        if attempt is not None:
            headers["X-Precheck-Attempt"] = str(attempt)
        return headers

    async def claim_product_direct(self) -> WorkerTask | None:
        if self.product_client is None:
            return None
        response = await self.product_client.post("/api/v1/direct-precheck-worker/claim",
                                                  headers=self._direct_headers(), follow_redirects=False)
        if response.status_code in (204, 404):
            return None
        self._raise_for_error(response)
        task = WorkerTask.model_validate(response.json())
        if (task.skill_id != "douyin.category_schema" or task.result_delivery != "product_direct"
                or task.direct_attempt is None or len(task.local_shops) != 1):
            raise WorkerApiError("DIRECT_CLAIM_INVALID", "商品库预检任务无效", 0)
        self._direct_attempts[task.task_id] = task.direct_attempt
        self._direct_precheck_inputs[task.task_id] = dict(task.input)
        return task

    def release_direct_task(self, task_id: UUID) -> None:
        self._direct_attempts.pop(task_id, None)
        self._direct_precheck_inputs.pop(task_id, None)

    def _operations_headers(self, attempt: int | None = None) -> dict[str, str]:
        headers = {'Authorization': f'Bearer {self.settings.device_token.get_secret_value()}',
                   'X-Device-ID': str(self.settings.device_id)}
        if attempt is not None:
            headers['X-Operations-Attempt'] = str(attempt)
        return headers

    async def claim_operations_direct(self) -> WorkerTask | None:
        if self.operations_direct_client is None or self._operations_direct_origin is None:
            return None
        # Declaring merchant_products v2 makes warehouse online/offline tasks
        # claimable; selection/store tasks stay claimable under the same
        # headers, so one claim covers all three. Marketing stays
        # workstation-only and is never claimed here.
        headers = {**self._operations_headers(),
                   'X-Operations-Capability': 'douyin.merchant_products',
                   'X-Operations-Capability-Version': '2'}
        response = await self.operations_direct_client.post(
            self._operations_direct_origin + '/internal/worker/v1/direct/claim',
            headers=headers, follow_redirects=False)
        if response.status_code == 422:
            # An older Operations server does not know this capability yet;
            # fall back to the headerless claim so selection/store keep
            # flowing (warehouse tasks simply stay pending there).
            response = await self.operations_direct_client.post(
                self._operations_direct_origin + '/internal/worker/v1/direct/claim',
                headers=self._operations_headers(), follow_redirects=False)
        if response.status_code in (204, 404):
            return None
        self._raise_for_error(response)
        task = WorkerTask.model_validate(response.json())
        valid_operation = ((task.skill_id == 'douyin.compass_selection'
                            and task.input.get('operation') in {'categories', 'rank', 'basic'})
                           or (task.skill_id == 'douyin.merchant_products'
                               and task.input.get('operation') in {'list', 'online', 'offline'}))
        if (task.result_delivery != 'operations_direct' or task.direct_attempt is None
                or len(task.local_shops) != 1 or task.local_shops[0].platform != 'douyin'
                or not task.local_shops[0].platform_shop_id or not valid_operation):
            raise WorkerApiError('OPERATIONS_DIRECT_CLAIM_INVALID', '运营中心任务无效', 0)
        self._operations_direct_attempts[task.task_id] = task.direct_attempt
        return task

    def release_operations_direct_task(self, task_id: UUID) -> None:
        self._operations_direct_attempts.pop(task_id, None)

    async def claim_parallel(self, kind: str) -> WorkerTask | None:
        if kind not in {'precheck', 'basic', 'selection'}:
            raise ValueError('invalid parallel task kind')
        response = await self.client.post('/api/v1/worker/tasks/claim-parallel', params={'kind': kind})
        fallback_basic = kind == 'selection' and response.status_code == 422
        if fallback_basic:
            # Old servers understand only basic. They keep rank/categories
            # exclusive until the upgraded server is deployed.
            response = await self.client.post('/api/v1/worker/tasks/claim-parallel', params={'kind': 'basic'})
        self.parallel_claim_supported = response.status_code != 404
        if response.status_code in {204, 404}:
            return None
        self._raise_for_error(response)
        task = WorkerTask.model_validate(response.json())
        valid = (task.skill_id == 'douyin.category_schema' if kind == 'precheck' else
                 (task.skill_id == 'douyin.compass_selection' and task.input.get('operation') in
                  ({'basic'} if kind == 'basic' or fallback_basic else {'categories', 'rank', 'basic'}))
                 or (kind == 'selection' and not fallback_basic and task.skill_id == 'douyin.merchant_products'
                     and task.input.get('operation') == 'list'))
        if not valid:
            raise WorkerApiError('WORKER_CLAIM_INVALID', '并行领取返回了其他任务', 0)
        return task

    async def download_task_asset(self, download_path: str) -> bytes:
        if not download_path.startswith("/api/v1/worker/tasks/"):
            raise WorkerApiError(
                "WORKER_ASSET_PATH_INVALID",
                "Worker asset download path is invalid",
                0,
            )
        response = await self.client.get(download_path)
        self._raise_for_error(response)
        return response.content

    async def fetch_capability_manifest(self) -> dict[str, str]:
        import json
        content = bytearray()
        async with self.client.stream("GET", "/api/v1/worker/capability-packages/manifest", follow_redirects=False) as response:
            if not response.is_success:
                raise WorkerApiError("CAPABILITY_MANIFEST_UNAVAILABLE", "Capability manifest unavailable", response.status_code)
            async for chunk in response.aiter_bytes():
                if len(content) + len(chunk) > 128 * 1024:
                    raise WorkerApiError("CAPABILITY_MANIFEST_TOO_LARGE", "Capability manifest exceeds limit", 0)
                content.extend(chunk)
        value = json.loads(content)
        if not isinstance(value, dict):
            raise WorkerApiError("CAPABILITY_MANIFEST_INVALID", "Capability manifest is invalid", 0)
        return value

    async def download_capability_package(self, digest: str, *, max_size: int) -> bytes:
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise WorkerApiError("CAPABILITY_DIGEST_INVALID", "Capability digest is invalid", 0)
        payload = bytearray()
        async with self.client.stream("GET", f"/api/v1/worker/capability-packages/blobs/{digest}", follow_redirects=False) as response:
            if not response.is_success:
                raise WorkerApiError("CAPABILITY_PACKAGE_UNAVAILABLE", "Capability package unavailable", response.status_code)
            async for chunk in response.aiter_bytes():
                if len(payload) + len(chunk) > max_size:
                    raise WorkerApiError("CAPABILITY_PACKAGE_TOO_LARGE", "Capability package exceeds limit", 0)
                payload.extend(chunk)
        return bytes(payload)

    async def fetch_base_release_manifest(self) -> dict[str, str]:
        content = bytearray()
        async with self.client.stream("GET", "/api/v1/worker/base-releases/manifest", follow_redirects=False) as response:
            if not response.is_success:
                raise WorkerApiError("BASE_RELEASE_UNAVAILABLE", "Worker release unavailable", response.status_code)
            async for chunk in response.aiter_bytes():
                if len(content) + len(chunk) > 128 * 1024:
                    raise WorkerApiError("BASE_RELEASE_INVALID", "Worker release manifest exceeds limit", 0)
                content.extend(chunk)
        value = json.loads(content)
        if not isinstance(value, dict):
            raise WorkerApiError("BASE_RELEASE_INVALID", "Worker release manifest is invalid", 0)
        return value

    async def download_base_release(self, digest: str, *, size: int, target: Path) -> None:
        if (len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest)
                or not 0 < size <= 256 * 1024 * 1024):
            raise WorkerApiError("BASE_RELEASE_INVALID", "Worker release metadata is invalid", 0)
        actual, count = hashlib.sha256(), 0
        try:
            with target.open("xb") as output:
                async with self.client.stream("GET", f"/api/v1/worker/base-releases/blobs/{digest}", follow_redirects=False) as response:
                    if not response.is_success:
                        raise WorkerApiError("BASE_RELEASE_UNAVAILABLE", "Worker release unavailable", response.status_code)
                    async for chunk in response.aiter_bytes():
                        count += len(chunk)
                        if count > size:
                            raise WorkerApiError("BASE_RELEASE_INVALID", "Worker release size is invalid", 0)
                        actual.update(chunk)
                        output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            if count != size or actual.hexdigest() != digest:
                raise WorkerApiError("BASE_RELEASE_INVALID", "Worker release checksum is invalid", 0)
        except BaseException:
            target.unlink(missing_ok=True)
            raise

    async def report_rpa_inventory(self, payload: dict[str, Any]) -> None:
        shops = payload.get("shops")
        if not isinstance(shops, list) or not shops:
            response = await self.client.put("/api/v1/worker/rpa-shop-inventory", json=payload)
            self._raise_for_error(response)
            return
        compass_fields = {"compassSessionStatus", "compassSessionCheckedAt"}
        old_health_fields = {"sessionStatus", "sessionCheckedAt", "compassSessionVerified"}
        present = {key for shop in shops if isinstance(shop, dict) for key in shop}
        max_level = 2 if present & compass_fields else 1 if present & old_health_fields else 0
        level = max_level if monotonic() >= self._inventory_health_retry_at else min(max_level, self._inventory_supported_level)
        while True:
            omit = set() if level == 2 else compass_fields if level == 1 else compass_fields | old_health_fields
            body = {**payload, "shops": [
                {key: value for key, value in shop.items() if key not in omit}
                if isinstance(shop, dict) else shop for shop in shops
            ]}
            response = await self.client.put("/api/v1/worker/rpa-shop-inventory", json=body)
            if response.status_code != 422 or level == 0:
                break
            # Older servers can still receive the fields they understand.
            level -= 1
        if response.is_success:
            self._inventory_supported_level = level
            self._inventory_health_retry_at = monotonic() + 300 if level < max_level else 0.0
        self._raise_for_error(response)

    async def sign_raw(self, query: str, user_agent: str, *, body: bytes = b'',
                       aid: int, page_id: int, timeout_seconds: float | None = None) -> str:
        if self.signing_client is None or self._signing_origin is None:
            raise WorkerApiError('SIGNER_UNCONFIGURED', '签名服务未配置', 0)
        payload = {'query': query, 'user_agent': user_agent,
                   'body_base64': base64.b64encode(body).decode('ascii'), 'aid': aid, 'page_id': page_id}
        last_status = 0
        for attempt in range(3):
            try:
                options = {} if timeout_seconds is None else {'timeout': timeout_seconds}
                response = await self.signing_client.post(self._signing_origin + '/v1/sign', json=payload,
                                                           headers=self._direct_headers(), follow_redirects=False, **options)
                last_status = response.status_code
                if response.status_code in (401, 403):
                    raise WorkerApiError('SIGNER_AUTH_FAILED', '签名服务设备认证失败', response.status_code)
                if response.status_code in (400, 413, 422):
                    raise WorkerApiError('SIGNER_INPUT_INVALID', '签名参数无效', response.status_code)
                if response.is_success:
                    data = response.json()
                    signature = data.get('signature') if isinstance(data, dict) and set(data) == {'signature'} else None
                    if (not isinstance(signature, str) or not 0 < len(signature) <= 4096
                            or any(ord(c) < 33 or ord(c) == 127 for c in signature)):
                        raise ValueError('invalid signer response')
                    return signature
            except (httpx.HTTPError, ValueError, TypeError):
                last_status = 0
            if attempt < 2:
                await asyncio.sleep(0.5 * (attempt + 1))
        raise WorkerApiError('SIGNER_UNAVAILABLE', '签名服务暂不可用', last_status) from None

    async def sign_precheck(self, task_id: UUID, *, cookie: str, user_agent: str) -> dict[str, str]:
        direct_attempt = self._direct_attempts.get(task_id)
        values = self._direct_precheck_inputs.get(task_id)
        if direct_attempt is None or values is None:
            raise WorkerApiError('PRECHECK_INPUT_UNAVAILABLE', '预检任务参数不可用', 0)
        from app.precheck_request import build_precheck_request
        url, body = build_precheck_request(values, cookie)
        signature = await self.sign_raw(url.query.decode('ascii'), user_agent, body=body, aid=4272, page_id=6241)
        return {'url': str(url.copy_add_param('a_bogus', signature)), 'body': body.decode('utf-8')}

    async def renew(self, task_id: UUID) -> None:
        direct_attempt = self._direct_attempts.get(task_id)
        if direct_attempt is not None:
            if self.product_client is None:
                raise WorkerApiError("PRODUCT_PRECHECK_UNCONFIGURED", "商品库预检未配置", 0)
            response = await self.product_client.post(f"/api/v1/direct-precheck-worker/{task_id}/renew",
                headers=self._direct_headers(direct_attempt), follow_redirects=False)
            self._raise_for_error(response)
            return
        operations_attempt = self._operations_direct_attempts.get(task_id)
        if operations_attempt is not None:
            if self.operations_direct_client is None or self._operations_direct_origin is None:
                raise WorkerApiError('OPERATIONS_DIRECT_UNCONFIGURED', '运营中心直连未配置', 0)
            response = await self.operations_direct_client.post(
                self._operations_direct_origin + f'/internal/worker/v1/direct/{task_id}/renew',
                headers=self._operations_headers(operations_attempt), follow_redirects=False)
            self._raise_for_error(response)
            return
        response = await self.client.post(
            f"/api/v1/worker/tasks/{task_id}/renew",
        )
        self._raise_for_error(response)

    async def complete(self, task_id: UUID, result: dict[str, Any]) -> None:
        response = await self.client.post(
            f"/api/v1/worker/tasks/{task_id}/complete",
            json={"result": result},
        )
        self._raise_for_error(response)

    async def complete_precheck(
        self, task_id: UUID, *, status: str, result: dict[str, Any] | None,
        error_code: str | None, error_message: str | None,
    ) -> None:
        response = await self.client.post(
            f"/api/v1/worker/tasks/{task_id}/precheck-result",
            json={"status": status, "result": result,
                  "error_code": error_code, "error_message": error_message},
        )
        self._raise_for_error(response)

    async def deliver_product_precheck(
        self, task_id: UUID, *, status: str, result: dict[str, Any] | None,
        error_code: str | None, error_message: str | None,
    ) -> str:
        if self.product_client is None:
            raise WorkerApiError("PRODUCT_DELIVERY_UNCONFIGURED", "商品库回传地址未配置", 0)
        payload = json.dumps({"status": status, "result": result, "error_code": error_code,
                              "error_message": error_message}, ensure_ascii=False,
                             sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        response = await self.product_client.post(
            f"/api/v1/worker-precheck-results/{task_id}", content=payload,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.settings.device_token.get_secret_value()}",
                     "X-Device-ID": str(self.settings.device_id)},
            follow_redirects=False,
        )
        if not response.is_success:
            raise WorkerApiError("PRODUCT_DELIVERY_FAILED", "商品库未接收预检结果", response.status_code)
        try:
            receipt = response.json()
        except ValueError:
            raise WorkerApiError("PRODUCT_DELIVERY_INVALID", "商品库回执无效", 0) from None
        if not isinstance(receipt, dict) or receipt.get("task_id") != str(task_id) or not isinstance(receipt.get("accepted"), bool):
            raise WorkerApiError("PRODUCT_DELIVERY_INVALID", "商品库回执无效", 0)
        return digest

    async def deliver_product_direct(self, task_id: UUID, *, attempt: int, status: str,
                                     result: dict[str, Any] | None, error_code: str | None,
                                     error_message: str | None) -> None:
        if self.product_client is None:
            raise WorkerApiError("PRODUCT_DELIVERY_UNCONFIGURED", "商品库回传地址未配置", 0)
        payload = _selection_terminal_payload(status=status, result=result,
                                               error_code=error_code, error_message=error_message)
        response = await self.product_client.post(f"/api/v1/direct-precheck-worker/{task_id}/result",
            content=payload, headers={**self._direct_headers(attempt), "Content-Type": "application/json"},
            follow_redirects=False)
        self._raise_for_error(response)
        try:
            receipt = response.json()
        except ValueError:
            raise WorkerApiError("PRODUCT_DELIVERY_INVALID", "商品库回执无效", 0) from None
        if not isinstance(receipt, dict) or receipt.get("task_id") != str(task_id) or not isinstance(receipt.get("accepted"), bool):
            raise WorkerApiError("PRODUCT_DELIVERY_INVALID", "商品库回执无效", 0)

    async def deliver_operations_selection(
        self, task_id: UUID, *, status: str, result: dict[str, Any] | None,
        error_code: str | None, error_message: str | None, skill_id: str = 'douyin.compass_selection',
    ) -> str:
        if self.settings.server_url.scheme != 'https':
            raise WorkerApiError('SELECTION_TLS_REQUIRED', '选品回传需要安全连接', 0)
        context_response = await self.client.get(f"/api/v1/worker/tasks/{task_id}/selection-delivery-context")
        self._raise_for_error(context_response)
        try:
            context = context_response.json()
            origin = context['origin']
            parsed = urlsplit(origin)
            if (skill_id not in {'douyin.compass_selection', 'douyin.merchant_products'}
                    or context.get('skill_id', 'douyin.compass_selection') != skill_id
                    or context.get('task_id') != str(task_id) or context.get('device_id') != str(self.settings.device_id)
                    or parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                    or parsed.query or parsed.fragment or parsed.port not in (None, 443)
                    or re.fullmatch(r'(?:/[A-Za-z0-9_-]+)*/?', parsed.path) is None):
                raise ValueError('invalid destination')
        except (ValueError, TypeError, KeyError):
            raise WorkerApiError('SELECTION_DELIVERY_INVALID', '运营中心回传地址无效', 0) from None
        payload = _selection_terminal_payload(status=status, result=result, error_code=error_code,
                                              error_message=error_message)
        digest = hashlib.sha256(payload).hexdigest()
        path = 'selection-results' if skill_id == 'douyin.compass_selection' else 'store-product-results'
        url = origin.rstrip('/') + f'/internal/worker/v1/{path}/{task_id}'
        headers = {'Content-Type': 'application/json',
                   'Authorization': f'Bearer {self.settings.device_token.get_secret_value()}',
                   'X-Device-ID': str(self.settings.device_id)}
        if self.operations_client is not None:
            response = await self.operations_client.post(url, content=payload, headers=headers, follow_redirects=False)
        else:
            async with httpx.AsyncClient(timeout=self.settings.request_timeout_seconds, follow_redirects=False) as client:
                response = await client.post(url, content=payload, headers=headers)
        if not response.is_success:
            raise WorkerApiError('SELECTION_DELIVERY_FAILED', '运营中心未接收选品结果', response.status_code)
        try:
            receipt = response.json()
        except ValueError:
            raise WorkerApiError('SELECTION_DELIVERY_INVALID', '运营中心回执无效', 0) from None
        if (not isinstance(receipt, dict) or receipt.get('task_id') != str(task_id)
                or receipt.get('accepted') is not True or receipt.get('payload_sha256') != digest):
            raise WorkerApiError('SELECTION_DELIVERY_INVALID', '运营中心回执无效', 0)
        return digest

    async def deliver_operations_direct(self, task_id: UUID, *, attempt: int, status: str,
            result: dict[str, Any] | None, error_code: str | None, error_message: str | None) -> None:
        if self.operations_direct_client is None or self._operations_direct_origin is None:
            raise WorkerApiError('OPERATIONS_DIRECT_UNCONFIGURED', '运营中心直连未配置', 0)
        payload = _selection_terminal_payload(status=status, result=result, error_code=error_code,
                                              error_message=error_message)
        digest = hashlib.sha256(payload).hexdigest()
        response = await self.operations_direct_client.post(
            self._operations_direct_origin + f'/internal/worker/v1/direct/{task_id}/result',
            content=payload, headers={**self._operations_headers(attempt), 'Content-Type': 'application/json'},
            follow_redirects=False)
        self._raise_for_error(response)
        try:
            receipt = response.json()
        except ValueError:
            raise WorkerApiError('OPERATIONS_DIRECT_RECEIPT_INVALID', '运营中心回执无效', 0) from None
        if (not isinstance(receipt, dict) or receipt.get('task_id') != str(task_id)
                or receipt.get('accepted') is not True or receipt.get('payload_sha256') != digest):
            raise WorkerApiError('OPERATIONS_DIRECT_RECEIPT_INVALID', '运营中心回执无效', 0)

    async def acknowledge_operations_selection(self, task_id: UUID, *, status: str,
                                               payload_sha256: str, error_code: str | None) -> None:
        safe_code = _selection_ack_code(status, error_code)
        response = await self.client.post(f'/api/v1/worker/tasks/{task_id}/selection-delivered',
                                          json={'status': status, 'payload_sha256': payload_sha256,
                                                'error_code': safe_code})
        self._raise_for_error(response)

    async def mark_operations_selection_pending(
        self, task_id: UUID, *, status: str, result: dict[str, Any] | None,
        error_code: str | None, error_message: str | None,
    ) -> None:
        payload = _selection_terminal_payload(status=status, result=result, error_code=error_code,
                                              error_message=error_message)
        response = await self.client.post(f'/api/v1/worker/tasks/{task_id}/selection-delivery-pending',
            json={'status': status, 'payload_sha256': hashlib.sha256(payload).hexdigest(),
                  'error_code': _selection_ack_code(status, error_code)})
        self._raise_for_error(response)

    async def acknowledge_product_precheck(self, task_id: UUID, *, status: str,
                                           payload_sha256: str, error_code: str | None) -> None:
        safe_code = (error_code if error_code and re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", error_code)
                     else "PRECHECK_FAILED") if status == "failed" else None
        response = await self.client.post(f"/api/v1/worker/tasks/{task_id}/precheck-delivered",
                                          json={"status": status, "payload_sha256": payload_sha256,
                                                "error_code": safe_code})
        self._raise_for_error(response)

    async def report_skill_capabilities(
        self,
        snapshot: SkillCapabilitySnapshot,
    ) -> None:
        response = await self.client.put(
            "/api/v1/worker/skill-capabilities",
            json=snapshot.model_dump(mode="json"),
        )
        self._raise_for_error(response)

    async def fail(
        self,
        task_id: UUID,
        *,
        error_code: str,
        error_message: str,
    ) -> None:
        response = await self.client.post(
            f"/api/v1/worker/tasks/{task_id}/fail",
            json={
                "error_code": error_code,
                "error_message": error_message,
            },
        )
        self._raise_for_error(response)

    async def report_task_events(
        self,
        task_id: UUID,
        events: list[RuntimeEvent],
    ) -> None:
        response = await self.client.post(
            f"/api/v1/worker/tasks/{task_id}/events",
            json={
                "events": [
                    event.model_dump(mode="json", exclude={"task_id"})
                    for event in events
                ],
            },
        )
        self._raise_for_error(response)

    @staticmethod
    def _raise_for_error(response: httpx.Response) -> None:
        if response.is_success:
            return
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        raise WorkerApiError(
            str(payload.get("code", "WORKER_API_ERROR")),
            str(payload.get("message", "Worker API request failed")),
            response.status_code,
        )
