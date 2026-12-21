"""Signed, in-place updates of the shared unpacked Douyin extension.

Only the extension can acknowledge a drain. The guard never drives a browser
tab, changes developer mode, edits profile data or installs a second extension.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from pathlib import Path
from uuid import uuid4

from siyu_guard.listing import _link, _read_snapshot
from siyu_guard.probes import bit_window_presence, close_bit_window, collector_processes, collector_windows
from siyu_guard.software_release import COLLECTOR, SIGNAL, verified, verify_offer, version
from siyu_guard.storage import InstanceLock, bound_device, load_config, matches_binding, write_json

DEFAULT = Path("D:/思余软件/抖音采集插件")
RECORD = "collector-installed.json"
JOURNAL = "collector-switch.json"


def _save(path: Path, data: dict):
    if _link(path):
        raise ValueError("Linked update state")
    write_json(path, data)
    if _read_snapshot(path) != data:
        raise ValueError("Extension state changed")


def _safe(folder: Path):
    if not folder.is_absolute() or any(_link(p) for p in (folder, *folder.parents)):
        raise ValueError("Untrusted extension path")


def _scope(root, windows):
    device = bound_device(root)
    if (not device or not windows or any(item.get("enabled") is not True or item.get("restart") is not True
            or not re.fullmatch("[0-9a-f]{32}", item.get("bit_browser_id") or "")
            or not re.fullmatch("[0-9a-f]{32}", item.get("browser_id") or "") for item in windows)
            or any(len({item[k] for item in windows}) != len(windows)
                   for k in ("id", "browser_id", "bit_browser_id"))):
        raise ValueError("Dedicated collectors require unique enabled recovery bindings")
    pairs = sorted(windows, key=lambda item: item["browser_id"])
    return hashlib.sha256(json.dumps([device, pairs], sort_keys=True).encode()).hexdigest()


def bind(root: Path, folder: Path, release: Path, live: bool, dedicated: list | None = None) -> bool:
    """Explicit local enrollment. No path or reload permission comes from the network."""
    with InstanceLock(root, "software-manager.lock") as locked:
        if not locked or (root / JOURNAL).exists():
            return False
        _safe(folder)
        offer = {name: base64.b64encode((release / name).read_bytes()).decode("ascii")
                 for name in ("release.json", "release.sig", "publisher.pub.xml")}
        offer["version"] = json.loads((release / "release.json").read_bytes())["version"]
        if (folder / SIGNAL).exists() or not verified(folder, verify_offer(COLLECTOR, offer)):
            return False
        data = dict(schema=1, path=str(folder), live=live, offer=offer)
        if dedicated is not None:
            windows = _windows(root)
            if (live or sorted(dedicated) != sorted(w["bit_browser_id"] for w in windows)
                    or not collector_processes(folder, windows)):
                return False
            data["dedicated"] = _scope(root, windows)
        _save(root / RECORD, data)
        return True


def bind_cli(root, args):
    dedicated = args[3].split(",") if len(args) == 4 and args[2] == "--idle-reopen" else None
    if len(args) < 2 or (dedicated is None and args[2:] not in ([], ["--live-reload"])):
        return 2
    try:
        return 0 if bind(root, Path(args[0]), Path(args[1]), len(args) == 3, dedicated) else 1
    except Exception:
        return 1


def _windows(root):
    return [item for item in load_config(root)["items"] if item.get("kind") == "plugin"]


def _observe(windows: list, status: dict) -> tuple[str, dict]:
    from app.local_config import WindowsDpapiTokenProtector
    if not windows:
        return "bootstrap", {}
    found, profiles, cache = {}, set(), {}
    for item in windows:
        key, profile = item.get("browser_id"), item.get("bit_browser_id")
        if (not item.get("enabled", True) or not re.fullmatch("[a-f0-9]{32}", key or "")
                or not profile or profile in profiles or key in found):
            return "review", {}
        profiles.add(profile)
        if bit_window_presence(profile) != "running":
            return "review", {}
        url, protected = item["url"], item["protected_token"]
        if (url, protected) not in cache:
            rows, _ = collector_windows(url, WindowsDpapiTokenProtector().unprotect(protected))
            cache[url, protected] = rows or []
        matches = [row for row in cache[url, protected] if row.get("browserId") == key]
        if len(matches) != 1 or matches[0].get("online") is not True:
            return "review", {}
        found[key] = matches[0]
    versions = {row.get("extensionVersion") for row in found.values()}
    status["running"] = True
    if None in versions:
        return "bootstrap", found
    if len(versions) == 1:
        observed = versions.pop()
        version(observed)
        status["version"] = observed
    if any(r.get("hasActiveTask") is not False or r.get("state") not in ("ready", "paused", "setup")
           for r in found.values()):
        return "busy", found
    return "ready", found


def _clear_signal(folder, ticket):
    path = folder / SIGNAL
    if path.exists():
        if _link(path) or (_read_snapshot(path) or {}).get("ticket") != ticket:
            raise ValueError("Unrecognized switch marker")
        path.unlink()


def _recover(root, journal):
    """Finish a confirmed disk swap or restore the original after a process interruption."""
    current, new = journal["old"], journal["new"]
    if (journal.get("schema") != 1 or current["path"] != new["path"]
            or _read_snapshot(root / RECORD) not in (current, new)):
        return "review"
    folder = Path(current["path"])
    parent = folder.parent / (".update-" + COLLECTOR)
    old = parent / "previous"
    _safe(folder)
    _safe(old)
    ticket = journal["ticket"]
    if not old.exists() and verified(folder, verify_offer(COLLECTOR, current["offer"])):
        _clear_signal(folder, ticket)
        (root / JOURNAL).unlink()
        return "waiting"
    if not verified(old, verify_offer(COLLECTOR, current["offer"])):
        return "review"
    if folder.exists():
        if not verified(folder, verify_offer(COLLECTOR, new["offer"])):
            return "review"
        marker = _read_snapshot(folder / SIGNAL) or {}
        if marker.get("phase") == "activate" and marker.get("ticket") == ticket:
            _save(root / RECORD, new)
            _clear_signal(old, ticket)
            (root / JOURNAL).unlink()
            return "updating"
        folder.rename(parent / "candidate")
    old.rename(folder)
    _clear_signal(folder, ticket)
    _save(root / RECORD, {**current, "rejected": new["offer"]["sha256"]})
    (root / JOURNAL).unlink()
    return "rolled_back"


def recover_startup(root):
    if not (root / JOURNAL).exists():
        return
    # Recover the move gap before any offline window recovery, even without network.
    with InstanceLock(root, "software-manager.lock") as locked:
        if locked:
            try:
                _recover(root, _read_snapshot(root / JOURNAL))
            except Exception:
                # Leave the journal in place. Other monitored software remains independent.
                pass


def _switch(root, installed, staged, entry, signal, authorized, unchanged, processes=None):
    folder = Path(installed["path"])
    old = staged.parent / "previous"
    if old.exists() or _link(old) or _link(staged) or (staged / SIGNAL).exists():
        return "review"
    new = {**installed, "offer": entry, "ticket": signal["ticket"]}
    if processes:
        new["rolling"] = dict(schema=1, previous=installed["offer"]["version"],
                              revision=signal["revision"], processes=processes, sent={})
    journal = dict(schema=1, old=installed, new=new, ticket=signal["ticket"])
    if (not verified(staged, verify_offer(COLLECTOR, entry))
            or not verified(folder, verify_offer(COLLECTOR, installed["offer"]))):
        return "unverified"
    if (not authorized(COLLECTOR) or not unchanged() or _read_snapshot(folder / SIGNAL) != signal
            or time.time()+10 >= signal["until"]):
        return "waiting"
    _save(root / JOURNAL, journal)
    try:
        folder.rename(old)
        staged.rename(folder)
        if (not verified(folder, verify_offer(COLLECTOR, entry)) or not unchanged()
                or time.time()+5 >= min(entry["until"], signal["until"])):
            raise ValueError("Changed during activation")
        _save(folder / SIGNAL, {**signal, "phase": "activate", "live": installed["live"],
                                "until": int(time.time())+180})
    except (OSError, ValueError):
        return _recover(root, journal)
    return _recover(root, journal)


def _roll(root, installed, current, plan, authorized, windows, marker, state, rows):
    """A normal close is issued once. Guard.check owns all opening and recovery."""
    cycle = installed["rolling"]
    folder = Path(installed["path"])
    ticket = installed["ticket"]
    sent = cycle["sent"]
    now = time.time()
    if (cycle["schema"] != 1 or installed["live"] or installed["dedicated"] != _scope(root, windows)
            or not matches_binding(root, plan["device"]) or not marker
            or marker.get("digest") != current["sha256"] or marker.get("target") != current["version"]
            or marker.get("revision") != cycle["revision"]):
        return "review"
    if marker.get("phase") == "activate":
        if marker["ticket"] != ticket or marker["windows"] != sorted(cycle["processes"]):
            return "review"
    elif marker.get("phase") != "prepare" or marker.get("activation") != ticket:
        return "review"
    if state != "ready":
        if state == "review" and sent and now - max(sent.values()) < 300:
            return "updating"
        return state

    processes = collector_processes(folder, windows)
    if not processes or processes.keys() != cycle["processes"].keys():
        return "review"
    remaining = []
    releasing = False
    for key, row in rows.items():
        changed = processes[key] != cycle["processes"][key]
        if row["extensionVersion"] == current["version"]:
            if not changed or row["state"] == "setup":
                return "review"
            releasing |= bool(row.get("updateTicket"))
        elif key in sent:
            return "updating" if now - sent[key] < 300 else "review"
        elif changed or row["extensionVersion"] != cycle["previous"]:
            return "review"
        else:
            remaining.append(key)
    # A restarted worker can still hold its persisted prepare fence. Explicitly
    # release it and wait for an unticketed heartbeat. Manual pause is preserved.
    if marker["phase"] == "prepare" and marker["windows"][0] not in remaining:
        _save(folder / SIGNAL, dict(schema=1, phase="activate", ticket=ticket, live=False,
                                    windows=sorted(rows), target=current["version"], digest=current["sha256"],
                                    revision=cycle["revision"], until=int(now)+120))
        return "updating"
    if releasing:
        return "updating"
    if not remaining:
        _save(root / RECORD, {k: v for k, v in installed.items() if k != "rolling"})
        _clear_signal(folder, ticket)
        return "current"

    policy = plan["policy"]
    entry = plan["releases"].get(COLLECTOR) or {}
    if (policy["clients"][COLLECTOR]["auto_update"] is not True or policy["revision"] != cycle["revision"]
            or entry.get("approved") is not True or entry.get("sha256") != current["sha256"]
            or entry.get("version") != current["version"] or entry.get("until", 0) < now + 25):
        return "pending_exit"
    key = min(remaining)
    item = next(w for w in windows if w["browser_id"] == key)
    if (marker.get("phase") != "prepare" or marker["windows"] != [key]
            or marker["until"] < now + 20):
        # Only this profile stops accepting work. Use a fresh ticket, never
        # the all-profile drain from before the directory rename.
        _save(folder / SIGNAL, dict(schema=1, phase="prepare", activation=ticket, ticket=uuid4().hex,
                                    windows=[key], target=current["version"], digest=current["sha256"],
                                    revision=cycle["revision"], until=min(int(entry["until"]), int(now)+120)))
        return "updating"

    def acknowledged(snapshots):
        row = snapshots.get(key) or {}
        return (row.get("state") == "paused" and row.get("updateTicket") == marker["ticket"]
                and row.get("extensionVersion") == cycle["previous"])

    if not acknowledged(rows):
        return "updating"
    if not authorized(COLLECTOR):
        return "waiting"
    again, fresh = _observe(windows, {})
    if again != "ready" or not acknowledged(fresh) or any(
            fresh[k]["extensionVersion"] != row["extensionVersion"] for k, row in rows.items()):
        return "busy" if again == "busy" else "review"

    def unchanged():
        pending = root / "bit-open-pending.json"
        return (not (root / "stopped").exists() and _windows(root) == windows
                and matches_binding(root, plan["device"]) and _read_snapshot(folder / SIGNAL) == marker
                and (not pending.exists() or _read_snapshot(pending) == {})
                and time.time()+15 < min(marker["until"], entry["until"]))

    if (not unchanged() or _read_snapshot(root / RECORD) != installed or not verified(folder, current)
            or collector_processes(folder, windows) != processes):
        return "review"
    # Crash or lost HTTP reply after this point: never close this window again.
    sent[key] = int(time.time())
    _save(root / RECORD, installed)
    if (collector_processes(folder, windows) != processes or _read_snapshot(root / RECORD) != installed
            or not unchanged()):
        return "review"
    return "updating" if close_bit_window(item["bit_browser_id"]) == "closing" else "review"


def _apply(root, plan, authorized, stage, status):
    if (root / JOURNAL).exists():
        return _recover(root, _read_snapshot(root / JOURNAL))
    selection = plan["policy"]["clients"][COLLECTOR]
    if selection["mode"] != "managed":
        return selection["mode"]
    entry = plan["releases"].get(COLLECTOR)
    installed = _read_snapshot(root / RECORD)
    windows = _windows(root)
    state, rows = _observe(windows, status)
    if not installed:
        if windows or (root / RECORD).exists() or DEFAULT.exists():
            return "bootstrap"
        _safe(DEFAULT)
        if not entry or not entry.get("approved"):
            return "waiting"
        meta = verify_offer(COLLECTOR, entry)
        if meta["sha256"] != entry["sha256"]:
            return "unverified"
        staged = stage(DEFAULT.parent, meta)
        if (not authorized(COLLECTOR) or entry["until"] <= time.time() or not verified(staged, meta)
                or _windows(root) or DEFAULT.exists()):
            return "waiting"
        if _link(DEFAULT) or (root / RECORD).exists():
            return "review"
        staged.rename(DEFAULT)
        _save(root / RECORD, dict(schema=1, path=str(DEFAULT), live=False, offer=entry))
        return "bootstrap"
    folder = Path(installed["path"])
    _safe(folder)
    current = verify_offer(COLLECTOR, installed["offer"])
    if installed["schema"] != 1 or not verified(folder, current):
        return "unverified"
    marker = _read_snapshot(folder / SIGNAL)
    if "rolling" in installed:
        return _roll(root, installed, current, plan, authorized, windows, marker, state, rows)
    if marker and marker.get("phase") == "activate":
        if marker.get("ticket") != installed.get("ticket") or marker.get("windows") != sorted(rows):
            return "review"
        if status["version"] != current["version"]:
            if state != "ready":
                return state
            if not installed["live"]:
                return "pending_exit"
            return "updating" if time.time() < marker["until"] else "review"
        _clear_signal(folder, installed["ticket"])
        marker = None
    if state != "ready":
        return state
    if status["version"] != current["version"]:
        return "review"
    if not selection["auto_update"]:
        return "ready"
    if not entry:
        return "waiting"
    if entry.get("invalid"):
        return "unverified"
    if entry.get("sha256") == current["sha256"] and entry["version"] == current["version"]:
        return "current"
    if entry.get("sha256") == installed.get("rejected"):
        return "rolled_back"
    if not entry.get("approved") or entry["until"] < time.time()+15:
        return "waiting"
    meta = verify_offer(COLLECTOR, entry)
    if meta["sha256"] != entry["sha256"] or version(meta["version"]) <= version(current["version"]):
        return "unverified"
    processes = None
    if "dedicated" in installed:
        if installed["live"] or _scope(root, windows) != installed["dedicated"]:
            return "review"
        processes = collector_processes(folder, windows)
        if not processes:
            return "review"
    pending = folder.parent / (".update-" + COLLECTOR)
    if (pending / "previous").exists() or _link(pending):
        return "review"
    staged = stage(folder.parent, meta)
    binding = dict(schema=1, windows=sorted(rows), target=meta["version"], phase="prepare",
                   revision=plan["policy"]["revision"], digest=meta["sha256"], grant=entry["until"])
    if not marker or any(marker.get(k) != v for k, v in binding.items()):
        if not authorized(COLLECTOR) or windows != _windows(root):
            return "waiting"
        _save(folder / SIGNAL, dict(**binding, ticket=uuid4().hex, until=min(int(entry["until"]), int(time.time())+120)))
        return "updating"
    # A nonparticipating window must not keep the others drained indefinitely.
    if marker["until"] < time.time()+10:
        return "review"
    if any(row["state"] != "paused" or row.get("updateTicket") != marker["ticket"] for row in rows.values()):
        return "updating"
    def unchanged():
        return (matches_binding(root, plan["device"]) and windows == _windows(root)
                and not (root / "stopped").exists() and _read_snapshot(root / RECORD) == installed)
    return _switch(root, installed, staged, entry, marker, authorized, unchanged, processes)


def synchronize(root, plan, authorized, stage):
    status = dict(state="failed", running=None, version=None)
    try:
        status["state"] = _apply(root, plan, authorized, stage, status)
    except Exception:
        # A single unavailable collector must not suppress other software's receipt.
        status["state"] = "failed"
    return status
