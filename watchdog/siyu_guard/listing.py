"""Read the listing application's local, non-sensitive watchdog checkpoints."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import psutil

from siyu_guard.probes import _norm, process_presence

_SHA256 = re.compile(r"[a-f0-9]{64}\Z")
_PROFILE = re.compile(r"[a-f0-9]{32}\Z")
_VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\Z")
_STATES = {"valid", "expired", "needs_verification", "unknown"}
_MAX_SNAPSHOT_BYTES = 1024 * 1024
_MAX_APP_FILES = 10000


def _link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def application_tree_digest(root: Path, *, control_file: str | None = None) -> str | None:
    """Hash every installation file, with the same canonical form as the app."""
    try:
        if _link(root) or not root.is_dir():
            return None
        files: list[tuple[bytes, Path]] = []
        def fail(error):
            raise error
        for current, directories, names in os.walk(root, followlinks=False, onerror=fail):
            directory = Path(current)
            if any(_link(directory / name) for name in directories):
                return None
            for name in names:
                path = directory / name
                relative = path.relative_to(root).as_posix()
                if (_link(path) or not path.is_file() or not relative
                        or any(ord(char) < 32 or ord(char) == 127 for char in relative)):
                    return None
                if relative == control_file:
                    continue
                files.append((relative.encode("utf-8"), path))
                if len(files) > _MAX_APP_FILES:
                    return None
        if not files:
            return None
        result = hashlib.sha256()
        for relative, path in sorted(files, key=lambda item: item[0]):
            with path.open("rb") as stream:
                before = os.fstat(stream.fileno())
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                after = os.fstat(stream.fileno())
            current = path.stat()
            if ((before.st_size, before.st_mtime_ns, before.st_ino) !=
                    (after.st_size, after.st_mtime_ns, after.st_ino) or
                    (after.st_size, after.st_mtime_ns, after.st_ino) !=
                    (current.st_size, current.st_mtime_ns, current.st_ino)):
                return None
            result.update(relative + b"\0" + digest.encode("ascii") + b"\n")
        return result.hexdigest()
    except (OSError, ValueError, UnicodeError):
        return None


def _snapshot_bytes(path: Path) -> bytes | None:
    try:
        if path.is_symlink() or path.stat().st_size > _MAX_SNAPSHOT_BYTES:
            return None
        with path.open("rb") as stream:
            raw = stream.read(_MAX_SNAPSHOT_BYTES + 1)
        return raw if len(raw) <= _MAX_SNAPSHOT_BYTES else None
    except OSError:
        return None


def _read_snapshot(path: Path) -> dict | None:
    raw = _snapshot_bytes(path)
    if not raw:
        return None
    try:
        value = json.loads(raw.decode("utf-8"))
        return value if isinstance(value, dict) else None
    except ValueError:
        return None


def _identity(value: dict | None, executable: str) -> tuple[int, float, str] | None:
    if not isinstance(value, dict):
        return None
    pid, started, actual = (value.get(key) for key in ("processId", "processStartedAt", "executablePath"))
    if (type(value.get("version")) is not int or value["version"] != 1 or type(pid) is not int or pid <= 0
            or type(started) not in (int, float) or not math.isfinite(started) or started <= 0
            or not isinstance(actual, str) or not Path(actual).is_absolute() or not Path(executable).is_absolute()
            or _norm(actual) != _norm(executable)):
        return None
    return pid, started, actual


def _live(identity: tuple[int, float, str]) -> bool | None:
    pid, started, actual = identity
    try:
        process = psutil.Process(pid)
        if _norm(process.exe()) != _norm(actual) or abs(process.create_time() - started) >= 3:
            return False
        args = process.cmdline()
        if not args or any(arg.startswith("--type=") for arg in args[1:]):
            return None
        return True
    except psutil.NoSuchProcess:
        return False
    except (psutil.AccessDenied, psutil.ZombieProcess, OSError, ValueError):
        return None


def _snapshot_matches_live_process(root: Path, identity: tuple[int, float, str], expected: dict,
                                   name: str = "watchdog-activity.json") -> bool:
    """A recycled PID must not make an older checkpoint look current."""
    path = root / name
    try:
        before = path.stat()
        current = _read_snapshot(path)
        after = path.stat()
        if (current != expected or
                (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
            return False
        created = psutil.Process(identity[0]).create_time()
        if (not math.isfinite(created) or not 0 <= before.st_mtime <= time.time()
                or before.st_mtime < created or _live(identity) is not True):
            return False
        return psutil.Process(identity[0]).create_time() == created
    except (psutil.Error, OSError, ValueError):
        return False


def verified_listing_installation(executable: str, version: str, digest: str, tree_digest: str, *,
                                  diagnostic: bool = False, installation_tree_digest: str = "") -> bool:
    """Check the configured release, not the executable's self-reported version."""
    if (not isinstance(version, str) or not _VERSION.fullmatch(version)
            or not isinstance(digest, str) or not _SHA256.fullmatch(digest)
            or not isinstance(tree_digest, str) or not _SHA256.fullmatch(tree_digest)
            or (diagnostic and (not isinstance(installation_tree_digest, str)
                                or not _SHA256.fullmatch(installation_tree_digest)))):
        return False
    try:
        program = Path(executable)
        if not program.is_absolute() or _link(program) or not program.is_file() or program.suffix.lower() != ".exe":
            return False
        with program.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                return False
        resources = program.parent / "resources"
        if _link(resources):
            return False
        app_root = resources / "app"
        package = _read_snapshot(app_root / "package.json")
        return bool(package and package.get("name") == "jushuitan-douyin-publisher"
                    and package.get("version") == version and package.get("main") == "dist/main.cjs"
                    and (not diagnostic or (type(package.get("siyuWatchdogDiagnostic")) is int
                                            and package["siyuWatchdogDiagnostic"] == 1))
                    and application_tree_digest(app_root) == tree_digest
                    and (not diagnostic or application_tree_digest(program.parent) == installation_tree_digest))
    except (OSError, ValueError):
        return False


def listing_presence(executable: str, root: Path, verify_integrity: bool = True) -> tuple[str, str, bool]:
    """An exited app is restartable only when its durable idle record is trustworthy."""
    value = _read_snapshot(root / "watchdog-activity.json")
    identity = _identity(value, executable)
    if identity is None or value is None:
        return "unknown", "任务状态未确认", False
    active, uncertain = value.get("activeCount"), value.get("uncertain")
    version, digest, tree_digest = (value.get(key) for key in ("appVersion", "executableSha256", "appTreeSha256"))
    if (type(active) is not int or active < 0 or type(uncertain) is not bool
            or not isinstance(version, str) or not _VERSION.fullmatch(version)
            or not isinstance(digest, str) or not _SHA256.fullmatch(digest)
            or not isinstance(tree_digest, str) or not _SHA256.fullmatch(tree_digest)):
        return "unknown", "任务状态未确认", False
    running = _live(identity)
    if running is True:
        if not _snapshot_matches_live_process(root, identity, value):
            return "running", "结果待核查" if uncertain else "进程状态未确认", False
        if uncertain:
            return "running", "工作中 · 结果待核查" if active else "运行中 · 结果待核查", False
        return "running", "工作中" if active else "运行中", False
    if running is None or process_presence(executable) != "absent":
        return "unknown", "进程状态未确认", False
    if active or uncertain:
        return "absent", "任务状态待核查", False
    program = Path(executable)
    if _link(program) or not program.is_file() or program.suffix.lower() != ".exe":
        return "absent", "版本待核查", False
    if verify_integrity and not verified_listing_installation(executable, version, digest, tree_digest):
        return "absent", "版本待核查", False
    return "absent", "已退出", True


def listing_windows(executable: str, root: Path, owner: str, *, now: datetime | None = None,
                    allow_historical: bool = False) -> list[dict]:
    """Project each window independently, without transmitting local process details."""
    snapshot = _read_snapshot(root / "watchdog-windows.json")
    activity = _read_snapshot(root / "watchdog-activity.json")
    identity = _identity(snapshot, executable)
    activity_identity = _identity(activity, executable)
    windows = snapshot.get("windows") if snapshot else None
    historical = False
    if identity is None and allow_historical and isinstance(activity, dict):
        previous = activity.get("executablePath")
        if isinstance(previous, str) and Path(previous).name.lower() == Path(executable).name.lower():
            identity = _identity(snapshot, previous)
            activity_identity = _identity(activity, previous)
            historical = identity is not None and identity == activity_identity
            if not historical:
                identity = None
    if identity is None or not isinstance(windows, list) or len(windows) > 5000:
        return []
    live = (not historical and identity == activity_identity and _live(identity) is True
            and _snapshot_matches_live_process(root, identity, activity)
            and _snapshot_matches_live_process(root, identity, snapshot, "watchdog-windows.json"))
    current = now or datetime.now(timezone.utc)
    result: dict[str, dict] = {}
    for entry in windows:
        if not isinstance(entry, dict):
            continue
        profile, name, state = (entry.get(key) for key in ("profileId", "name", "status"))
        if (not isinstance(profile, str) or not _PROFILE.fullmatch(profile)
                or not isinstance(name, str) or not name.strip() or len(name.strip()) > 100
                or any(ord(char) < 32 or ord(char) == 127 for char in name)):
            continue
        item_id = "listing-window-" + hashlib.sha256((owner + "\0" + profile).encode("utf-8")).hexdigest()
        observed = None
        age = None
        try:
            raw = entry.get("observedAt")
            observed = datetime.fromisoformat(raw.replace("Z", "+00:00")) if isinstance(raw, str) else None
            if observed is not None and observed.utcoffset() is None:
                observed = None
            if observed is not None:
                age = (current - observed).total_seconds()
        except (ValueError, OverflowError):
            observed = None
        if not isinstance(state, str) or state not in _STATES or not live or age is None or not -30 <= age <= 300:
            state = "unknown"
        item = {"id": item_id, "name": name.strip(), "kind": "listing_window", "state": state}
        if observed is not None:
            item["observed_at"] = observed.isoformat()
        if item_id in result:
            item["state"] = "unknown"
        result[item_id] = item
    return list(result.values())
