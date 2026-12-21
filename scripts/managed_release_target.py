"""Per-device follow targets for the release-gate run adapter. No standalone activation."""
import hashlib
import json
import os
import tempfile
from pathlib import Path
from uuid import UUID


def subscriptions(rows, product):
    """Rows are the current device_software records of enabled, non-deleted devices."""
    if product not in {"siyu-watchdog", "listing-tool", "sourcing", "workstation", "douyin-collector"}:
        raise ValueError("Unsupported software")
    for row in rows:
        revision = row["revision"]
        policy = row["policy"]
        extra = row.get("client_policy") or {}
        if product == "siyu-watchdog":
            enabled = policy.get("guard_update") is True
        elif product == "listing-tool":
            enabled = policy.get("listing") == "managed" and policy.get("auto_update") is True
        else:
            option = extra.get("clients", {}).get(product, {})
            enabled = (extra.get("revision") == revision and option.get("mode") == "managed"
                       and option.get("auto_update") is True)
        if enabled and type(revision) is int and revision > 0:
            yield str(UUID(str(row["device_id"]))), revision


def publish_target(root: Path, rows, device, revision, product, version, digest):
    """Run only in the digest-bound deploy script after this device's preflight."""
    if (device, revision) not in subscriptions(rows, product):
        raise ValueError("Device assignment changed")
    folder = root / product
    manifest = "manifest.json" if product in ("sourcing", "workstation") else "release.json"
    if folder.resolve() != folder or (folder / manifest).is_symlink():
        raise ValueError("Indirect release directory")
    meta = json.loads((folder / manifest).read_bytes())
    if (meta.get("product", product) != product or meta["version"] != version or meta["sha256"] != digest
            or len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest)):
        raise ValueError("Catalog changed")
    package = folder / "packages" / (digest + ".zip")
    if package.resolve() != package:
        raise ValueError("Indirect package")
    with package.open("rb") as fp:
        if hashlib.file_digest(fp, "sha256").hexdigest() != digest:
            raise ValueError("Archive changed")
    targets = folder / "targets"
    if targets.resolve() != targets or not targets.is_dir():
        raise ValueError("Invalid target directory")
    dest = targets / (device + ".json")
    grant = dict(mode="follow", product=product, device=device, version=version, revision=revision, sha256=digest)
    if dest.is_symlink():
        raise ValueError("Indirect target")
    if not dest.exists():
        with tempfile.NamedTemporaryFile(dir=targets, delete=False) as stage:
            if hasattr(os, "fchown"):
                os.fchown(stage.fileno(), -1, (folder / manifest).stat().st_gid)
                os.fchmod(stage.fileno(), 0o640)
            stage.write(json.dumps(grant).encode())
            stage.flush()
            os.fsync(stage.fileno())
        try:
            os.link(stage.name, dest)
        finally:
            os.unlink(stage.name)
    if dest.is_symlink() or json.loads(dest.read_bytes()) != grant:
        raise ValueError("Another rollout still owns this target")
    return grant
