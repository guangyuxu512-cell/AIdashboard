"""Validate the existing offline RSA release envelope and unpack only its signed tree."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import stat
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from siyu_guard.listing import _VERSION, _SHA256, application_tree_digest, verified_listing_installation, _link

LISTING = "listing-tool"
GUARD = "siyu-watchdog"
COLLECTOR = "douyin-collector"
SIGNAL = "siyu-update.json"
EXECUTABLES = {LISTING: "聚水潭抖音上架.exe", GUARD: "siyu-watchdog.exe"}
# Hashes of the exact published public key bytes. A key supplied by the server alone is never trusted.
PUBLISHERS = {
    COLLECTOR: "bf0ca97e094c158a08b00d4d350afacc84bb546e7fbc6bc434cbb42d26fee508",
    LISTING: "89c7aa294c6951976f910a2a48be760d9848b82452cf405ddd9e5ec8df1c1976",
    GUARD: "f98309a44d86f6852f9343b4e846ee793d1d2498346e5f1f3a7dcf18bdf7c76c",
}
MAX_BYTES = 512 * 1024 * 1024


def version(value: str) -> tuple[int, ...]:
    if not isinstance(value, str) or len(value) > 20 or not _VERSION.fullmatch(value):
        raise ValueError("Invalid release version")
    return tuple(map(int, value.split(".")))


def verify_offer(product: str, offer: dict) -> dict:
    def decode(key):
        return base64.b64decode(offer[key], validate=True)
    key, raw, signature = (decode(k) for k in ("publisher.pub.xml", "release.json", "release.sig"))
    if hashlib.sha256(key).hexdigest() != PUBLISHERS[product]:
        raise ValueError("Unknown publisher")
    xml = ET.fromstring(key)
    def number(field):
        return int.from_bytes(base64.b64decode(xml.findtext(field)), "big")
    publisher = rsa.RSAPublicNumbers(number("Exponent"), number("Modulus")).public_key()
    publisher.verify(signature, raw, padding.PKCS1v15(), hashes.SHA256())
    meta = json.loads(raw)
    version(meta["version"])
    if (meta["product"] != product or meta["schema"] != 1 or meta["version"] != offer["version"]
            or meta["keySha256"] != PUBLISHERS[product] or meta["algorithm"] != "RSA3072-SHA256"
            or not re.fullmatch("[0-9a-f]{40}", meta["commit"])
            or type(meta["bytes"]) is not int or not 0 < meta["bytes"] <= MAX_BYTES
            or any(not _SHA256.fullmatch(meta[k]) for k in ("sha256", "installTreeSha256"))
            or (product == COLLECTOR and (not _SHA256.fullmatch(meta["manifestSha256"]) or meta["bytes"] > 8388608))
            or (product != COLLECTOR and not _SHA256.fullmatch(meta["exeSha256"]))
            or (product == LISTING and not _SHA256.fullmatch(meta["appTreeSha256"]))):
        raise ValueError("Invalid signed release")
    return meta


def verified(folder: Path, meta: dict) -> bool:
    product = meta["product"]
    if product == COLLECTOR:
        manifest = folder / "manifest.json"
        if (_link(folder) or _link(manifest) or not manifest.is_file() or manifest.stat().st_size > 65536
                or application_tree_digest(folder, control_file=SIGNAL) != meta["installTreeSha256"]):
            return False
        raw = manifest.read_bytes()
        spec = json.loads(raw)
        # A stable URL can keep the previous service worker even after an
        # unpacked extension restarts. Keep the original signed rollback valid.
        entry = "background.js"
        if version(meta["version"]) >= (0, 4, 7):
            entry += "?v=" + meta["version"]
        return (hashlib.sha256(raw).hexdigest() == meta["manifestSha256"] and spec["version"] == meta["version"]
                and spec["manifest_version"] == 3 and spec["name"] == "抖音商品 SKU 读取"
                and spec["background"]["service_worker"] == entry and (folder / "background.js").is_file()
                and not spec.get("update_url"))
    program = folder / EXECUTABLES[product]
    if _link(folder) or _link(program) or not program.is_file():
        return False
    if product == LISTING:
        return verified_listing_installation(str(program), meta["version"], meta["exeSha256"],
            meta["appTreeSha256"], diagnostic=True, installation_tree_digest=meta["installTreeSha256"])
    with program.open("rb") as exe:
        return (hashlib.file_digest(exe, "sha256").hexdigest() == meta["exeSha256"]
                and application_tree_digest(folder) == meta["installTreeSha256"])


def download(client, url: str, archive: Path, meta: dict) -> None:
    digest, size = hashlib.sha256(), 0
    with client.stream("GET", url) as response:
        response.raise_for_status()
        with archive.open("xb") as output:
            for block in response.iter_bytes(256 * 1024):
                size += len(block)
                if size > meta["bytes"]:
                    raise ValueError("Oversized archive")
                output.write(block)
                digest.update(block)
    if size != meta["bytes"] or digest.hexdigest() != meta["sha256"]:
        raise ValueError("Archive mismatch")


def unpack(archive: Path, destination: Path, meta: dict) -> None:
    prefix = ("聚水潭抖音上架" if meta["product"] == LISTING else
              None if meta["product"] == COLLECTOR else "siyu-watchdog-" + meta["version"] + "-win-x64")
    extract_archive(archive, destination, prefix, meta["bytes"], meta["sha256"])
    if meta["product"] == COLLECTOR and (destination / SIGNAL).exists():
        raise ValueError("Control file in extension package")
    if not verified(destination, meta):
        raise ValueError("Installed release mismatch")


def extract_archive(archive: Path, destination: Path, prefix: str | None, size: int, digest: str) -> None:
    with archive.open("rb") as stream:
        if (archive.stat().st_size != size or hashlib.file_digest(stream, "sha256").hexdigest() != digest):
            raise ValueError("Archive changed")
        stream.seek(0)
        with zipfile.ZipFile(stream) as package:
            entries = package.infolist()
            size = sum(item.file_size for item in entries)
            if not (0 < len(entries) <= 10000 and 0 < size < 2 * 1024**3):
                raise ValueError("Invalid installation size")
            if shutil.disk_usage(destination.parent).free < size + 256 * 1024**2:
                raise OSError("Not enough space")
            destination.mkdir()
            for entry in entries:
                parts = entry.filename.split("/")
                if ((prefix is not None and parts.pop(0) != prefix) or not parts or "\\" in entry.filename or ":" in entry.filename
                        or any(not part or part.endswith((" ", ".")) for part in parts)
                        or stat.S_ISLNK(entry.external_attr >> 16)):
                    raise ValueError("Invalid release member")
                path = destination.joinpath(*parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.resolve().relative_to(destination.resolve())
                with package.open(entry) as source, path.open("xb") as target:
                    shutil.copyfileobj(source, target)
