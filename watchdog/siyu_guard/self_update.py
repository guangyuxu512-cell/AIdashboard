"""Signed, detached guard updater. Never issue a stop or kill to a monitored program."""
from __future__ import annotations

import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

import psutil

from siyu_guard import __version__
from siyu_guard.listing import _read_snapshot, _link
from siyu_guard.probes import _norm
from siyu_guard.software_release import GUARD, EXECUTABLES, verified, verify_offer, version
from siyu_guard.storage import InstanceLock, write_json

_NAME = EXECUTABLES[GUARD]


def pin(root: Path, source: Path) -> bool:
    if not getattr(sys, "frozen", False):
        return False
    exe = Path(sys.executable)
    offer = {k: base64.b64encode((source / k).read_bytes()).decode("ascii")
             for k in ("release.json", "release.sig", "publisher.pub.xml")}
    offer["version"] = __version__
    if exe.name != _NAME or not verified(exe.parent, verify_offer(GUARD, offer)):
        return False
    write_json(root / "guard-installed.json", {"path": str(exe), "offer": offer})
    return True


def _start(folder, arg, *, wait=False):
    command = [str(folder / _NAME), arg]
    options = dict(cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, close_fds=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if wait:
        subprocess.run(command, timeout=40, check=True, **options)
    else:
        subprocess.Popen(command, **options)


def _wait(check, timeout=35):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.4)
    return False


def begin(root, staged, offer):
    current = Path(sys.executable)
    bound = _read_snapshot(root / "guard-installed.json")
    if not bound or bound["path"] != str(current) or bound["offer"]["version"] != __version__:
        return "unverified"
    old = verify_offer(GUARD, bound["offer"])
    new = verify_offer(GUARD, offer)
    if not verified(current.parent, old) or not verified(staged, new):
        return "unverified"
    last = _read_snapshot(root / "guard-switch.json") or {}
    if last.get("digest") == new["sha256"]:
        return last["state"]
    _start(staged, "--self-check", wait=True)
    job = {"digest": new["sha256"], "offer": offer, "previous": bound,
           "state": "updating", "nonce": uuid4().hex, "created": time.time()}
    write_json(root / "guard-switch.json", job)
    _start(staged, "--apply-guard-update")
    return "updating"


def yielding(root: Path) -> bool:
    """Only the live detached updater can request daemon/sentinel handoff."""
    signal = _read_snapshot(root / "guard-handoff.json")
    if not signal or not getattr(sys, "frozen", False):
        return False
    try:
        process = psutil.Process(signal["pid"])
        helper = Path(sys.executable).parent.parent / ".update-siyu-watchdog" / "candidate" / _NAME
        return (signal["until"] > time.time() and _norm(process.exe()) == _norm(str(helper))
                and process.cmdline()[1:] == ["--apply-guard-update"])
    except (psutil.Error, KeyError, OSError, TypeError):
        return False


def _idle(folder):
    for process in psutil.process_iter(["name"]):
        if (process.info.get("name") or "").lower() != _NAME:
            continue
        try:
            if _norm(process.exe()) == _norm(str(folder / _NAME)):
                return False
        except psutil.NoSuchProcess:
            continue
        except psutil.Error:
            return False
    return True


def _healthy(root, exe, since):
    for file, role in (("sentinel-status.json", "--sentinel"), ("status.json", "--daemon")):
        status = _read_snapshot(root / file)
        if not status or status["updated_at"] < since:
            return False
        try:
            process = psutil.Process(status["pid"])
            if _norm(process.exe()) != _norm(str(exe)) or process.cmdline()[1:] != [role]:
                return False
        except psutil.Error:
            return False
    return True


def apply(root: Path) -> int:
    """Run from a separately verified candidate copy so the stable folder can be replaced."""
    with InstanceLock(root, "guard-switch.lock") as allowed:
        staged = Path(sys.executable).parent
        path = root / "guard-switch.json"
        job = _read_snapshot(path)
        if (not allowed or not job or job["state"] != "updating" or not getattr(sys, "frozen", False)
                or not 0 <= time.time() - job["created"] < 90 or (root / "stopped").exists()):
            return 1
        previous = job["previous"]
        exe = Path(previous["path"])
        current = exe.parent
        saved = current.with_name(current.name + ".previous")
        incoming = current.with_name(current.name + ".incoming")
        rejected = current.with_name(current.name + ".rejected")
        new, old = verify_offer(GUARD, job["offer"]), verify_offer(GUARD, previous["offer"])
        if (exe.name != _NAME or not exe.is_absolute() or _link(current)
                or staged != current.parent / ".update-siyu-watchdog" / "candidate"
                or any(p.exists() for p in (saved, incoming, rejected))
                or version(new["version"]) <= version(old["version"]) or new["version"] != __version__
                or not verified(staged, new) or not verified(current, old)):
            write_json(path, {**job, "state": "unverified"})
            return 1
        handoff = root / "guard-handoff.json"

        def drain():
            write_json(handoff, {"pid": os.getpid(), "until": time.time() + 55})
            if not _wait(lambda: _idle(current)):
                raise OSError("Guard exit pending")

        def start():
            handoff.unlink(missing_ok=True)
            if (root / "stopped").exists():
                raise OSError("Maintenance stop")
            since = time.time()
            _start(current, "--sentinel")
            if not _wait(lambda: _healthy(root, exe, since)):
                raise OSError("Guard health unknown")

        try:
            shutil.copytree(staged, incoming)
            if not verified(incoming, new):
                raise OSError("Prepared tree changed")
            drain()
            if (root / "stopped").exists() or not verified(current, old):
                raise OSError("Installation changed")
            current.rename(saved)
            incoming.rename(current)
            if not verified(current, new):
                raise OSError("New tree mismatch")
            start()
            write_json(root / "guard-installed.json", {"path": str(exe), "offer": job["offer"]})
            write_json(path, {**job, "state": "current"})
            return 0
        except Exception:
            state = "review"
            try:
                if saved.exists() and verified(saved, old):
                    if current.exists():
                        drain()
                        current.rename(rejected)
                    saved.rename(current)
                if verified(current, old):
                    write_json(root / "guard-installed.json", previous)
                    if not (root / "stopped").exists():
                        start()
                    state = "rolled_back"
            finally:
                handoff.unlink(missing_ok=True)
                write_json(path, {**job, "state": state})
            return 1
