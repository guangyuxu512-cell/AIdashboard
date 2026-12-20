"""Cooperative, idle-only handover for the portable publisher. No business commands."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

from siyu_guard.listing import _identity, _live, _read_snapshot, _link, listing_presence
from siyu_guard.listing_diagnostic import bind_diagnostic_target, diagnostic_target
from siyu_guard.probes import process_presence, _norm
from siyu_guard.software_release import LISTING, EXECUTABLES, verified, version
from siyu_guard.storage import InstanceLock, load_config, write_json

DEFAULT_LISTING = Path("D:/思余软件/聚水潭上架") / EXECUTABLES[LISTING]


def data_folder() -> Path:
    return Path(os.environ["APPDATA"]) / "jushuitan-douyin-publisher"


def selected(root: Path) -> tuple[str, Path]:
    choices = [item for item in load_config(root)["items"] if item.get("kind") == "listing"]
    if not choices:
        return "managed-listing", DEFAULT_LISTING
    if len(choices) != 1:
        raise ValueError("Conflicting publisher items")
    return choices[0]["id"], Path(choices[0]["path"])


def local_meta(root: Path, key: str, exe: Path) -> dict | None:
    old = diagnostic_target(root, key, str(exe))
    if old:
        return {"version": old["appVersion"], "product": LISTING, "exeSha256": old["executableSha256"],
                "appTreeSha256": old["appTreeSha256"], "installTreeSha256": old["installationTreeSha256"]}
    return None


def observe(exe: Path, data: Path) -> tuple[str | None, bool | None, str]:
    if not exe.is_file():
        return None, None, "missing"
    value = _read_snapshot(data / "watchdog-activity.json")
    state, detail, idle = listing_presence(str(exe), data, False)
    if state == "unknown" or not value or not _identity(value, str(exe)):
        return None, None, "unverified"
    if state == "running":
        if detail in ("进程状态未确认", "结果待核查"):
            return None, None, "review"
        reason = "review" if value["uncertain"] else ("busy" if value["activeCount"] else "ready")
        return value["appVersion"], True, reason
    return None, False, "not_running" if idle else "review"


def _wait(test, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.25)
    return False


def _bind(root, key, exe, meta):
    if key == "managed-listing" and exe == DEFAULT_LISTING:
        path = root / "managed-listing.json"
        choice = _read_snapshot(path) or {}
        if choice.get("mode") != "managed" or choice.get("path") != str(exe):
            return False
        write_json(path, {**choice, "installed": True})
    return (bind_diagnostic_target(root, key, str(exe), meta["version"], meta["exeSha256"],
                                 meta["appTreeSha256"], meta["installTreeSha256"])
            and local_meta(root, key, exe)["version"] == meta["version"])


def _checkpoint(data: Path, exe: Path, meta: dict) -> dict | None:
    row = _read_snapshot(data / "watchdog-activity.json")
    if (_identity(row, str(exe)) and row.get("appVersion") == meta["version"]
            and row.get("executableSha256") == meta["exeSha256"] and row.get("appTreeSha256") == meta["appTreeSha256"]
            and row.get("uncertain") is False and type(row.get("activeCount")) is int and not row["activeCount"]):
        return row
    return None


def _retire(exe: Path, data: Path, previous: dict) -> bool:
    row = _checkpoint(data, exe, previous)
    if not row:
        return False
    state, detail, idle = listing_presence(str(exe), data)
    if state == "absent":
        return idle
    if state != "running" or detail != "运行中":
        return False
    # A legacy build is never killed. It can be upgraded after a normal idle exit.
    package = _read_snapshot(exe.parent / "resources/app/package.json")
    if not package or package.get("siyuWatchdogUpdate") != 1:
        return False
    request = {k: row[k] for k in ("version", "processId", "processStartedAt", "executablePath")}
    request.update(nonce=uuid4().hex, expires=int(time.time() * 1000) + 20000, **{"from": previous["version"]})
    write_json(data / "watchdog-update-request.json", request)
    return (_wait(lambda: _read_snapshot(data / "watchdog-update-exit.json") == request
                  and process_presence(str(exe)) == "absent", 25)
            and _checkpoint(data, exe, previous) == row and listing_presence(str(exe), data)[2])


def _rollback(root: Path, journal: dict) -> bool:
    key, exe = selected(root)
    if (key != journal["key"] or str(exe) != journal["path"] or process_presence(str(exe)) != "absent"
            or journal.get("committed")):
        return False
    current = exe.parent
    saved = current.with_name(current.name + ".previous")
    rejected = current.with_name(current.name + ".rejected")
    old = journal["previous"]
    if old and not saved.exists():
        return verified(current, old) and _bind(root, key, exe, old)
    if old and not verified(saved, old):
        return False
    if current.exists():
        if rejected.exists() or not verified(current, journal["next"]):
            return False
        current.rename(rejected)
    if old:
        saved.rename(current)
        return _bind(root, key, exe, old)
    # A rejected first install does not authorize a normal launch.
    return True


def _started(data: Path, exe: Path, job: dict) -> bool:
    value = _read_snapshot(data / "watchdog-activity.json")
    identity = _identity(value, str(exe))
    meta = job["next"]
    return bool(identity and identity[0] == job["pid"] and _live(identity)
                and value.get("appVersion") == meta["version"]
                and value.get("executableSha256") == meta["exeSha256"]
                and value.get("appTreeSha256") == meta["appTreeSha256"])


def recover_switch(root: Path) -> str | None:
    path = root / "listing-switch.json"
    if not path.exists():
        return None
    try:
        with InstanceLock(root, "listing-switch.lock") as allowed:
            if not allowed:
                return "updating"
            job = _read_snapshot(path)
            key, exe = selected(root)
            if not job or job["path"] != str(exe) or job["key"] != key:
                return "review"
            if job.get("committed"):
                if not _started(data_folder(), exe, job) or not verified(exe.parent, job["next"]):
                    return "review"
                result = "current"
            elif _rollback(root, job):
                result = "rolled_back"
            else:
                return "review"
            write_json(root / "listing-last-switch.json", {"state": result, "digest": job["next"]["sha256"]})
            path.unlink()
            return result
    except (KeyError, TypeError, OSError, ValueError):
        return "review"


def switch(root: Path, key: str, exe: Path, staged: Path, meta: dict, authorized) -> str:
    current, data = exe.parent, data_folder()
    saved = current.with_name(current.name + ".previous")
    journal = root / "listing-switch.json"
    if (not exe.is_absolute() or exe.parent.parent == exe.parent or exe.name != EXECUTABLES[LISTING] or any(_link(p) for p in exe.parents)
            or saved.exists() or journal.exists() or not verified(staged, meta)):
        return "review"
    if (_read_snapshot(staged / "resources/app/package.json") or {}).get("siyuWatchdogUpdate") != 1:
        return "unverified"
    with InstanceLock(root, "listing-switch.lock") as acquired:
        if not acquired or selected(root) != (key, exe) or not authorized():
            return "waiting"
        old = local_meta(root, key, exe)
        if old and version(meta["version"]) <= version(old["version"]):
            return "unverified"
        if old:
            if not verified(current, old):
                return "review"
            if not _retire(exe, data, old):
                return "pending_exit"
        elif (exe != DEFAULT_LISTING or current.exists() or (data.exists() and any(data.iterdir()))):
            return "review"
        if (not authorized() or selected(root) != (key, exe) or process_presence(str(exe)) != "absent"
                or (old and (not _checkpoint(data, exe, old) or not verified(current, old)))):
            return "waiting"
        job = {"version": 1, "key": key, "path": str(exe), "previous": old, "next": meta,
               "committed": False, "nonce": uuid4().hex}
        write_json(journal, job)
        try:
            if old:
                current.rename(saved)
            staged.rename(current)
            if not _bind(root, key, exe, meta):
                raise OSError("Activation identity mismatch")
            if not authorized() or process_presence(str(exe)) != "absent":
                raise OSError("Activation canceled")
            process = subprocess.Popen([str(exe), "--watchdog-update=" + job["nonce"]], cwd=current,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
            job["pid"] = process.pid
            def ready():
                marker = _read_snapshot(data / "watchdog-update-ready.json")
                return (marker and marker.get("nonce") == job["nonce"] and marker.get("processId") == process.pid
                        and marker.get("appVersion") == meta["version"]
                        and _norm(marker.get("executablePath", "")) == _norm(str(exe)))
            if not _wait(lambda: ready() or process.poll() is not None, 50) or process.poll() is not None:
                raise OSError("Startup failed")
            marker = _read_snapshot(data / "watchdog-update-ready.json")
            if not authorized() or not ready() or not marker or marker.get("nonce") != job["nonce"]:
                raise OSError("Release withdrawn")
            # After this boundary the app might have accepted real work. Never kill or replay it.
            job["committed"] = True
            write_json(journal, job)
            write_json(data / "watchdog-update-commit.json", marker)
            if not _wait(lambda: _started(data, exe, job), 45):
                return "review"
            write_json(root / "listing-last-switch.json", {"state": "current", "digest": meta["sha256"]})
            journal.unlink()
            return "current"
        except Exception:
            if not _rollback(root, job):
                return "review"
            write_json(root / "listing-last-switch.json", {"state": "rolled_back", "digest": meta["sha256"]})
            journal.unlink()
            return "rolled_back"
