"""One authorised Mac deployment. No network, shell, credential access or business writes."""
import ctypes
import tempfile
import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

APPS = {
    "workstation": ("店群工作站.app", "com.siyu.shop-fleet.mac", "SiyuStation"),
    "listing": ("思余上架.app", "cn.siyu.listing.mac", "SiyuListingMac"),
}
PUBLIC_KEY = "89d3dbdfeb6f90349f4da334044bcbc4e4e772ceaacdf50ffa6c50b8e69859e4"


def require(ok):
    if not ok:
        raise ValueError("unverified update")


def run(*cmd):
    return subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=90).decode().strip()


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def tree(path, ignore=None):
    require(path.resolve(strict=True) == path)
    rows = []
    for item in sorted(path.rglob("*")):
        if ignore and item == path / ignore:
            require(item.is_file() and not item.is_symlink())
            continue
        if item.is_symlink():
            require(item.resolve(strict=True).is_relative_to(path))
            value = "link:" + os.readlink(item)
        elif item.is_dir():
            value = "dir"
        else:
            require(item.is_file())
            value = digest(item)
        rows.append([item.relative_to(path).as_posix(), item.lstat().st_mode & 0o111, value])
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def metadata(app, name):
    _, identity, exe = APPS[name]
    require(app.resolve(strict=True) == app)
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    require(info["CFBundleIdentifier"] == identity and info["CFBundleExecutable"] == exe)
    require(info["LSUIElement"] is True)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    run("/usr/bin/lipo", app / "Contents/MacOS" / exe, "-verify_arch", "arm64")
    version = info["CFBundleShortVersionString"]
    require(re.fullmatch(r"\d+\.\d+\.\d+", version))
    return tuple(map(int, version.split("."))) + (int(info["CFBundleVersion"]),)


def hardware():
    raw = run("/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice")
    machine = re.search(r'"IOPlatformUUID" = "([^"]+)"', raw)[1]
    return hashlib.sha256(machine.encode()).hexdigest()[:16]


def ticket(offer, key, name):
    # The guard publisher signs the small activation ticket. Its digest covers both full app trees.
    require(offer.resolve(strict=True) == offer and digest(key) == PUBLIC_KEY)
    meta = offer / "release.json"
    require(meta.stat().st_size <= 4096)
    run("/usr/bin/openssl", "dgst", "-sha256", "-verify", key, "-signature", offer / "release.sig", meta)
    data = json.loads(meta.read_bytes())
    require(data["schema"] == 1 and data["product"] == "siyu-watchdog")
    require(re.fullmatch(r"\d+\.\d+\.\d+", data["version"]))
    require(data["filename"] == "MacActivate-" + name + "-" + data["version"] + ".zip")
    archive = offer / data["filename"]
    require(0 < archive.stat().st_size == data["bytes"] <= 16384 and digest(archive) == data["sha256"])
    with zipfile.ZipFile(archive) as z:
        require(z.namelist() == ["activate.json"] and z.getinfo("activate.json").file_size <= 8192)
        request = json.loads(z.read("activate.json"))
    require(request["schema"] == 1 and request["channel"] == name and request["device"] == hardware())
    require(request["commit"] == data["commit"] and re.fullmatch("[0-9a-f]{40}", request["commit"]))
    require(all(re.fullmatch("[0-9a-f]{64}", request[x]) for x in ("previous", "next")))
    require(request["next"] != request["previous"])
    return request


def current(binary):
    lines = run("/bin/ps", "-axo", "pid=,comm=").splitlines()
    return [int(p) for p, path in (row.strip().split(None, 1) for row in lines if " " in row.strip())
            if path == str(binary)]


def swap(old, new):
    # Atomic even across a power loss. The previous app stays in the release workspace for rollback.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    if rename(os.fsencode(old), os.fsencode(new), 0x00000002):
        raise OSError(ctypes.get_errno(), "swap failed")


def write(path, record):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        json.dump(record, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)
    require(json.loads(path.read_bytes()) == record)


class Upgrade:
    def __init__(self, name, home, key):
        self.name = name
        self.root = home / "Library/Application Support/思余管家/updates" / name
        self.app = home / "Applications" / APPS[name][0]
        self.binary = self.app / "Contents/MacOS" / APPS[name][2]
        self.journal = self.root / "transaction.json"
        self.offer = self.root / "offer"
        self.staged = self.offer / APPS[name][0]
        self.key = key

    def finish(self, ok):
        result = self.root / ("accepted" if ok else "returned")
        require(not result.exists())
        self.offer.rename(result)
        self.journal.unlink()
        return 13 if ok else 14

    def execute(self, action, pid, wanted):
        require(self.root.resolve(strict=True) == self.root)
        if not self.offer.exists() and self.journal.is_file():
            # Interrupted after moving the activation directory but before clearing the transaction.
            found, = [x for x in ("accepted", "returned") if (self.root / x).is_dir()]
            req = ticket(self.root / found, self.key, self.name)
            ok = found == "accepted"
            require(tree(self.app) == req["next" if ok else "previous"])
            self.journal.unlink()
            return 13 if ok else 14
        req = ticket(self.offer, self.key, self.name)
        require(not any((self.root / name).exists() for name in ("accepted", "returned")))
        if action in ("check", "install"):
            require(not self.journal.exists())
            require(int(time.time()) <= req["expires"])
            if pid:
                # A stopped client is always rechecked. Running clients require a fresh, app-specific
                # idle hand-off issued by the release adapter. Never terminate an arbitrary PID.
                if not (req.get("idlePid") == pid and 0 <= time.time() - req["idleAt"] < 60):
                    return 15
            require(metadata(self.staged, self.name) > metadata(self.app, self.name))
            require(tree(self.app) == req["previous"] and tree(self.staged) == req["next"])
            if action == "check":
                if pid:
                    if time.time() - req["idleAt"] >= 60 or current(self.binary) != [pid]:
                        return 15
                    return 10
                return 11
            require(pid == 0 and not current(self.binary) and time.time() <= req["expires"])
            write(self.journal, {"schema": 1, "next": req["next"], "launch": wanted, "at": int(time.time())})
            if current(self.binary):
                return self.finish(False)
            swap(self.app, self.staged)
            if tree(self.app) != req["next"]:
                swap(self.app, self.staged)
                return self.finish(False)
            return 12 if wanted else self.finish(True)
        transaction = json.loads(self.journal.read_bytes())
        require(transaction["schema"] == 1 and transaction["next"] == req["next"])
        installed = tree(self.app)
        if installed == req["previous"]:
            return self.finish(False)
        require(installed == req["next"] and tree(self.staged) == req["previous"])
        if action == "recover" and (pid or time.time() - transaction["at"] < 120):
            return 12 if transaction["launch"] and wanted else self.finish(True)
        if action == "confirm":
            require(pid > 0 and current(self.binary) == [pid])
            return self.finish(True)
        require(action in ("undo", "recover") and not current(self.binary))
        swap(self.app, self.staged)
        require(tree(self.app) == req["previous"])
        return self.finish(False)


if __name__ == "__main__":
    os.umask(0o077)
    channel, operation, process_id, launch = sys.argv[1:]
    cmd = Upgrade(channel, Path.home(), Path(__file__).with_name("publisher.pem"))
    try:
        sys.exit(cmd.execute(operation, int(process_id), launch == "1"))
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile):
        sys.exit(1)
