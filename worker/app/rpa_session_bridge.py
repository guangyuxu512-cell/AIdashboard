"""Restricted same-user stdio bridge to the local RPA application.

The remote server cannot choose a program or a local path.  Session values
are returned only in memory and are never written to Worker runtime files.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from typing import AsyncIterator, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from app.shared.subprocesses import windows_no_window_creation_flags


_ERROR_CODE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
_MAX_LINE = 1024 * 1024
_MAX_HELPER_FILES = 20_000
_MAX_HELPER_BYTES = 1024 * 1024 * 1024


class RpaBridgeError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code if _ERROR_CODE.fullmatch(code) else "RPA_BRIDGE_FAILED"
        super().__init__(self.code)


class BridgeDiscovery(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)
    contract_version: Literal[1] = Field(alias="contractVersion")
    installation_id: UUID = Field(alias="installationId")
    app_version: str = Field(alias="appVersion", min_length=1, max_length=64)
    helper_path: str = Field(alias="helperPath", min_length=1, max_length=4096)
    database_path: str = Field(alias="databasePath", min_length=1, max_length=4096)


@dataclass(frozen=True, slots=True)
class TrustedRpaInstallation:
    """Installation root and full helper-tree digest from a trusted release.

    Values come from Worker local configuration / a verified release manifest,
    never the discovery marker or a remote task body.
    """

    installation_root: Path
    helper_tree_sha256: str


@dataclass(frozen=True, slots=True)
class LocalRefreshStatus:
    outcome: Literal['saved', 'manual_required', 'busy', 'retryable']
    observed_at: datetime


def helper_tree_digest(root: Path) -> str:
    """Digest all names and bytes, including PyInstaller onedir dependencies."""
    if not root.is_dir() or root.is_symlink() or not root.is_absolute():
        raise RpaBridgeError("RPA_HELPER_UNTRUSTED")
    files: list[tuple[str, Path, int]] = []
    total = 0
    try:
        for current, directories, filenames in os.walk(root, followlinks=False):
            for name in [*directories, *filenames]:
                path = Path(current) / name
                metadata = path.lstat()
                if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & 0x400:
                    raise ValueError("linked helper path")
                if not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                total += metadata.st_size
                files.append((relative, path, metadata.st_size))
                if len(files) > _MAX_HELPER_FILES or total > _MAX_HELPER_BYTES:
                    raise ValueError("helper tree too large")
        if not files:
            raise ValueError("empty helper tree")
        digest = hashlib.sha256()
        for relative, path, size in sorted(files):
            encoded_name = relative.encode("utf-8")
            digest.update(len(encoded_name).to_bytes(4, "big"))
            digest.update(encoded_name)
            digest.update(size.to_bytes(8, "big"))
            with path.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
        return digest.hexdigest()
    except (OSError, ValueError, UnicodeError):
        raise RpaBridgeError("RPA_HELPER_UNTRUSTED") from None


def verify_discovery(
    info: BridgeDiscovery, data_directory: Path, trust: TrustedRpaInstallation,
) -> None:
    try:
        expected_root = trust.installation_root
        helper = Path(info.helper_path)
        database = Path(info.database_path)
        if (
            not expected_root.is_absolute() or not helper.is_absolute() or not database.is_absolute()
            or any(".." in path.parts for path in (expected_root, helper, database))
            or str(expected_root).startswith(("\\\\", "//"))
            or info.helper_path.startswith(("\\\\", "//"))
            or info.database_path.startswith(("\\\\", "//"))
            or not re.fullmatch(r"[0-9a-f]{64}", trust.helper_tree_sha256)
        ):
            raise ValueError("invalid trusted paths")
        expected_root = expected_root.resolve(strict=True)
        expected_helper = expected_root / "resources" / "listing-worker" / "listing-worker.exe"
        helper_root = expected_helper.parent
        if (
            helper.resolve(strict=True) != expected_helper
            or database.resolve(strict=True) != (data_directory.resolve() / "shop-manager.db")
            or not expected_helper.is_file() or not database.is_file()
            or helper_tree_digest(helper_root) != trust.helper_tree_sha256
        ):
            raise ValueError("untrusted helper")
    except (OSError, ValueError):
        raise RpaBridgeError("RPA_HELPER_UNTRUSTED") from None


class LocalShop(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)
    local_shop_id: str = Field(alias="localShopId", min_length=1, max_length=160)
    platform_shop_id: str | None = Field(alias="platformShopId", default=None, max_length=160)
    shop_name: str = Field(alias="shopName", min_length=1, max_length=200)
    platform: str = Field(min_length=1, max_length=64)
    browser_open: bool | None = Field(alias="browserOpen", default=None)
    session_stored: bool = Field(alias="sessionStored", default=False)
    session_revision: str | None = Field(alias="sessionRevision", default=None, pattern=r"^[0-9a-f]{64}$")
    compass_session_verified: bool | None = Field(alias="compassSessionVerified", default=None, strict=True)
    rpa_helper_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude=True)


class LocalShopInventory(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)
    installation_id: UUID = Field(alias="installationId")
    shops: list[LocalShop] = Field(max_length=500)


def _stored_session_revisions(database_path: str) -> dict[tuple[str, str], str] | None:
    """Identify saved snapshots without decrypting or exporting their contents."""
    revisions: dict[tuple[str, str], str] = {}
    try:
        uri = Path(database_path).resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as connection:
            connection.execute("PRAGMA query_only=ON")
            rows = connection.execute(
                "SELECT local_shop_id, platform_shop_id, captured_at, encrypted_payload "
                "FROM worker_shop_sessions"
            )
            for local_id, platform_id, captured_at, encrypted in rows:
                if not all(isinstance(v, str) and v for v in (local_id, platform_id, captured_at, encrypted)):
                    continue
                revision = hashlib.sha256((captured_at + "\0" + encrypted).encode("utf-8")).hexdigest()
                revisions[(local_id, platform_id)] = revision
    except sqlite3.OperationalError as error:
        # A legacy database with no snapshot table really has no stored
        # snapshots. A locked or unreadable database is a different state.
        if 'no such table: worker_shop_sessions' in str(error).lower():
            return {}
        return None
    except (OSError, sqlite3.Error, UnicodeError, ValueError):
        return None
    return revisions


def _stored_session_identity(database_path: str, local_shop_id: str, platform_shop_id: str) -> tuple[str, str] | None:
    """Read installation and snapshot together without opening a browser."""
    try:
        uri = Path(database_path).resolve(strict=True).as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as connection:
            connection.execute('PRAGMA query_only=ON')
            connection.execute('BEGIN')
            installation = connection.execute(
                "SELECT value FROM app_settings WHERE key='observability.installation_id'"
            ).fetchone()
            row = connection.execute(
                "SELECT w.captured_at,w.encrypted_payload FROM worker_shop_sessions w "
                "JOIN shops s ON s.local_shop_id=w.local_shop_id "
                "WHERE w.local_shop_id=? AND w.platform_shop_id=? AND s.platform='douyin' "
                "AND s.platform_shop_id=w.platform_shop_id AND s.archived_at IS NULL",
                (local_shop_id, platform_shop_id),
            ).fetchone()
            if not installation or not row or not all(isinstance(v, str) and v for v in row):
                return None
            identity = UUID(installation[0])
            if identity.version != 4:
                return None
            revision = hashlib.sha256((row[0] + '\0' + row[1]).encode('utf-8')).hexdigest()
            return str(identity), revision
    except (OSError, sqlite3.Error, UnicodeError, ValueError, TypeError):
        return None


class LocalCookie(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)
    name: str = Field(min_length=1, max_length=512)
    value: SecretStr = Field(repr=False)
    domain: str = Field(min_length=1, max_length=255)
    path: str = Field(min_length=1, max_length=2048)
    secure: bool = False
    http_only: bool = Field(default=False, alias="httpOnly")
    same_site: Literal["Strict", "Lax", "None"] | None = Field(default=None, alias="sameSite")
    expiration_date: float | None = Field(default=None, alias="expirationDate")


class LocalSession(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)
    local_shop_id: str = Field(alias="localShopId", min_length=1, max_length=160)
    platform_shop_id: str = Field(alias="platformShopId", min_length=1, max_length=160)
    platform: Literal["douyin"]
    user_agent: str = Field(alias="userAgent", min_length=1, max_length=2048)
    cookies: list[LocalCookie] = Field(min_length=1, max_length=500, repr=False)


def discover_rpa(data_directory: Path, trust: TrustedRpaInstallation) -> BridgeDiscovery:
    """Read the fixed local discovery file, never a remote-provided path."""
    data_directory = data_directory.resolve()
    marker = data_directory / "worker-session-bridge.json"
    try:
        raw = marker.read_bytes()
        if len(raw) > 16 * 1024:
            raise ValueError("discovery is too large")
        info = BridgeDiscovery.model_validate_json(raw)
        verify_discovery(info, data_directory, trust)
        return info
    except (OSError, ValueError, ValidationError):
        raise RpaBridgeError("RPA_NOT_READY") from None


def default_rpa_data_directory() -> Path:
    value = os.environ.get("APPDATA")
    if not value:
        raise RpaBridgeError("RPA_NOT_READY")
    return Path(value) / "店群自动化软件" / "data"


class RpaLocalBridge:
    def __init__(self, discovery: BridgeDiscovery, data_directory: Path,
                 trust: TrustedRpaInstallation, *, timeout: float = 15) -> None:
        self.discovery = discovery
        self.data_directory = data_directory
        self.trust = trust
        self.timeout = timeout

    @asynccontextmanager
    async def _connection(self, *, product_action: bool = False) -> AsyncIterator["_BridgeProcess"]:
        # Recheck immediately before launch; the marker never chooses an exe.
        await asyncio.to_thread(verify_discovery, self.discovery, self.data_directory, self.trust)
        try:
            environment = dict(os.environ)
            environment.pop("SHOP_FLEET_WORKER_TEST", None)
            environment.pop("SHOP_FLEET_WORKER_TEST_DELAY_MS", None)
            process = await asyncio.create_subprocess_exec(
                self.discovery.helper_path, "--worker-product-stdio" if product_action else "--worker-session-stdio",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=_MAX_LINE, env=environment,
                creationflags=windows_no_window_creation_flags(),
            )
        except OSError:
            raise RpaBridgeError("RPA_NOT_READY") from None
        bridge = _BridgeProcess(process, 90 if product_action else self.timeout)
        try:
            init = await bridge.call({"type": "init", "databasePath": self.discovery.database_path})
            if (
                init.get("contractVersion") != 1
                or str(init.get("installationId")) != str(self.discovery.installation_id)
            ):
                raise RpaBridgeError("RPA_IDENTITY_MISMATCH")
            yield bridge
        finally:
            await bridge.close()

    async def merchant_product_action(self, command: dict) -> dict:
        # 写操作走单独的一次性业务入口，不能使用读取失败后的自动重试。
        async with self._connection(product_action=True) as controller:
            return await controller.call(command)

    async def list_shops(self) -> LocalShopInventory:
        async with self._connection() as bridge:
            for attempt in range(3):
                raw = await bridge.call({"type": "list_stored_shops"})
                try:
                    inventory = LocalShopInventory.model_validate(raw)
                except ValidationError:
                    raise RpaBridgeError("RPA_BRIDGE_RESPONSE_INVALID") from None
                if inventory.installation_id != self.discovery.installation_id:
                    raise RpaBridgeError("RPA_IDENTITY_MISMATCH")
                if len({shop.local_shop_id for shop in inventory.shops}) != len(inventory.shops):
                    raise RpaBridgeError("RPA_BRIDGE_RESPONSE_INVALID")
                revisions = await asyncio.to_thread(_stored_session_revisions, self.discovery.database_path)
                verified = {}
                mapping_changed = False
                if revisions is not None:
                    for shop in inventory.shops:
                        key = (shop.local_shop_id, shop.platform_shop_id)
                        if not shop.session_stored or not shop.platform_shop_id or key not in revisions:
                            continue
                        try:
                            status = await bridge.call({"type": "compass_status", "localShopId": shop.local_shop_id,
                                                        "expectedPlatformShopId": shop.platform_shop_id})
                            if set(status) == {"verified"} and type(status["verified"]) is bool:
                                verified[key] = status["verified"]
                        except RpaBridgeError as error:
                            if error.code == "INVALID_REQUEST":
                                break  # Older RPA helpers remain usable for merchant prechecks.
                            if error.code == "RPA_SHOP_IDENTITY_MISMATCH":
                                mapping_changed = True
                                break
                try:
                    final_inventory = LocalShopInventory.model_validate(await bridge.call({"type": "list_stored_shops"}))
                except ValidationError:
                    raise RpaBridgeError("RPA_BRIDGE_RESPONSE_INVALID") from None
                if final_inventory.installation_id != self.discovery.installation_id:
                    raise RpaBridgeError("RPA_IDENTITY_MISMATCH")
                latest = await asyncio.to_thread(_stored_session_revisions, self.discovery.database_path)
                def identities(value):
                    return {(s.local_shop_id, s.platform_shop_id, s.platform, s.session_stored) for s in value.shops}
                stable = (not mapping_changed and revisions is not None and latest is not None
                          and len({shop.local_shop_id for shop in final_inventory.shops}) == len(final_inventory.shops)
                          and identities(inventory) == identities(final_inventory))
                if stable:
                    for shop in inventory.shops:
                        if not shop.platform_shop_id:
                            continue
                        key = (shop.local_shop_id, shop.platform_shop_id)
                        before, after = revisions.get(key), latest.get(key)
                        if before != after or (shop.session_stored != (before is not None)):
                            stable = False
                            break
                if stable:
                    shops = []
                    for shop in inventory.shops:
                        key = (shop.local_shop_id, shop.platform_shop_id)
                        revision = revisions.get(key)
                        shops.append(shop.model_copy(update={"session_revision": revision,
                            "compass_session_verified": verified.get(key) if revision else None,
                            "rpa_helper_digest": self.trust.helper_tree_sha256}))
                    return inventory.model_copy(update={"shops": shops})
                if attempt < 2:
                    await asyncio.sleep(0.15)
            raise RpaBridgeError("RPA_INVENTORY_UNAVAILABLE")

    async def read_session(self, local_shop_id: str, platform_shop_id: str) -> LocalSession:
        async with self._connection() as bridge:
            raw = await bridge.call({"type": "read_stored_session", "localShopId": local_shop_id,
                                     "expectedPlatformShopId": platform_shop_id})
            try:
                session = LocalSession.model_validate(raw)
            except ValidationError:
                raise RpaBridgeError("RPA_BRIDGE_RESPONSE_INVALID") from None
            if session.local_shop_id != local_shop_id or session.platform_shop_id != platform_shop_id:
                raise RpaBridgeError("RPA_SHOP_IDENTITY_MISMATCH")
            for cookie in session.cookies:
                if cookie.domain.lstrip(".").lower() not in {"jinritemai.com", "fxg.jinritemai.com", "compass.jinritemai.com"}:
                    raise RpaBridgeError("RPA_BRIDGE_RESPONSE_INVALID")
                if not cookie.path.startswith("/"):
                    raise RpaBridgeError("RPA_BRIDGE_RESPONSE_INVALID")
            return session

    async def request_session_refresh(self, local_shop_id: str, platform_shop_id: str, session_revision: str,
                                      require_compass: bool) -> bool:
        async with self._connection() as bridge:
            result = await bridge.call({"type": "request_session_refresh", "localShopId": local_shop_id,
                                        "expectedPlatformShopId": platform_shop_id, "sessionRevision": session_revision,
                                        "requireCompass": require_compass})
            return result == {"requested": True}

    async def session_refresh_status(self, local_shop_id: str, platform_shop_id: str,
                                     session_revision: str) -> LocalRefreshStatus | None:
        async with self._connection() as bridge:
            result = await bridge.call({"type": "session_refresh_status", "localShopId": local_shop_id,
                                        "expectedPlatformShopId": platform_shop_id, "sessionRevision": session_revision})
            if result == {"outcome": None, "observedAt": None}:
                return None
            try:
                if set(result) != {"outcome", "observedAt"} or result["outcome"] not in (
                        "saved", "manual_required", "busy", "retryable"):
                    raise ValueError
                observed = datetime.fromisoformat(result["observedAt"].replace("Z", "+00:00"))
                if observed.tzinfo is None:
                    raise ValueError
                return LocalRefreshStatus(result["outcome"], observed)
            except (KeyError, ValueError, TypeError, AttributeError):
                raise RpaBridgeError("RPA_BRIDGE_RESPONSE_INVALID") from None


class RpaAutoBridge:
    """Re-read same-user discovery so opening RPA later needs no Worker restart."""
    def __init__(self, data_directory: Path, trusted_digests) -> None:
        self.data_directory = data_directory
        self.trusted_digests = trusted_digests
        self._cached_marker: bytes | None = None
        self._cached_bridge: RpaLocalBridge | None = None

    def _bridge(self) -> RpaLocalBridge:
        try:
            raw = (self.data_directory / "worker-session-bridge.json").read_bytes()
            if len(raw) > 16 * 1024:
                raise ValueError("marker too large")
            allowed = self.trusted_digests()
            if (raw == self._cached_marker and self._cached_bridge is not None
                    and self._cached_bridge.trust.helper_tree_sha256 in allowed):
                return self._cached_bridge
            info = BridgeDiscovery.model_validate_json(raw)
            helper = Path(info.helper_path)
            if (not helper.is_absolute() or info.helper_path.startswith(("\\\\", "//"))
                    or ".." in helper.parts or tuple(part.lower() for part in helper.parts[-3:])
                    != ("resources", "listing-worker", "listing-worker.exe")):
                raise ValueError("invalid helper location")
            root = helper.parents[2].resolve(strict=True)
            if not (root / "店群自动化软件.exe").is_file():
                raise ValueError("RPA installation missing")
            digest = helper_tree_digest(root / "resources/listing-worker")
            if digest not in allowed:
                raise ValueError("unapproved helper release")
            trust = TrustedRpaInstallation(root, digest)
            verify_discovery(info, self.data_directory, trust)
            bridge = RpaLocalBridge(info, self.data_directory, trust)
            self._cached_marker, self._cached_bridge = raw, bridge
            return bridge
        except RpaBridgeError:
            raise
        except (OSError, ValueError, ValidationError, IndexError):
            raise RpaBridgeError("RPA_HELPER_UNTRUSTED") from None

    async def list_shops(self) -> LocalShopInventory:
        return await self._read_only('list_shops')

    async def read_session(self, local_shop_id: str, platform_shop_id: str) -> LocalSession:
        return await self._read_only('read_session', local_shop_id, platform_shop_id)

    async def merchant_product_action(self, command: dict) -> dict:
        try:
            bridge = await asyncio.to_thread(self._bridge)
        except RpaBridgeError:
            return {'not_submitted': 'PRODUCT_ACTION_UNAVAILABLE'}
        return await bridge.merchant_product_action(command)

    async def _read_only(self, method: str, *args):
        for attempt in range(2):
            bridge = await asyncio.to_thread(self._bridge)
            try:
                return await getattr(bridge, method)(*args)
            except RpaBridgeError as error:
                if error.code != 'RPA_HELPER_UNTRUSTED' or attempt:
                    raise
                # A trusted installation may have been updated in place.
                # Re-discover once; _connection still hashes before launch.
                self._cached_marker = self._cached_bridge = None

    async def request_session_refresh(self, local_shop_id: str, platform_shop_id: str, session_revision: str,
                                      require_compass: bool, *, expected_installation_id: str | None = None) -> bool:
        bridge = await asyncio.to_thread(self._bridge)
        if expected_installation_id is not None and str(bridge.discovery.installation_id) != expected_installation_id:
            raise RpaBridgeError('RPA_IDENTITY_MISMATCH')
        try:
            return await bridge.request_session_refresh(local_shop_id, platform_shop_id, session_revision, require_compass)
        except RpaBridgeError as error:
            if error.code == 'RPA_HELPER_UNTRUSTED':
                self._cached_marker = self._cached_bridge = None
            raise  # Never repeat a potentially accepted launch here.

    async def session_refresh_status(self, local_shop_id: str, platform_shop_id: str,
                                     session_revision: str) -> LocalRefreshStatus | None:
        return await self._read_only('session_refresh_status', local_shop_id, platform_shop_id, session_revision)

    async def session_revision(self, local_shop_id: str, platform_shop_id: str) -> str | None:
        """Read the saved snapshot identity without decrypting or exporting it."""
        revisions = await asyncio.to_thread(
            _stored_session_revisions, str(self.data_directory / "shop-manager.db"),
        )
        return revisions.get((local_shop_id, platform_shop_id)) if revisions is not None else None

    async def session_identity(self, local_shop_id: str, platform_shop_id: str) -> tuple[str, str] | None:
        return await asyncio.to_thread(_stored_session_identity,
                                       str(self.data_directory / 'shop-manager.db'), local_shop_id, platform_shop_id)


class _BridgeProcess:
    def __init__(self, process: asyncio.subprocess.Process, timeout: float) -> None:
        self.process = process
        self.timeout = timeout

    async def call(self, data: dict) -> dict:
        assert self.process.stdin is not None and self.process.stdout is not None
        encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        phase = {"init": "INIT", "list_shops": "LIST", "list_stored_shops": "LIST",
                 "read_session": "SESSION", "read_stored_session": "SESSION"}.get(data.get("type"), "COMMAND")
        try:
            self.process.stdin.write(encoded)
            await asyncio.wait_for(self.process.stdin.drain(), self.timeout)
            line = await asyncio.wait_for(self.process.stdout.readline(), self.timeout)
            if not line:
                cause = "EXITED" if self.process.returncode is not None else "EOF"
                raise RpaBridgeError(f"RPA_BRIDGE_{phase}_{cause}")
            if len(line) > _MAX_LINE:
                raise ValueError("invalid bridge response")
            body = json.loads(line)
            if not isinstance(body, dict):
                raise ValueError("invalid bridge response")
            if body.get("ok") is False:
                raise RpaBridgeError(str(body.get("errorCode") or "RPA_BRIDGE_FAILED"))
            if body.get("ok") is not True or not isinstance(body.get("result"), dict):
                raise ValueError("invalid bridge response")
            return body["result"]
        except RpaBridgeError:
            raise
        except asyncio.TimeoutError:
            raise RpaBridgeError(f"RPA_BRIDGE_{phase}_TIMEOUT") from None
        except OSError:
            raise RpaBridgeError(f"RPA_BRIDGE_{phase}_IO") from None
        except (ValueError, TypeError):
            raise RpaBridgeError(f"RPA_BRIDGE_{phase}_INVALID") from None

    async def close(self) -> None:
        if self.process.stdin is not None:
            self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), 2)
        except asyncio.TimeoutError:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 2)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()
