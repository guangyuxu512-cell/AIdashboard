"""Release host adapter for gate.py run. It signs bytes, never sends a signing key to the Mac."""
import json
import re
import subprocess
import time
from pathlib import Path
from zipfile import ZipFile

from release import APPS, digest


def seal(output, *, channel, version, commit, previous, target, machine, pid=0, observed=0):
    """Inputs come from this Mac's independent preflight and the verified app bundle manifest."""
    if ((channel not in APPS and channel != "collector") or not re.fullmatch(r"\d+\.\d+\.\d+", version)
            or not re.fullmatch("[0-9a-f]{16}", machine) or not re.fullmatch("[a-f0-9]{40}", commit)
            or not all(re.fullmatch("[a-f0-9]{64}", v) for v in (previous, target)) or previous == target
            or pid < 0 or (pid and not 0 <= time.time() - observed < 60)):
        raise ValueError("Invalid or stale Mac identity")
    output.mkdir(parents=True, exist_ok=False)
    ticket = dict(schema=1, channel=channel, device=machine, previous=previous, next=target, commit=commit,
                  idlePid=pid, idleAt=observed, expires=int(time.time()) + 900)
    archive = output / ("MacActivate-" + channel + "-" + version + ".zip")
    with ZipFile(archive, "x") as z:
        z.writestr("activate.json", json.dumps(ticket, sort_keys=True))
    script = Path.home() / ".codex/protected-release/sign-release-v1.ps1"
    subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-File", script,
                    "-Product", "siyu-watchdog", "-Version", version, "-Revision", commit,
                    "-Artifact", archive, "-ApprovedSha256", digest(archive),
                    "-Directory", output, "-InstallHash", target], check=True)
    return archive
