"""Authenticate existing device identities without persisting their credentials."""
from __future__ import annotations

import asyncio
import hashlib
import time
from uuid import UUID
from urllib.parse import urlsplit

import httpx


class IdentityUnavailable(Exception):
    pass


class DeviceAuthorizer:
    def __init__(self, origin: str, *, transport=None, cache_seconds: float = 30) -> None:
        self._origin = origin.rstrip("/")
        try:
            parsed = urlsplit(self._origin)
            self.configured = (not parsed.username and not parsed.password and not parsed.query and not parsed.fragment
                               and not parsed.path and bool(parsed.hostname)
                               and (parsed.scheme == 'https' or
                                    (parsed.scheme == 'http' and parsed.hostname in {'127.0.0.1', '::1', 'localhost'})))
        except ValueError:
            self.configured = False
        self._client = httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False, transport=transport)
        self._ttl = cache_seconds
        self._cache: dict[tuple[str, str], float] = {}
        self._locks = [asyncio.Lock() for _ in range(64)]

    async def close(self) -> None:
        await self._client.aclose()

    async def authorize(self, device_id: UUID, token: str) -> bool:
        if not self.configured:
            raise IdentityUnavailable()
        key = (str(device_id), hashlib.sha256(token.encode("utf-8")).hexdigest())
        now = time.monotonic()
        if self._cache.get(key, 0) > now:
            return True
        async with self._locks[int(key[1][:8], 16) % len(self._locks)]:
            now = time.monotonic()
            if self._cache.get(key, 0) > now:
                return True
            try:
                response = await self._client.get(
                    self._origin + "/api/v1/worker/provisioning",
                    headers={"Authorization": "Bearer " + token, "Cache-Control": "no-store"},
                )
                if response.status_code in (401, 403, 404):
                    return False
                if response.status_code != 200 or 'no-store' not in response.headers.get('cache-control', '').lower():
                    raise IdentityUnavailable()
                data = response.json()
                valid = (isinstance(data, dict) and data.get("device_id") == str(device_id)
                         and data.get("device_enabled") is True)
            except (httpx.HTTPError, ValueError, TypeError):
                raise IdentityUnavailable() from None
            if valid:
                if len(self._cache) >= 4096:
                    self._cache = {k: expiry for k, expiry in self._cache.items() if expiry > now}
                    if len(self._cache) >= 4096:
                        self._cache.clear()
                self._cache[key] = now + self._ttl
            return valid
