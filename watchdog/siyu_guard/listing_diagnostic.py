"""Opt-in, verified diagnostic launch; never clears listing task evidence."""
from __future__ import annotations

from pathlib import Path
import re
import stat

import psutil

from siyu_guard.listing import (_SHA256, _VERSION, _identity, _live, _read_snapshot,
                                verified_listing_installation)
from siyu_guard.probes import _norm, process_presence
from siyu_guard.storage import InstanceLock, guard_config as load_config, write_json

DIAGNOSTIC_ARGUMENT = "--watchdog-diagnostic"
DIAGNOSTIC_MODE = "diagnostic-v1"
_ITEM_ID = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")


def diagnostic_target(guard_root: Path, item_id: str, executable: str) -> dict | None:
    """Read an explicitly provisioned release identity; never trust an app checkpoint as authority."""
    config = _read_snapshot(guard_root / "listing-diagnostic-targets.json")
    if (not isinstance(config, dict) or type(config.get("version")) is not int or config["version"] != 1
            or not isinstance(config.get("targets"), dict) or len(config["targets"]) > 100):
        return None
    target = config["targets"].get(item_id)
    if not isinstance(target, dict) or set(target) != {
            "mode", "executablePath", "appVersion", "executableSha256", "appTreeSha256", "installationTreeSha256"}:
        return None
    path, version, digest, tree, installation = (target.get(key) for key in
        ("executablePath", "appVersion", "executableSha256", "appTreeSha256", "installationTreeSha256"))
    if (target.get("mode") != DIAGNOSTIC_MODE or not isinstance(path, str)
            or not Path(path).is_absolute() or not Path(executable).is_absolute() or _norm(path) != _norm(executable)
            or not isinstance(version, str) or not _VERSION.fullmatch(version)
            or not isinstance(digest, str) or not _SHA256.fullmatch(digest)
            or not isinstance(tree, str) or not _SHA256.fullmatch(tree)
            or not isinstance(installation, str) or not _SHA256.fullmatch(installation)):
        return None
    return target


def bind_diagnostic_target(guard_root: Path, item_id: str, executable: str,
                           version: str, digest: str, tree_digest: str, installation_digest: str) -> bool:
    """Pin externally verified release hashes for one already configured listing item."""
    if not isinstance(item_id, str) or not _ITEM_ID.fullmatch(item_id):
        return False
    try:
        config = load_config(guard_root)
        matches = [item for item in config["items"] if isinstance(item, dict) and item.get("id") == item_id]
        if (len(matches) != 1 or matches[0].get("kind") != "listing" or matches[0].get("enabled") is not True
                or not isinstance(matches[0].get("path"), str) or not Path(executable).is_absolute()
                or _norm(matches[0]["path"]) != _norm(executable)
                or not verified_listing_installation(executable, version, digest, tree_digest, diagnostic=True,
                                                     installation_tree_digest=installation_digest)):
            return False
        with InstanceLock(guard_root, "listing-diagnostic-targets.lock") as acquired:
            if not acquired:
                return False
            path = guard_root / "listing-diagnostic-targets.json"
            try:
                existing = path.lstat()
            except FileNotFoundError:
                existing = None
            if existing is not None and (not stat.S_ISREG(existing.st_mode) or path.is_symlink()):
                return False
            previous = _read_snapshot(path) if existing is not None else {"version": 1, "targets": {}}
            if (not isinstance(previous, dict) or type(previous.get("version")) is not int
                    or previous["version"] != 1 or not isinstance(previous.get("targets"), dict)
                    or len(previous["targets"]) > 100):
                return False
            targets = dict(previous["targets"])
            if item_id not in targets and len(targets) >= 100:
                return False
            targets[item_id] = {"mode": DIAGNOSTIC_MODE, "executablePath": executable,
                                "appVersion": version, "executableSha256": digest, "appTreeSha256": tree_digest,
                                "installationTreeSha256": installation_digest}
            write_json(path, {"version": 1, "targets": targets})
        return True
    except (OSError, ValueError, TypeError):
        return False


def _diagnostic_live(identity: tuple[int, float, str]) -> bool | None:
    """A PID alone is insufficient: require the actual main process and fixed argument."""
    pid, started, executable = identity
    try:
        process = psutil.Process(pid)
        if _norm(process.exe()) != _norm(executable) or abs(process.create_time() - started) >= 3:
            return False
        args = process.cmdline()
        if (not args or any(arg.startswith("--type=") for arg in args[1:])
                or args[1:].count(DIAGNOSTIC_ARGUMENT) != 1):
            return None
        return True
    except psutil.NoSuchProcess:
        return False
    except (psutil.AccessDenied, psutil.ZombieProcess, OSError, ValueError):
        return None


def diagnostic_presence(executable: str, root: Path, target: dict, *, verify_integrity: bool = True) -> tuple[str, str, bool]:
    """A separate process may inspect status, but must never resume business work."""
    activity = _read_snapshot(root / "watchdog-activity.json")
    previous_path = activity.get("executablePath") if activity else None
    previous = _identity(activity, previous_path) if isinstance(previous_path, str) else None
    if (previous is None or not isinstance(activity, dict)
            or type(activity.get("activeCount")) is not int or activity["activeCount"] < 0
            or type(activity.get("uncertain")) is not bool
            or Path(previous_path).name.lower() != Path(executable).name.lower()):
        return "unknown", "任务状态未确认", False

    previous_live = _live(previous)
    marker_path = root / "watchdog-diagnostic.json"
    try:
        marker_stat = marker_path.lstat()
    except FileNotFoundError:
        marker_stat = None
    except OSError:
        return "unknown", "诊断状态未确认", False
    if marker_stat is not None:
        if not stat.S_ISREG(marker_stat.st_mode) or marker_path.is_symlink():
            return "unknown", "诊断状态未确认", False
        marker = _read_snapshot(marker_path)
        marker_executable = marker.get("executablePath") if isinstance(marker, dict) else None
        identity = _identity(marker, marker_executable) if isinstance(marker_executable, str) else None
        version = marker.get("appVersion") if isinstance(marker, dict) else None
        digest = marker.get("executableSha256") if isinstance(marker, dict) else None
        tree = marker.get("appTreeSha256") if isinstance(marker, dict) else None
        if (identity is None or marker.get("mode") != "diagnostic"
                or Path(marker_executable).name.lower() != Path(executable).name.lower()
                or not isinstance(version, str) or not _VERSION.fullmatch(version)
                or not isinstance(digest, str) or not _SHA256.fullmatch(digest)
                or not isinstance(tree, str) or not _SHA256.fullmatch(tree)):
            return "unknown", "诊断状态未确认", False
        live = _diagnostic_live(identity)
        if live is True:
            if (previous_live is not False or _norm(marker_executable) != _norm(executable)
                    or any(marker.get(key) != target[key] for key in
                           ("appVersion", "executableSha256", "appTreeSha256"))):
                return "unknown", "进程状态未确认", False
            if verify_integrity and not verified_listing_installation(
                    executable, target["appVersion"], target["executableSha256"], target["appTreeSha256"],
                    diagnostic=True, installation_tree_digest=target["installationTreeSha256"]):
                return "unknown", "版本待核查", False
            return "running", "诊断运行中 · 待核查", False
        if live is None:
            return "unknown", "诊断状态未确认", False

    if previous_live is not False or process_presence(executable) != "absent":
        return "unknown", "进程状态未确认", False
    if verify_integrity and not verified_listing_installation(
            executable, target["appVersion"], target["executableSha256"], target["appTreeSha256"],
            diagnostic=True, installation_tree_digest=target["installationTreeSha256"]):
        return "unknown", "版本待核查", False
    return "absent", "任务状态待核查", True
