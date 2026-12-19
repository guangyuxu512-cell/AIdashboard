"""Reuse the reporting spool and the last authenticated watchdog destination."""
import sys
import threading
import time
from pathlib import Path

import httpx

from siyu_guard.storage import read_json, write_json

if not getattr(sys, "frozen", False):
    sys.path.append(str(Path(__file__).resolve().parents[2] / "backend/app"))
from siyu_log_agent import DEVICE_PATH, DEVICE_SOURCES, LogBuffer, send_record

_active = threading.Lock()


def drain(directory, origin, headers, *, client_factory=httpx.Client, seconds=24):
    end = time.monotonic() + seconds
    buffers = {}
    for source in DEVICE_SOURCES:
        path = directory / (source + "-logs-v1.sqlite3")
        if path.is_file() and not path.is_symlink():
            buffers[source] = LogBuffer(path)
    with client_factory(timeout=4, trust_env=False, follow_redirects=False) as client:
        while buffers and time.monotonic() < end:
            for source, queue in tuple(buffers.items()):
                def send(event):
                    if event.source != source or event.device_id is not None:
                        return 422, None
                    return send_record(client, origin + DEVICE_PATH, headers, event)

                try:
                    if queue.deliver_one(send, int(time.time())):
                        continue
                except Exception:
                    # A locked, incompatible or damaged log file is local to one application.
                    pass
                del buffers[source]


def after_heartbeat(root, origin, headers, enabled):
    folder = root / "execution-v1"
    route = folder / "route.json"
    identity = headers["X-Device-ID"]
    target = {"version": 1, "deviceId": identity if enabled else None}
    if (enabled or route.exists()) and read_json(route, None) != target:
        write_json(route, target)
    if not enabled or not _active.acquire(blocking=False):
        return

    def run():
        try:
            drain(folder / identity, origin, headers)
        finally:
            _active.release()

    try:
        threading.Thread(target=run, name="executor-logs", daemon=True).start()
    except Exception:
        _active.release()
