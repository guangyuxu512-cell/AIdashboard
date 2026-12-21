"""Local probes and Bit's normal window API. Connection errors never mean exit."""

from __future__ import annotations

import os
import math
import base64
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psutil
from cryptography.hazmat.primitives import serialization

from siyu_guard.storage import read_json

SOURCING_PUBLIC_KEY = "MCowBQYDK2VwAyEAGkqn8hzBtdopcs1sWsttfddoVwQt/fbpBzw1b6kSXf0="
RPA_PUBLIC_KEY = "MCowBQYDK2VwAyEAhpFVpyqNMkeQtgbtl5jc9swX/UVT0TdqJkS2jo0xltI="
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\Z")


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def sourcing_bootstrap(executable: str) -> str:
    """Prefer the stable launcher when a selected executable is an update."""
    path = Path(_norm(executable))
    for parent in path.parents:
        if parent.name.lower() == ".1688-updates":
            bootstrap = parent.parent / path.name
            return str(bootstrap) if bootstrap.is_file() else str(path)
    return str(path)


def process_presence(executable: str) -> str:
    """Return running, absent or unknown; access denied is not proof of absence."""
    expected = _norm(executable)
    name = os.path.basename(expected).lower()
    unknown = False
    for process in psutil.process_iter(["pid", "name"]):
        try:
            if (process.info.get("name") or "").lower() != name:
                continue
            if _norm(process.exe()) == expected:
                return "running"
            # Same executable name at another installation could be an update
            # or another instance. Do not launch a competing copy.
            unknown = True
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, OSError, psutil.ZombieProcess):
            unknown = True
    return "unknown" if unknown else "absent"


def electron_main_presence(executable: str) -> str:
    """Child renderers alone are not proof that the Electron main process lives."""
    expected = _norm(executable)
    name = os.path.basename(expected).lower()
    uncertain = False
    for process in psutil.process_iter(["pid", "name"]):
        try:
            if (process.info.get("name") or "").lower() != name:
                continue
            if _norm(process.exe()) != expected:
                uncertain = True
                continue
            args = process.cmdline()
            if not args:
                uncertain = True
            elif any(arg.startswith("--type=") for arg in args[1:]):
                uncertain = True
            else:
                return "running"
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, OSError, psutil.ZombieProcess):
            uncertain = True
    return "unknown" if uncertain else "absent"


def rpa_presence(executable: str, data_directory: Path) -> str:
    """Display a signed side-by-side RPA release as the selected app.

    This is only a read-only presence check. Starting the bootstrap still
    performs the app's own full package verification.
    """
    selected = Path(_norm(executable))
    try:
        path = data_directory / "update-state.json"
        if path.is_symlink() or path.stat().st_size > 131072:
            raise ValueError
        state = json.loads(path.read_text(encoding="utf-8"))
        root = Path(state["root"])
        if (not root.is_absolute() or str(root).startswith(("\\\\", "//"))
                or _norm(str(root.parent / selected.name)) != _norm(executable)
                or state["schema"] != 1):
            raise ValueError
        envelope = state["active"]
        raw = base64.b64decode(envelope["manifest"], validate=True)
        signature = base64.b64decode(envelope["signature"], validate=True)
        if len(raw) > 65536 or len(signature) != 64:
            raise ValueError
        key = serialization.load_der_public_key(base64.b64decode(RPA_PUBLIC_KEY, validate=True))
        key.verify(signature, raw)
        manifest = json.loads(raw)
        seq, digest = manifest["sequence"], manifest["sha256"]
        if (manifest["schema_version"] != 1 or manifest["platform"] != "windows-x86_64"
                or type(seq) is not int or seq < 1 or seq != state["acceptedSequence"]
                or not isinstance(digest, str) or not _SHA256.fullmatch(digest)):
            raise ValueError
        active = root / "releases" / f"{seq}-{digest[:16]}" / "app" / selected.name
        return electron_main_presence(str(active))
    except Exception:
        # An unverifiable update must not cause a restart of a different app.
        return electron_main_presence(executable)


def named_process_presence(name: str) -> str:
    """Conservatively detect an executor even when its parent has exited."""
    try:
        for process in psutil.process_iter(["name"]):
            try:
                if (process.info.get("name") or "").lower() == name.lower():
                    return "running"
            except psutil.NoSuchProcess:
                continue
            except (psutil.AccessDenied, OSError, psutil.ZombieProcess):
                return "unknown"
    except (psutil.Error, OSError):
        return "unknown"
    return "absent"


def rpa_restart_readiness(data_directory: Path, execution_root: Path) -> tuple[str, bool]:
    """Inspect RPA's durable task records without changing or resuming them."""
    if named_process_presence("listing-worker.exe") != "absent":
        return "执行器状态待核查", False
    database = data_directory / "shop-manager.db"
    if not database.is_file() or database.is_symlink():
        return "任务状态待核查", False
    try:
        uri = database.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as connection:
            active = connection.execute(
                "SELECT EXISTS(SELECT 1 FROM check_runs WHERE state IN ('queued','running','waiting'))"
            ).fetchone()[0]
            uncertain = connection.execute(
                "SELECT EXISTS(SELECT 1 FROM check_run_items WHERE state='submitting')"
            ).fetchone()[0]
        if active or uncertain:
            return "任务状态待核查", False
    except (OSError, sqlite3.Error, TypeError, IndexError):
        return "任务状态待核查", False
    # An installation with an execution runtime must have a durable idle
    # checkpoint. A network error alone does not invalidate that checkpoint.
    if (execution_root / "config.json").exists() and not worker_snapshot(execution_root)[1]:
        return "执行任务待核查", False
    if named_process_presence("listing-worker.exe") != "absent":
        return "执行器状态待核查", False
    return "已退出", True


def worker_presence(executable: str, root: Path) -> str:
    """Follow the Worker's own PID/path/creation identity, including updated cores."""
    state = read_json(root / "worker-state.json", None)
    if isinstance(state, dict):
        try:
            process = psutil.Process(int(state["pid"]))
            path = _norm(str(state["executable_path"]))
            started = datetime.fromisoformat(state["started_at_utc"]).timestamp()
            if _norm(process.exe()) == path and abs(process.create_time() - started) < 2:
                return "running"
            # PID reused: do not trust the state. Check the configured launcher.
        except psutil.NoSuchProcess:
            pass
        except (psutil.AccessDenied, OSError, KeyError, TypeError, ValueError):
            return "unknown"
    # During the signed update handoff the state file may be absent. Never race
    # a running core/helper under the Worker's verified-release directory.
    releases = _norm(str(root / "runtime" / "base-releases")) + os.sep
    configured = _norm(executable)
    for process in psutil.process_iter(["pid", "name"]):
        name = (process.info.get("name") or "").lower()
        if name != os.path.basename(executable).lower():
            continue
        try:
            path = _norm(process.exe())
            if (path == configured or path.startswith(releases)) and any(
                    arg in ("--worker-core", "--worker-update-helper") for arg in process.cmdline()[1:]):
                return "running"
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, OSError, psutil.ZombieProcess):
            return "unknown"
    return "absent"


def _verified_sourcing_release(root: Path, executable: str, actual: str) -> bool:
    """Verify the active release before trusting an exited app's old checkpoint."""
    try:
        path = root / "data" / "update-state.json"
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 131072:
            return False
        state = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(state, dict) or type(state.get("schema")) is not int or state["schema"] != 1
                or not isinstance(state.get("active"), dict)):
            return False
        update_root = Path(state["root"])
        if not update_root.is_absolute() or str(update_root).startswith("\\\\"):
            return False
        bootstrap = update_root.parent / Path(executable).name
        if _norm(str(bootstrap)) != _norm(sourcing_bootstrap(executable)):
            return False
        envelope = state["active"]
        raw = base64.b64decode(envelope["manifest"], validate=True)
        signature = base64.b64decode(envelope["signature"], validate=True)
        if len(raw) > 65536 or len(signature) != 64:
            return False
        public = serialization.load_der_public_key(base64.b64decode(SOURCING_PUBLIC_KEY, validate=True))
        public.verify(signature, raw)
        manifest = json.loads(raw)
        seq, version, digest, size = (manifest.get(k) for k in ("sequence", "version", "sha256", "size"))
        exe_digest, asar_digest = manifest.get("exe_sha256"), manifest.get("asar_sha256")
        if (type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1
                or manifest.get("platform") != "windows-x86_64" or type(state.get("acceptedSequence")) is not int
                or type(seq) is not int or seq < 1 or state["acceptedSequence"] != seq
                or not isinstance(version, str) or not _VERSION.fullmatch(version)
                or not isinstance(digest, str) or not _SHA256.fullmatch(digest)
                or not isinstance(exe_digest, str) or not _SHA256.fullmatch(exe_digest)
                or not isinstance(asar_digest, str) or not _SHA256.fullmatch(asar_digest)
                or type(size) is not int or not 0 < size <= 512 * 1024 * 1024):
            return False
        releases = update_root / "releases"
        release = releases / f"{seq}-{version}-{digest}"
        app = release / "app"
        exe = app / Path(executable).name
        resources = app / "resources"
        asar = resources / "app.asar"
        archive = release / "package.zip"
        if _norm(str(exe)) != _norm(actual):
            return False
        for part in (update_root, releases, release, app, resources, exe, asar, archive):
            if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
                return False
        if archive.stat().st_size != size:
            return False
        for file, expected in ((archive, digest), (exe, exe_digest), (asar, asar_digest)):
            with file.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    return False
        return True
    except Exception:
        # Corrupt, missing or unverifiable state is not proof of safe recovery.
        return False


def sourcing_presence(executable: str, root: Path, verified_bootstrap: bool = False) -> tuple[str, str, bool]:
    """Identify the 1688 app using its task checkpoint and real process identity."""
    state = read_json(root / "watchdog-activity.json", None)
    if not isinstance(state, dict):
        return "unknown", "任务状态未确认", False
    pid, started, actual, count, uncertain = (state.get(k) for k in
        ("processId", "processStartedAt", "executablePath", "activeCount", "uncertain"))
    if (type(state.get("version")) is not int or state["version"] != 1 or type(pid) is not int or pid <= 0
            or type(started) not in (int, float) or not math.isfinite(started) or started <= 0 or not isinstance(actual, str)
            or type(count) is not int or count < 0 or type(uncertain) is not bool):
        return "unknown", "任务状态未确认", False
    configured, actual = _norm(sourcing_bootstrap(executable)), _norm(actual)
    selected = Path(_norm(executable))
    update_root = next((p for p in selected.parents if p.name.lower() == ".1688-updates"),
                       Path(configured).parent / ".1688-updates")
    updates = _norm(str(update_root / "releases")) + os.sep
    if actual != configured and not (actual.startswith(updates) and os.path.basename(actual) == os.path.basename(configured)):
        return "unknown", "程序路径未确认", False
    try:
        process = psutil.Process(pid)
        if _norm(process.exe()) == actual and abs(process.create_time() - started) < 3:
            return "running", ("工作中" if count else "结果待核查" if uncertain else "运行中"), False
    except psutil.NoSuchProcess:
        pass
    except (psutil.AccessDenied, OSError, ValueError):
        return "unknown", "进程状态未确认", False
    remaining = process_presence(executable)
    if remaining != "absent":
        return "unknown", "进程状态未确认", False
    if count or uncertain:
        return "absent", "任务状态待核查", False
    if verified_bootstrap and actual == configured and not (root / "data/update-state.json").exists():
        return "absent", "已退出", True
    if not _verified_sourcing_release(root, executable, actual):
        return "absent", "版本待核查", False
    return "absent", "已退出", True


def worker_snapshot(root: Path, now: datetime | None = None) -> tuple[str, bool]:
    """Return a display state and whether a stopped Worker is provably idle.

    An idle-looking running snapshot is insufficient: a claim may have happened
    before its activity snapshot was persisted.
    """
    snapshot = read_json(root / "runtime-status.json", None)
    if not isinstance(snapshot, dict):
        return "本机状态未确认", False
    active = snapshot.get("active_task_count")
    if type(active) is not int or active < 0 or "current_task_id" not in snapshot:
        return "本机状态未确认", False
    current = snapshot["current_task_id"]
    if current is not None and (not isinstance(current, str) or not current):
        return "本机状态未确认", False
    if active or current:
        return "执行中", False
    checkpoint = (type(snapshot.get("watchdog_checkpoint_version")) is int and
                  snapshot["watchdog_checkpoint_version"] == 1)
    if "watchdog_checkpoint_version" in snapshot and not checkpoint:
        return "本机状态未确认", False
    uncertain = snapshot.get("watchdog_uncertain") is not False if checkpoint else False
    if snapshot.get("worker_status") == "stopped":
        return ("任务状态待核查", False) if uncertain else ("已安全停止", True)
    if snapshot.get("worker_status") != "running":
        return "本机状态未确认", False
    # New Workers persist busy before execution and retain uncertainty if a
    # terminal result was not durably saved. Match their checkpoint to their
    # own process record; old versions retain the conservative behavior.
    state = read_json(root / "worker-state.json", None)
    safely_idle = (snapshot.get("worker_status") == "running" and checkpoint and not uncertain
                   and isinstance(state, dict) and type(snapshot.get("watchdog_process_id")) is int
                   and snapshot["watchdog_process_id"] > 0 and type(state.get("pid")) is int
                   and snapshot["watchdog_process_id"] == state.get("pid"))
    if checkpoint and (not isinstance(state, dict) or type(snapshot.get("watchdog_process_id")) is not int
                       or type(state.get("pid")) is not int or snapshot["watchdog_process_id"] != state["pid"]):
        return "本机状态未确认", False
    if uncertain:
        return "结果待核查", False
    try:
        updated = datetime.fromisoformat(snapshot["updated_at"])
        age = ((now or datetime.now(timezone.utc)) - updated).total_seconds()
        if not 0 <= age <= 120:
            return "本机状态未确认", safely_idle
    except (KeyError, TypeError, ValueError):
        return "本机状态未确认", safely_idle
    if snapshot.get("connection_status") != "connected":
        return "连接异常", safely_idle
    return "在线", safely_idle


def bit_api(base_url: str = "http://127.0.0.1:54345") -> str:
    # The Bit API is local; do not send credentials or follow redirects.
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost"):
        return "接口未确认"
    try:
        with httpx.Client(timeout=3, trust_env=False, follow_redirects=False) as client:
            response = client.post(base_url.rstrip("/") + "/browser/ports", json={})
        return "接口正常" if response.status_code == 200 and response.json().get("success") is True else "接口未确认"
    except (httpx.HTTPError, OSError, ValueError, AttributeError):
        return "接口未确认"


def bit_windows(base_url: str = "http://127.0.0.1:54345") -> list[dict] | None:
    """List local Bit profiles for explicit selection, never expose credentials."""
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost"):
        return None
    result = []
    try:
        with httpx.Client(timeout=5, trust_env=False, follow_redirects=False) as client:
            for page in range(100):
                response = client.post(base_url.rstrip("/") + "/browser/list", json={"page": page, "pageSize": 100})
                payload = response.json()
                rows = payload.get("data", {}).get("list") if response.status_code == 200 and payload.get("success") is True else None
                if not isinstance(rows, list):
                    return None
                result.extend({"id": row["id"], "name": str(row.get("name") or "")}
                              for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str))
                if len(rows) < 100:
                    return result
    except (httpx.HTTPError, OSError, ValueError, AttributeError, TypeError):
        return None
    return None


def bit_window_presence(profile_id: str, base_url: str = "http://127.0.0.1:54345") -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", profile_id):
        return "unknown"
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost"):
        return "unknown"
    try:
        with httpx.Client(timeout=5, trust_env=False, follow_redirects=False) as client:
            response = client.post(base_url.rstrip("/") + "/browser/ports", json={})
        payload = response.json()
        ports = payload.get("data") if response.status_code == 200 and payload.get("success") is True else None
        if not isinstance(ports, dict):
            return "unknown"
        if profile_id not in ports:
            return "absent"
        return "running" if str(ports[profile_id]).isdigit() and 1024 <= int(ports[profile_id]) <= 65535 else "unknown"
    except (httpx.HTTPError, OSError, ValueError, AttributeError, TypeError):
        return "unknown"


def collector_processes(folder: Path, windows: list) -> dict:
    """Require a one-to-one match of the actual Bit processes using this extension."""
    expected = {item["bit_browser_id"]: item["browser_id"] for item in windows}
    found = {}
    try:
        for proc in psutil.process_iter(["name"]):
            if (proc.info["name"] or "").lower() != "bitbrowser.exe":
                continue
            args = proc.cmdline()
            if any(arg.startswith("--type=") for arg in args):
                continue
            loaded = [path for arg in args if arg.startswith("--load-extension=")
                      for path in arg.split("=", 1)[1].strip('"').split(",")]
            if not any(_norm(path.strip('"')) == _norm(str(folder)) for path in loaded):
                continue
            # A URL opened at startup can contain another profile's ID.
            settings = [arg for arg in args if arg.startswith("--") and "=" in arg
                        and "://" not in arg and not arg.startswith("--load-extension=")]
            matches = [key for profile, key in expected.items()
                       if any(re.search(r"(?<![a-zA-Z0-9])" + re.escape(profile) + r"(?![a-zA-Z0-9])", arg)
                              for arg in settings)]
            if len(matches) != 1 or matches[0] in found:
                return {}
            found[matches[0]] = [proc.pid, proc.create_time()]
    except (psutil.Error, OSError, ValueError):
        return {}
    return found if len(found) == len(windows) else {}


def _bit_request(profile_id: str, base_url: str, *, opening: bool) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", profile_id):
        return "failed"
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost"):
        return "failed"
    try:
        with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
            path = "/browser/open" if opening else "/browser/close"
            body = {"id": profile_id}
            if opening:
                body.update(queue=True, newPageUrl="https://www.douyin.com/")
            response = client.post(base_url.rstrip("/") + path, json=body)
        if response.status_code != 200:
            return "unknown"
        success = response.json().get("success")
        if success is True:
            return "started" if opening else "closing"
        return "failed" if success is False else "unknown"
    except (httpx.HTTPError, OSError, ValueError, AttributeError):
        return "unknown"


def open_bit_window(profile_id: str, base_url: str = "http://127.0.0.1:54345") -> str:
    return _bit_request(profile_id, base_url, opening=True)


def close_bit_window(profile_id: str) -> str:
    return _bit_request(profile_id, "http://127.0.0.1:54345", opening=False)


def collector_windows(base_url: str, token: str) -> tuple[list | None, str]:
    """Fetch existing collector heartbeats without following redirects."""
    parsed = urlsplit(base_url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or not token or any(c in token for c in "\r\n\x00")):
        return None, "配置错误"
    try:
        with httpx.Client(timeout=5, trust_env=False, follow_redirects=False) as client:
            response = client.get(base_url.rstrip("/") + "/api/v1/collection/windows",
                                  headers={"Authorization": "Bearer " + token})
        if response.status_code in (401, 403):
            return None, "权限异常"
        if response.status_code != 200:
            return None, "连接异常"
        payload = response.json()
        rows = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return None, "状态未确认"
        return rows, ""
    except (httpx.HTTPError, OSError, ValueError, AttributeError):
        return None, "连接异常"


def collector_status(base_url: str, token: str, browser_id: str) -> str:
    """Reuse the existing Operations collector heartbeat; no browser is controlled."""
    rows, error = collector_windows(base_url, token)
    if rows is None:
        return error
    matches = [row for row in rows if isinstance(row, dict) and row.get("browserId") == browser_id]
    if not matches:
        return "未发现"
    if len(matches) != 1:
        return "标识重复"
    row = matches[0]
    if row.get("online") is False:
        return "心跳中断"
    if row.get("online") is not True:
        return "状态未确认"
    return {"busy": "工作中", "ready": "在线", "paused": "已暂停", "setup": "待配置"}.get(row.get("state"), "在线")


def collector_recovery_status(base_url: str, token: str, browser_id: str) -> tuple[str, bool]:
    """Only an explicit idle indication from Operations permits window opening."""
    rows, error = collector_windows(base_url, token)
    if rows is None:
        return error, False
    matches = [row for row in rows if isinstance(row, dict) and row.get("browserId") == browser_id]
    if len(matches) != 1:
        return ("未发现" if not matches else "标识重复"), False
    row = matches[0]
    if row.get("online") is True:
        return {"busy": "工作中", "ready": "在线", "paused": "已暂停", "setup": "待配置"}.get(row.get("state"), "在线"), False
    if row.get("online") is not False:
        return "状态未确认", False
    if row.get("hasActiveTask") is not False:
        return "心跳中断 · 任务待核查", False
    return "心跳中断", True
