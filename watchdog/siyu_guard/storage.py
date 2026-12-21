"""Small atomic, per-user configuration and status files."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any


def data_root() -> Path:
    return Path(os.environ.get("SIYU_GUARD_DATA_ROOT") or
                Path(os.environ.get("LOCALAPPDATA", ".")) / "SiyuWatchdog").resolve()


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return default


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".guard-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        # Windows may hold the previous file open while the client reads its permit.
        for attempt in range(4):
            try:
                os.replace(name, path)
                break
            except PermissionError:
                if attempt == 3 or os.name != "nt":
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def load_config(root: Path) -> dict:
    result = read_json(root / "config.json", {})
    if not isinstance(result, dict) or not isinstance(result.get("items"), list):
        return {"items": []}
    return result


class InstanceLock:
    """A per-user file lock released by the OS if its process exits."""
    def __init__(self, root: Path, name: str = "daemon.lock"):
        self.root = root
        self.name = name
        self.file = None

    def __enter__(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self.file = (self.root / self.name).open("a+b")
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            self.file = None
            return False
        return True

    def __exit__(self, *args):
        if self.file is not None:
            self.file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
            self.file.close()


def bound_device(root: Path) -> str:
    # Reconnecting the same PC to a different central device must not reuse the old assignment.
    own = root / "report-config.json"
    fallback = Path(os.environ.get("ECOMMERCE_WORKER_DATA_ROOT") or
                    Path(os.environ.get("LOCALAPPDATA", ".")) / "EcommerceAIWorker") / "config.json"
    identity = read_json(own if own.exists() else fallback, {})
    return str(identity.get("device_id") or "").lower() if isinstance(identity, dict) else ""


def matches_binding(root: Path, device: str) -> bool:
    return bool(device) and bound_device(root) == device


def guard_config(root: Path) -> dict:
    """Overlay the central selection without modifying local items, paths or secrets."""
    from siyu_guard.native_update import APPS, selected, verified_seed

    config = load_config(root)
    for product, (kind, label, exe, _, _) in APPS.items():
        choice = read_json(root / ("managed-" + product + ".json"), {})
        if not isinstance(choice, dict) or choice.get("version") != 1 or choice.get("mode") not in ("managed", "off"):
            continue
        items = [v for v in config["items"] if not isinstance(v, dict) or
                 (v.get("kind") != kind and Path(str(v.get("path", ""))).name.lower() != exe.lower())]
        config = {**config, "items": items}
        if (choice["mode"] == "off" or not choice.get("installed")
                or not matches_binding(root, choice.get("device"))):
            continue
        try:
            key, path, registered = selected(root, product)
        except (ValueError, OSError, KeyError, TypeError):
            continue
        if not registered and not verified_seed(root, product, path):
            continue
        if key == choice.get("id") and str(path) == choice.get("path") and path.is_file():
            items.append({"id": key, "kind": kind, "path": str(path), "name": label,
                          "enabled": True, "restart": choice.get("restart") is True})
    return _listing_config(root, config)


def _listing_config(root: Path, config: dict) -> dict:
    choice = read_json(root / "managed-listing.json", {})
    if not isinstance(choice, dict) or choice.get("version") != 1:
        return config
    items = config["items"]
    others = [row for row in items if not isinstance(row, dict) or row.get("kind") != "listing"]
    if choice.get("mode") in ("off", "managed") and not matches_binding(root, choice.get("device")):
        return {**config, "items": others}
    if choice.get("mode") == "off":
        return {**config, "items": others}
    if choice.get("mode") == "managed":
        existing = [item for item in items if isinstance(item, dict) and item.get("kind") == "listing"]
        if len(existing) > 1:
            return {**config, "items": others}
        if existing and (existing[0].get("id"), existing[0].get("path")) != (choice.get("id"), choice.get("path")):
            return {**config, "items": others}
        if not existing and not choice.get("installed"):
            return config
        if not isinstance(choice.get("id"), str) or not isinstance(choice.get("path"), str):
            return config
        program = Path(choice["path"])
        if not existing and not program.is_file():
            return config
        item = {**(existing[0] if existing else {}), "id": choice["id"], "path": str(program),
                "kind": "listing", "name": existing[0].get("name", "聚水潭抖音上架") if existing else "聚水潭抖音上架",
                "enabled": True, "restart": choice.get("restart") is True}
        return {**config, "items": others + [item]}
    return config
