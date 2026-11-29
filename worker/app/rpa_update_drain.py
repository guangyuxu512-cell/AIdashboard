"""A short-lived, local request to drain work before switching the RPA app."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time

from app.local_config import write_json_atomic

_NONCE = re.compile(r"[0-9a-f]{32}\Z")
_MAX_LEASE_MS = 10 * 60 * 1000


class RpaUpdateDrain:
    def __init__(self, runtime_root: Path) -> None:
        self.directory = runtime_root / "rpa-app-update"

    def requested(self) -> str | None:
        """Ignore absent, invalid or expired requests so work cannot be stuck."""
        try:
            path = self.directory / "drain-request.json"
            if path.is_symlink() or path.stat().st_size > 2048:
                return None
            request = json.loads(path.read_text(encoding="utf-8"))
            now = int(time.time() * 1000)
            if (not isinstance(request, dict) or set(request) != {"nonce", "expires_ms"}
                    or not isinstance(request["nonce"], str) or not _NONCE.fullmatch(request["nonce"])
                    or type(request["expires_ms"]) is not int
                    or not now < request["expires_ms"] <= now + _MAX_LEASE_MS):
                return None
            return request["nonce"]
        except (OSError, ValueError, TypeError, UnicodeError):
            return None

    def acknowledge(self, nonce: str) -> bool:
        # Re-read to avoid acknowledging a request that expired or was replaced.
        if self.requested() != nonce:
            return False
        try:
            write_json_atomic(self.directory / "drain-ack.json", {
                "nonce": nonce, "pid": os.getpid(), "observed_ms": int(time.time() * 1000),
            })
            return True
        except OSError:
            return False
