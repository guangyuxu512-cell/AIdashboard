"""Report health independently; never send local paths or account/session data."""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from siyu_guard import __version__
from siyu_guard.storage import InstanceLock, read_json, write_json

_KINDS = {"process", "task_app", "rpa", "worker", "sourcing", "bit", "service", "plugin", "listing", "listing_window"}
_LISTING_STATES = {"valid", "expired", "needs_verification", "unknown"}
_ID = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
_MAX_SEQUENCE = 2**63 - 1
_LISTING_PENDING_PROCESS = {
    "运行中 · 结果待核查": "running",
    "工作中 · 结果待核查": "busy",
    "已退出 · 任务状态待核查": "offline",
    "诊断运行中 · 待核查": "diagnostic",
    "等待恢复 · 任务待核查": "starting",
    "等待重试 · 任务待核查": "starting",
    "启动中 · 任务待核查": "starting",
    "启动失败 · 任务待核查": "error",
}


def report_sequence(root: Path) -> int | None:
    path = root / "report-sequence.json"
    if not path.exists():
        return 0
    row = read_json(path, None)
    if (isinstance(row, dict) and type(row.get("version")) is int and row["version"] == 1
            and type(row.get("sequence")) is int and 0 <= row["sequence"] <= _MAX_SEQUENCE):
        return row["sequence"]
    return None


def next_report_sequence(root: Path, *, clock=time.time_ns) -> int | None:
    """Durably allocate a monotonic sequence before starting an HTTP request."""
    try:
        with InstanceLock(root, "report-sequence.lock") as acquired:
            if not acquired:
                return None
            previous = report_sequence(root)
            if previous is None:
                return None
            current = clock()
            if type(current) is not int:
                return None
            sequence = max(current, previous + 1)
            if not 1 <= sequence <= _MAX_SEQUENCE:
                return None
            write_json(root / "report-sequence.json", {"version": 1, "sequence": sequence})
            return sequence
    except (OSError, ValueError, OverflowError):
        return None


def health_code(value: str) -> str:
    if value in {"运行中", "运行中 · 接口正常", "在线"}:
        return "running"
    if value in {"工作中", "执行中"}:
        return "busy"
    if value in {"心跳中断", "心跳中断 · 窗口运行中", "未运行", "已安全停止"}:
        return "offline"
    if value in {"连接异常", "运行中 · 接口未确认"}:
        return "network_error"
    if value in {"启动中", "等待恢复", "等待重试"}:
        return "starting"
    if value == "未启用":
        return "disabled"
    if value == "已暂停":
        return "paused"
    if value in {"待配置", "未发现"}:
        return "unconfigured"
    if value in {"启动失败", "检查异常", "配置错误", "凭据不可用", "权限异常", "重复配置", "标识重复"}:
        return "error"
    return "uncertain"


def report_once(root: Path, execution_root: Path, unprotect, *, client_factory=httpx.Client, now=time.time) -> bool:
    # Reuse the execution device binding when available. A standalone guard
    # may instead have its own protected binding, without running Worker.
    own_config = root / "report-config.json"
    config = read_json(own_config if own_config.exists() else execution_root / "config.json", None)
    status = read_json(root / "status.json", None)
    if not isinstance(config, dict) or not isinstance(status, dict):
        return False
    updated = status.get("updated_at")
    if type(updated) not in (int, float) or not 0 <= now() - updated < 40:
        return False
    try:
        origin = str(config["server_url"]).rstrip("/")
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path or parsed.query or parsed.fragment):
            return False
        device_id = str(UUID(str(config["device_id"])))
        token = unprotect(config["device_token_protected"])
        if not token or any(c in token for c in "\r\n\x00"):
            return False
        source = status.get("items")
        if not isinstance(source, list) or len(source) > 1000:
            return False
        items, seen = [], set()
        for row in source:
            if not isinstance(row, dict):
                return False
            item_id, name, kind, state = (row.get(k) for k in ("id", "name", "kind", "state"))
            if (not isinstance(item_id, str) or not _ID.fullmatch(item_id) or item_id in seen
                    or not isinstance(name, str) or not name.strip() or len(name.strip()) > 100
                    or any(ord(c) < 32 or ord(c) == 127 for c in name)
                    or kind not in _KINDS or not isinstance(state, str)):
                return False
            seen.add(item_id)
            if kind == "listing_window":
                if state not in _LISTING_STATES:
                    return False
                item = {"id": item_id, "name": name.strip(), "kind": kind, "state": state}
                if row.get("observed_at") is not None:
                    item["observed_at"] = row["observed_at"]
                items.append(item)
            else:
                item = {"id": item_id, "name": name.strip(), "kind": kind, "state": health_code(state)}
                if kind == "listing" and state in _LISTING_PENDING_PROCESS:
                    item["process_state"] = _LISTING_PENDING_PROCESS[state]
                items.append(item)
        sequence = next_report_sequence(root)
        if sequence is None:
            return False
        with client_factory(timeout=5, trust_env=False, follow_redirects=False) as client:
            url = origin + "/api/v1/worker/watchdog-status"
            headers = {"Authorization": "Bearer " + token, "X-Device-ID": device_id}
            payload = {"version": __version__, "sequence": sequence, "items": items}
            response = client.put(url, headers=headers, json=payload)
            if response.status_code == 422 and any("process_state" in item for item in items):
                # Older receivers reject additional fields before saving. Keep
                # the same sequence and the conservative uncertain state.
                legacy_items = [{key: value for key, value in item.items() if key != "process_state"}
                                for item in items]
                response = client.put(url, headers=headers, json={**payload, "items": legacy_items})
        if response.status_code != 204:
            return False
        try:
            from siyu_guard.execution_logs import after_heartbeat
            after_heartbeat(root, origin, headers, response.headers.get("X-Execution-Logs") == "1")
        except Exception:
            # Logging cannot change a successful heartbeat or stop recovery.
            pass
        if response.headers.get("X-Device-Software") == "1":
            try:
                from siyu_guard.software_manager import schedule
                schedule(root, origin, headers, sequence)
            except Exception:
                pass  # Updates are independent of process supervision and telemetry.
        return True
    except (KeyError, TypeError, ValueError, OSError, httpx.HTTPError):
        return False
    except Exception:
        # DPAPI and local configuration failures must never affect recovery.
        return False


def report_loop(root: Path, execution_root: Path) -> None:
    from app.local_config import WindowsDpapiTokenProtector

    try:
        unprotect = WindowsDpapiTokenProtector().unprotect
    except Exception:
        return
    while not (root / "stopped").exists():
        report_once(root, execution_root, unprotect)
        threading.Event().wait(30)
