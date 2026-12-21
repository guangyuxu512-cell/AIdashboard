"""Managed delivery for the signed, side-by-side Electron updaters.

The guard never writes update-state.json or stops the running application.
The two clients retain their own drain, ready/commit and rollback protocols.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from uuid import UUID

import httpx
import psutil
from cryptography.hazmat.primitives import serialization

from siyu_guard.listing import _link, _read_snapshot
from siyu_guard.probes import RPA_PUBLIC_KEY, SOURCING_PUBLIC_KEY, _norm, electron_main_presence
from siyu_guard.software_release import MAX_BYTES, download, extract_archive
from siyu_guard.storage import InstanceLock, load_config, matches_binding, write_json

# product: (local watchdog kind, Electron userData name, executable, update folder, public key)
APPS = {
    "sourcing": ("sourcing", "1688采集", "1688-Sourcing-Preview.exe", ".1688-updates", SOURCING_PUBLIC_KEY),
    "workstation": ("rpa", "店群自动化软件", "店群自动化软件.exe", ".rpa-updates", RPA_PUBLIC_KEY),
}
DEFAULT = Path("D:/思余软件")
_jobs = {product: threading.Lock() for product in APPS}
_failures: dict[str, tuple[str, float]] = {}


def _version(product: str, value: str) -> tuple:
    suffix = r"(?:-dev\.(\d{1,6}))?" if product == "workstation" else ""
    match = re.fullmatch(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})" + suffix, value)
    if not match:
        raise ValueError("Invalid client version")
    return tuple(int(n) if n is not None else 1000000 for n in match.groups())


def verify(product: str, envelope: dict) -> dict:
    if set(envelope) != {"manifest", "signature"}:
        raise ValueError("Unexpected envelope")
    raw = base64.b64decode(envelope["manifest"], validate=True)
    signature = base64.b64decode(envelope["signature"], validate=True)
    if len(raw) > 16384 or len(signature) != 64:
        raise ValueError("Invalid signed client release")
    serialization.load_der_public_key(base64.b64decode(APPS[product][4])).verify(signature, raw)
    item = json.loads(raw)
    _version(product, item["version"])
    hashes = {"sha256", "exe_sha256", "asar_sha256"}
    if product == "workstation":
        hashes.update({"helper_tree_sha256", "app_tree_sha256"})
    if (set(item) != hashes | {"version", "sequence", "size", "platform", "schema_version"}
            or item["platform"] != "windows-x86_64" or type(item["schema_version"]) is not int
            or item["schema_version"] != 1 or type(item["size"]) is not int or not 0 < item["size"] <= MAX_BYTES
            or type(item["sequence"]) is not int or not 0 < item["sequence"] < 2**53
            or any(not re.fullmatch("[0-9a-f]{64}", item[h]) for h in hashes)):
        raise ValueError("Invalid client release")
    return item


def _bootstrap(path: Path, product: str) -> Path:
    folder = APPS[product][3]
    return next((d.parent / path.name for d in path.parents if d.name.lower() == folder), path)


def selected(root: Path, product: str) -> tuple[str, Path, bool]:
    kind, name, exe, _, _ = APPS[product]
    entries = [v for v in load_config(root)["items"] if v.get("kind") == kind or
               Path(str(v.get("path", ""))).name.lower() == exe.lower()]
    if not entries:
        return "managed-" + product, DEFAULT / name / exe, False
    item = entries[0]
    path = Path(item["path"])
    valid = (kind, "task_app") if kind == "rpa" else (kind,)
    if (len(entries) != 1 or item.get("kind") not in valid or not path.is_absolute()
            or path.name.lower() != exe.lower() or str(path).startswith(("\\\\", "//"))):
        raise ValueError("Client registration conflict")
    return item["id"], _bootstrap(path, product), True


def _sha(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _program(product: str, exe: Path, data: Path) -> tuple[Path, int, dict | None, str | None]:
    state_file = data / "data/update-state.json"
    if not state_file.exists() and not _link(state_file):
        return exe, 0, None, None
    state = _read_snapshot(state_file)
    if (not state or state.get("schema") != 1 or _link(state_file) or
            _norm(state["root"]) != _norm(str(exe.parent / APPS[product][3]))):
        raise ValueError("Wrong client root")
    if not state.get("active") and state["acceptedSequence"] == 0:
        return exe, 0, None, state.get("rejectedDigest")
    meta = verify(product, state["active"])
    seq, digest = meta["sequence"], meta["sha256"]
    if state["acceptedSequence"] != seq:
        raise ValueError("Wrong client sequence")
    folder = f"{seq}-{digest[:16]}" if product == "workstation" else f"{seq}-{meta['version']}-{digest}"
    path = Path(state["root"]) / "releases" / folder / "app" / exe.name
    return path, seq, meta, state.get("rejectedDigest")


def _live(product: str, data: Path, program: Path, signed: str | None) -> dict | None:
    item = _read_snapshot(data / "watchdog-client.json")
    if not item or item.get("version") != 1 or item.get("product") != product:
        return None
    if (_norm(item["executablePath"]) != _norm(str(program)) or
            not 0 <= time.time() - item["observedAt"] / 1000 < 150):
        return None
    app = psutil.Process(item["processId"])
    if (_norm(app.exe()) != _norm(str(program)) or abs(app.create_time() - item["processStartedAt"]) >= 3
            or any(arg.startswith("--type=") for arg in app.cmdline()[1:])):
        return None
    _version(product, item["appVersion"])
    if signed and signed != item["appVersion"]:
        raise ValueError("Unexpected running version")
    return item


def _cache(root: Path, product: str) -> Path:
    return root / (product + "-update.zip")


def _cached(root: Path, product: str, meta: dict) -> bool:
    path = _cache(root, product)
    if not path.is_file() or _link(path):
        return False
    info = path.stat()
    return (_read_snapshot(path.with_suffix(".json")) ==
            {"sha256": meta["sha256"], "size": info.st_size, "mtime": info.st_mtime_ns}
            and info.st_size == meta["size"])


def _fetch(root: Path, product: str, meta: dict, endpoint: str, client) -> None:
    path = _cache(root, product)
    if _link(path) or shutil.disk_usage(root).free < meta["size"] + 256 * 1024**2:
        raise OSError("Update storage unavailable")
    with tempfile.TemporaryDirectory(dir=root) as temp:
        archive = Path(temp) / "package.zip"
        download(client, endpoint + "/" + product + "/" + meta["sha256"], archive,
                 {"bytes": meta["size"], "sha256": meta["sha256"]})
        archive.replace(path)
    write_json(path.with_suffix(".json"), {"sha256": meta["sha256"], "size": meta["size"],
                                           "mtime": path.stat().st_mtime_ns})


def downloading() -> bool:
    return any(job.locked() for job in _jobs.values())


def queue_download(root, product, meta, endpoint, headers):
    """Never hold a heartbeat or its acknowledgement open for a large transfer."""
    digest, retry = _failures.get(product, ("", 0))
    if digest == meta["sha256"] and time.monotonic() < retry:
        return "failed"
    job = _jobs[product]
    if not job.acquire(blocking=False):
        return "waiting"

    def run():
        try:
            with InstanceLock(root, f"native-download-{product}.lock") as allowed:
                if allowed and matches_binding(root, headers["X-Device-ID"]) and not (root/"stopped").exists():
                    with httpx.Client(headers=headers, trust_env=False, follow_redirects=False,
                                      timeout=httpx.Timeout(60, connect=5)) as client:
                        _fetch(root, product, meta, endpoint, client)
                    _failures.pop(product, None)
        except Exception:
            _failures[product] = meta["sha256"], time.monotonic() + 60
        finally:
            job.release()
    try:
        threading.Thread(target=run, name="native-download", daemon=True).start()
    except Exception:
        job.release()
        raise
    return "updating"


def _new_install(root, product, exe, data, envelope, meta, authorized, launch):
    # A first installation never adopts an existing profile or starts a second installation.
    if (exe.parent.exists() or _link(exe.parent) or data.exists() or _link(data) or _link(DEFAULT)
            or electron_main_presence(str(exe)) != "absent"):
        return "review"
    DEFAULT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DEFAULT) as temp:
        target = Path(temp) / "app"
        extract_archive(_cache(root, product), target, None, meta["size"], meta["sha256"])
        if (_sha(target / exe.name) != meta["exe_sha256"]
                or _sha(target / "resources/app.asar") != meta["asar_sha256"]):
            raise ValueError("Invalid extracted client")
        if (not authorized(product) or exe.parent.exists() or data.exists()
                or selected(root, product) != ("managed-" + product, exe, False)
                or electron_main_presence(str(exe)) != "absent"):
            return "waiting"
        # Only the trusted, fixed first-install directory is eligible for implicit monitoring.
        write_json(root / (product + "-bootstrap.json"), envelope)
        target.rename(exe.parent)
    if not authorized(product) or data.exists() or electron_main_presence(str(exe)) != "absent":
        return "review"
    launch(str(exe))
    return "updating"


def _prepare(root, product, entry, choice, report, policy, authorized, queue, launch):
    key, exe, registered = selected(root, product)
    data = Path(os.environ["APPDATA"]) / APPS[product][1]
    choice.update(id=key, path=str(exe), restart=policy["restart"], installed=False)
    first = not registered and not exe.parent.exists()
    current = None
    if first:
        report["running"] = False if electron_main_presence(str(exe)) == "absent" else None
        if report["running"] is not False or data.exists():
            return "review"
    else:
        if not exe.is_file() or _link(exe) or _link(exe.parent):
            return "unverified"
        seed = None
        if not registered:
            seed = _seed(root, product, exe)
            if not seed:
                return "unverified"
        program, seq, active, rejected = _program(product, exe, data)
        signed = active or seed
        if seed:
            seq = max(seq, seed["sequence"])
        if active and not _matches_release(program, active):
            return "unverified"
        choice["installed"] = True
        presence = electron_main_presence(str(program))
        if presence == "unknown":
            return "review"
        report["running"] = presence == "running"
        if not report["running"]:
            return "not_running"
        current = _live(product, data, program, signed["version"] if signed else None)
        if not current:
            return "bootstrap"
        report["version"] = current["appVersion"]
        if product == "sourcing":
            activity = _read_snapshot(data / "watchdog-activity.json")
            if (not activity or activity.get("version") != 1 or activity.get("processId") != current["processId"]
                    or abs(activity.get("processStartedAt", 0) - current["processStartedAt"]) >= 3
                    or _norm(activity.get("executablePath", "")) != _norm(str(program))
                    or type(activity.get("activeCount")) is not int or activity.get("uncertain") is not False):
                return "review"
            if activity.get("activeCount") != 0:
                return "busy"
        if current.get("idle") is not True:
            return "busy"
        if not policy["auto_update"]:
            return "ready"
    if not entry:
        return "missing" if first else "waiting"
    if entry.get("invalid"):
        return "unverified"
    if not first and entry["version"] == report["version"]:
        return "current" if signed and signed["sha256"] == entry.get("sha256") else "unverified"
    if entry.get("approved") is not True or not 0 < entry["until"] - time.time() <= 900:
        return "waiting"
    envelope = {"manifest": entry["manifest.json"], "signature": entry["manifest.sig"]}
    meta = verify(product, envelope)
    if meta["version"] != entry["version"] or meta["sha256"] != entry.get("sha256"):
        return "unverified"
    if current:
        if rejected == meta["sha256"]:
            return "rolled_back"
        if meta["sequence"] <= seq or _version(product, meta["version"]) <= _version(product, current["appVersion"]):
            return "unverified"
    if not _cached(root, product, meta):
        return queue(product, meta)
    if first:
        # Publish the managed choice before the first process can enter its old network updater.
        write_json(root / ("managed-" + product + ".json"), choice)
        return _new_install(root, product, exe, data, envelope, meta, authorized, launch)
    offer = {"exe": current["executablePath"], "pid": current["processId"], "envelope": envelope,
             "until": min(time.time() + 90, entry["until"])}
    request = current.get("request") or {}
    if (request.get("revision") == choice["revision"] and request.get("device") == choice["device"]
            and request.get("digest") == meta["sha256"] and str(UUID(request["nonce"])) == request["nonce"]
            and 0 <= time.time() - current["observedAt"] / 1000 < 50 and authorized(product)
            and selected(root, product) == (key, exe, registered)):
        offer["permit"] = request["nonce"]
    choice["offer"] = offer
    return "updating"


_verified = {}


def _matches_release(exe, seed):
    asar = exe.parent / "resources/app.asar"
    if any(_link(p) for p in (exe.parent, exe, asar.parent, asar)):
        return False
    key = (exe, seed["sha256"])
    stats = [(p.stat().st_mtime_ns, p.stat().st_size) for p in (exe, asar)]
    if _verified.get(key) != stats:
        if _sha(exe) != seed["exe_sha256"] or _sha(asar) != seed["asar_sha256"]:
            return False
        _verified[key] = stats
    return True


def _seed(root: Path, product: str, exe: Path) -> dict | None:
    try:
        if selected(root, product) == ("managed-" + product, exe, False) and not _link(DEFAULT):
            meta = verify(product, _read_snapshot(root / (product + "-bootstrap.json")))
            if _matches_release(exe, meta):
                return meta
    except Exception:
        return None
    return None


def verified_seed(root: Path, product: str, exe: Path) -> bool:
    """Only the guard's original, signed first install can run without an active release."""
    return _seed(root, product, exe) is not None


def synchronize_clients(root: Path, plan: dict, authorized, queue, launch) -> dict:
    policy = plan["policy"]
    statuses = {}
    for product in APPS:
        row = statuses[product] = {"version": None, "running": None, "state": "failed"}
        path = root / ("managed-" + product + ".json")
        choice = {"version": 1, "device": plan["device"], "revision": policy["revision"], "mode": "off"}
        try:
            option = policy["clients"].get(product, {"mode": "local"})
            if option["mode"] not in ("local", "managed", "off"):
                raise ValueError("Invalid client policy")
            choice["mode"] = option["mode"]
            if option["mode"] != "managed":
                row["state"] = option["mode"]
            else:
                row["state"] = _prepare(root, product, plan["releases"].get(product), choice, row,
                                        option, authorized, queue, launch)
            if not matches_binding(root, plan["device"]):
                raise ValueError("Device changed")
        except Exception:
            choice.pop("offer", None)
            row["state"] = "failed"
        try:
            if not matches_binding(root, plan["device"]):
                choice = {**choice, "mode": "off"}
                choice.pop("offer", None)
            if (choice["mode"] != "local" or path.exists()) and _read_snapshot(path) != choice:
                write_json(path, choice)
        except OSError:
            row["state"] = "failed"
    return statuses
