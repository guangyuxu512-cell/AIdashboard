"""Cooperative, idle-only handover for the portable publisher. No business commands."""
from __future__ import annotations

import hashlib
import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

from siyu_guard.listing import _identity, _live, _read_snapshot, _link, _snapshot_bytes, listing_presence
from siyu_guard.listing_diagnostic import bind_diagnostic_target, diagnostic_target
from siyu_guard.probes import _norm, process_presence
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


def _checkpoint(data: Path, exe: Path, meta: dict, *, review: bool = False) -> dict | None:
    row = _read_snapshot(data / "watchdog-activity.json")
    if (_identity(row, str(exe)) and row.get("appVersion") == meta["version"]
            and row.get("executableSha256") == meta["exeSha256"] and row.get("appTreeSha256") == meta["appTreeSha256"]
            and row.get("uncertain") is review and type(row.get("activeCount")) is int and not row["activeCount"]):
        return row
    return None


def supports_update(folder: Path, review: bool) -> bool:
    package = _read_snapshot(folder / "resources/app/package.json") or {}
    flags = ["siyuWatchdogUpdate"]
    if review:
        flags.append("siyuWatchdogReviewUpdate")
    return all(type(package.get(k)) is int and package[k] == 1 for k in flags)


def review_candidate(exe: Path, data: Path, previous: dict, running: bool | None) -> bool:
    # This allows inspecting a signed candidate only. A historical activity bit
    # can never establish that starting the ordinary application is safe.
    return bool(_checkpoint(data, exe, previous, review=True)
                and (running is False or (running is True and supports_update(exe.parent, True))))


def _retire(exe: Path, data: Path, previous: dict, *, review: bool = False) -> bool:
    row = _checkpoint(data, exe, previous, review=review)
    if not row:
        return False
    state, detail, idle = listing_presence(str(exe), data)
    if state == "absent":
        return (idle or review) and _checkpoint(data, exe, previous, review=review) == row
    if state != "running" or detail != ("运行中 · 结果待核查" if review else "运行中"):
        return False
    # A legacy build is never killed. It can be upgraded after a normal idle exit.
    if not supports_update(exe.parent, review):
        return False
    request = {k: row[k] for k in ("version", "processId", "processStartedAt", "executablePath")}
    request.update(nonce=uuid4().hex, expires=int(time.time() * 1000) + 20000, **{"from": previous["version"]})
    if review:
        request["review"] = True
    write_json(data / "watchdog-update-request.json", request)
    return (_wait(lambda: _read_snapshot(data / "watchdog-update-exit.json") == request
                  and process_presence(str(exe)) == "absent", 25)
            and _checkpoint(data, exe, previous, review=review) == row
            and (review or listing_presence(str(exe), data)[2]))


def _activity_digest(data: Path) -> str | None:
    raw = _snapshot_bytes(data / "watchdog-activity.json")
    return hashlib.sha256(raw).hexdigest() if raw else None


def _marker_matches(marker: dict | None, exe: Path, pid: int, nonce: str, meta: dict, digest: str | None) -> bool:
    if (not marker or type(marker.get("version")) is not int or marker["version"] != 1
            or type(marker.get("processId")) is not int or marker["processId"] != pid
            or marker.get("nonce") != nonce or marker.get("appVersion") != meta["version"]
            or not isinstance(marker.get("executablePath"), str)
            or _norm(marker["executablePath"]) != _norm(str(exe))):
        return False
    if digest:
        return marker.get("review") is True and marker.get("activitySha256") == digest
    return "review" not in marker and "activitySha256" not in marker


def _inspect(staged: Path, data: Path, meta: dict, digest: str) -> bool:
    """Only the verified publisher understands which journals still have work."""
    exe = staged / EXECUTABLES[LISTING]
    nonce = uuid4().hex
    process = subprocess.Popen([str(exe), "--watchdog-check-update=" + nonce], cwd=staged,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    try:
        if process.wait(timeout=30) != 0:
            return False
    except subprocess.TimeoutExpired:
        # Never terminate a publisher if its identity or state became ambiguous.
        return False
    return _marker_matches(_read_snapshot(data / "watchdog-update-check.json"), exe, process.pid,
                           nonce, meta, digest)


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
    if job.get("review"):
        latch = _read_snapshot(data / "watchdog-review-mode.json")
        if (not latch or type(latch.get("version")) is not int or latch["version"] != 1
                or latch.get("appVersion") != meta["version"] or latch.get("nonce") != job["nonce"]
                or latch.get("activitySha256") != job["activitySha256"]
                or _checkpoint(data, exe, meta, review=True) != value):
            return False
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
                result = "review" if job.get("review") else "current"
            elif _rollback(root, job):
                result = "rolled_back"
            else:
                return "review"
            write_json(root / "listing-last-switch.json", {"state": result, "digest": job["next"]["sha256"]})
            path.unlink()
            return result
    except (KeyError, TypeError, OSError, ValueError):
        return "review"


def switch(root: Path, key: str, exe: Path, staged: Path, meta: dict, authorized, *, review: bool = False) -> str:
    current, data = exe.parent, data_folder()
    saved = current.with_name(current.name + ".previous")
    journal = root / "listing-switch.json"
    if (not exe.is_absolute() or exe.parent.parent == exe.parent or exe.name != EXECUTABLES[LISTING] or any(_link(p) for p in exe.parents)
            or saved.exists() or journal.exists() or not verified(staged, meta)):
        return "review"
    if not supports_update(staged, review):
        return "review" if review else "unverified"
    with InstanceLock(root, "listing-switch.lock") as acquired:
        if not acquired or selected(root) != (key, exe) or not authorized():
            return "waiting"
        old = local_meta(root, key, exe)
        if old and version(meta["version"]) <= version(old["version"]):
            return "unverified"
        if review and not old:
            return "review"
        digest = None
        if old:
            if not verified(current, old):
                return "review"
            if not _retire(exe, data, old, review=review):
                return "review" if review else "pending_exit"
            if review:
                digest = _activity_digest(data)
                if (not digest or not _checkpoint(data, exe, old, review=True)
                        or not authorized() or selected(root) != (key, exe)
                        or not verified(staged, meta) or process_presence(str(exe)) != "absent"
                        or not _inspect(staged, data, meta, digest)):
                    return "review"
        elif (exe != DEFAULT_LISTING or current.exists() or (data.exists() and any(data.iterdir()))):
            return "review"
        if (not authorized() or selected(root) != (key, exe) or local_meta(root, key, exe) != old
                or (old and (not verified(current, old) or not _checkpoint(data, exe, old, review=review)))
                or (review and (_activity_digest(data) != digest or not verified(staged, meta)))
                or process_presence(str(exe)) != "absent"):
            return "waiting"
        job = {"version": 1, "key": key, "path": str(exe), "previous": old, "next": meta,
               "committed": False, "nonce": uuid4().hex}
        if review:
            job.update(review=True, activitySha256=digest)
        write_json(journal, job)
        if _read_snapshot(journal) != job:
            return "review"
        try:
            if old:
                current.rename(saved)
            staged.rename(current)
            if not _bind(root, key, exe, meta):
                raise OSError("Activation identity mismatch")
            if (not authorized() or selected(root) != (key, exe) or process_presence(str(exe)) != "absent"
                    or (review and _activity_digest(data) != digest)):
                raise OSError("Activation canceled")
            args = [str(exe), "--watchdog-update=" + job["nonce"]]
            if review:
                args.append("--watchdog-review")
            process = subprocess.Popen(args, cwd=current,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
            job["pid"] = process.pid
            def ready():
                marker = _read_snapshot(data / "watchdog-update-ready.json")
                return marker if _marker_matches(marker, exe, process.pid, job["nonce"], meta, digest) else None
            if not _wait(lambda: ready() or process.poll() is not None, 50) or process.poll() is not None:
                raise OSError("Startup failed")
            if (not authorized() or selected(root) != (key, exe) or not (marker := ready())
                    or (review and _activity_digest(data) != digest) or process.poll() is not None):
                raise OSError("Release withdrawn")
            # After this boundary the app might have accepted real work. Never kill or replay it.
            job["committed"] = True
            write_json(journal, job)
            if _read_snapshot(journal) != job:
                return "review"
            write_json(data / "watchdog-update-commit.json", marker)
            if not _wait(lambda: _started(data, exe, job), 45):
                return "review"
            result = "review" if review else "current"
            write_json(root / "listing-last-switch.json", {"state": result, "digest": meta["sha256"]})
            journal.unlink()
            return result
        except Exception:
            if not _rollback(root, job):
                return "review"
            write_json(root / "listing-last-switch.json", {"state": "rolled_back", "digest": meta["sha256"]})
            journal.unlink()
            return "rolled_back"
