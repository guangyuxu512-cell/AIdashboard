"""Poll only after a successful authenticated heartbeat, outside the heartbeat and recovery loops."""
from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

import httpx

from siyu_guard import __version__
from siyu_guard import collector_update, listing_update, native_update
from siyu_guard.listing import _link, _read_snapshot
from siyu_guard.reporting import report_sequence
from siyu_guard.software_release import GUARD, LISTING, COLLECTOR, verified, verify_offer, version, download, unpack
from siyu_guard.storage import InstanceLock, matches_binding, write_json

_active = threading.Lock()


def _selection(root: Path, device: str, policy: dict) -> None:
    mode = policy["listing"]
    if (mode not in ("managed", "off", "local") or type(policy["revision"]) is not int
            or any(type(policy[k]) is not bool for k in ("auto_update", "restart", "guard_update"))):
        raise ValueError("Invalid software policy")
    target = root / "managed-listing.json"
    current = _read_snapshot(target) or {}
    desired = {"version": 1, "mode": mode, "device": device, "revision": policy["revision"]}
    if mode == "managed":
        key, program = listing_update.selected(root)
        desired.update(id=key, path=str(program), restart=policy["restart"],
                       installed=bool(listing_update.local_meta(root, key, program)))
    if current != desired:
        write_json(target, desired)


def _stage(client, endpoint: str, base: Path, meta: dict, *, review: bool = False) -> Path | None:
    base.mkdir(parents=True, exist_ok=True)
    parent = base / (".update-" + meta["product"])
    if _link(parent):
        raise ValueError("Update path is a link")
    parent.mkdir(exist_ok=True)
    # A signed ordinary-only release must not occupy the next review update's slot.
    unsupported = parent / "unsupported-review.json"
    if review and (_read_snapshot(unsupported) or {}).get("sha256") == meta["sha256"]:
        return None
    target = parent / "candidate"
    if target.exists():
        if verified(target, meta):
            return target
        raise ValueError("Previous candidate needs review")
    # Download and extraction are private to this attempt. Never accumulate failed ZIPs.
    with tempfile.TemporaryDirectory(dir=parent) as temp:
        archive = Path(temp) / "release.zip"
        download(client, endpoint + "/" + meta["product"] + "/" + meta["sha256"], archive, meta)
        unpack(archive, Path(temp) / "verified", meta)
        if review and not listing_update.supports_update(Path(temp) / "verified", True):
            write_json(unsupported, {"sha256": meta["sha256"]})
            return None
        (Path(temp) / "verified").rename(target)
    return target


def _load(client, endpoint, device):
    response = client.get(endpoint)
    response.raise_for_status()
    plan = response.json()
    if plan["device"] != device or not isinstance(plan["releases"], dict):
        raise ValueError("Device changed")
    return plan


def _listing(root, client, endpoint, plan, authorized) -> str:
    policy = plan["policy"]
    if policy["listing"] != "managed":
        return policy["listing"]
    key, exe = listing_update.selected(root)
    seen, running, state = listing_update.observe(exe, listing_update.data_folder())
    old = listing_update.local_meta(root, key, exe)
    if exe.exists() and (not old or state == "unverified" or (seen and seen != old["version"])):
        return "unverified"
    review = state == "review"
    if state == "busy" or (review and (not old or not listing_update.review_candidate(
            exe, listing_update.data_folder(), old, running))):
        return state
    if (old and not exe.exists()) or (not old and not exe.is_absolute()):
        return "unverified"
    if old and not policy["auto_update"]:
        return state
    if not old and (exe != listing_update.DEFAULT_LISTING or exe.parent.exists()):
        return "unverified"
    entry = plan["releases"].get(LISTING)
    if not entry or entry.get("approved") is not True:
        if review:
            return "review"
        if entry and entry.get("invalid"):
            return "unverified"
        return "current" if seen and entry and entry.get("version") == seen else "waiting"
    meta = verify_offer(LISTING, entry)
    if old and version(meta["version"]) <= version(old["version"]):
        if review:
            return "review"
        return "current" if seen == meta["version"] and verified(exe.parent, meta) else "unverified"
    if old and not verified(exe.parent, old):
        return "unverified"
    if running and not listing_update.supports_update(exe.parent, review):
        return "pending_exit"
    last = _read_snapshot(root / "listing-last-switch.json") or {}
    if last.get("digest") == meta["sha256"] and last.get("state") == "rolled_back":
        return "rolled_back"
    staged = _stage(client, endpoint, exe.parent.parent, meta, review=review)
    if staged is None:
        return "review"
    return listing_update.switch(root, key, exe, staged, meta, lambda: authorized(LISTING), review=review)


def synchronize(root, origin, headers, sequence, client) -> dict | None:
    endpoint = origin + "/api/v1/worker/software"
    device = headers["X-Device-ID"]
    if not matches_binding(root, device):
        raise ValueError("Device binding changed")
    plan = _load(client, endpoint, device)
    policy = plan["policy"]

    def authorized(product):
        if (root / "stopped").exists() or not matches_binding(root, device):
            return False
        current = _load(client, endpoint, device)
        return current["policy"] == policy and current["releases"].get(product) == plan["releases"][product]

    if not matches_binding(root, device):
        raise ValueError("Device binding changed")
    try:
        result = listing_update.recover_switch(root)
        if not result:
            _selection(root, device, policy)
            result = _listing(root, client, endpoint, plan, authorized)
    except Exception:
        result = "failed"
    try:
        _, exe = listing_update.selected(root)
        seen, running, _ = listing_update.observe(exe, listing_update.data_folder())
    except Exception:
        seen, running = None, None
    if policy["listing"] == "off":
        seen, running = None, None
    clients = None
    if "clients" in policy:
        from siyu_guard.guard import start_program
        clients = native_update.synchronize_clients(root, plan, authorized,
            lambda product, meta: native_update.queue_download(root, product, meta, endpoint, headers), start_program)
        if COLLECTOR in policy["clients"]:
            clients[COLLECTOR] = collector_update.synchronize(
                root, plan, authorized, lambda parent, meta: _stage(client, endpoint, parent, meta))
    guard = "local"
    if policy["guard_update"]:
        guard = "waiting"
        try:
            offer = plan["releases"].get(GUARD)
            if offer and offer.get("version") == __version__:
                binding = _read_snapshot(root / "guard-installed.json") or {}
                guard = "current" if (binding.get("path") == sys.executable
                    and binding.get("offer", {}).get("version") == __version__) else "unverified"
            # Only the guard is replaced. A business application and its pending
            # results survive the handoff. Don't interrupt an actual file switch.
            elif (offer and offer.get("approved") and getattr(sys, "frozen", False)
                  and not native_update.downloading()):
                from siyu_guard.self_update import begin
                meta = verify_offer(GUARD, offer)
                if version(meta["version"]) > version(__version__):
                    staged = _stage(client, endpoint, Path(sys.executable).parent.parent, meta)
                    # An abandoned journal is not a live lock. The collector
                    # switch is already serialized by software-manager.lock.
                    with InstanceLock(root, "listing-switch.lock") as idle:
                        if idle and authorized(GUARD):
                            guard = begin(root, staged, offer)
        except Exception:
            guard = "failed"
    receipt = {"sequence": sequence, "revision": policy["revision"], "guard": __version__,
               "guard_state": guard, "listing": seen, "listing_running": running, "listing_state": result}
    if clients is not None:
        receipt["clients"] = clients
    # A download or handoff can span several heartbeats. Discard this old
    # observation and let the next poll observe the actual running processes.
    if not matches_binding(root, device) or report_sequence(root) != sequence:
        return None
    response = client.put(endpoint, json=receipt)
    response.raise_for_status()
    return receipt


def schedule(root: Path, origin: str, headers: dict, sequence: int) -> None:
    if not _active.acquire(blocking=False):
        return

    def run():
        try:
            with InstanceLock(root, "software-manager.lock") as allowed:
                if not allowed:
                    return
                with httpx.Client(headers=headers, timeout=httpx.Timeout(30, connect=5),
                                  trust_env=False, follow_redirects=False) as client:
                    synchronize(root, origin, headers, sequence, client)
        except Exception:
            # The next heartbeat retries. Never log response bodies, authorization or local paths.
            pass
        finally:
            _active.release()
    try:
        threading.Thread(target=run, name="software-manager", daemon=True).start()
    except Exception:
        _active.release()
        raise
