"""PyInstaller entry point for the GUI and the independent daemon."""
import sys

if sys.argv[1:] == ["--apply-guard-update"]:
    from siyu_guard.self_update import apply
    from siyu_guard.storage import data_root
    raise SystemExit(apply(data_root()))

if sys.argv[1:2] == ["--bind-guard-release"]:
    from pathlib import Path
    from siyu_guard.self_update import pin
    from siyu_guard.storage import data_root
    raise SystemExit(0 if len(sys.argv) == 3 and pin(data_root(), Path(sys.argv[2])) else 1)

if sys.argv[1:2] == ["--bind-collector-release"]:
    from siyu_guard.collector_update import bind_cli
    from siyu_guard.storage import data_root
    raise SystemExit(bind_cli(data_root(), sys.argv[2:]))

if sys.argv[1:2] == ["--bind-listing-diagnostic"]:
    from siyu_guard.listing_diagnostic import bind_diagnostic_target
    from siyu_guard.storage import data_root
    raise SystemExit(0 if len(sys.argv) == 8 and bind_diagnostic_target(data_root(), *sys.argv[2:]) else 1)

if sys.argv[1:] == ["--self-check"]:
    import httpx
    import psutil
    import tkinter
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from app.local_config import WindowsDpapiTokenProtector
    from siyu_guard.guard import Guard
    from siyu_guard.execution_logs import drain
    from siyu_guard.reporting import report_once
    from siyu_guard.ui import ReportConnection
    assert httpx and psutil and tkinter and Ed25519PublicKey and WindowsDpapiTokenProtector and Guard and report_once and drain and ReportConnection
    raise SystemExit(0)

if sys.argv[1:] == ["--daemon"]:
    from siyu_guard.guard import daemon
    from siyu_guard.storage import data_root
    raise SystemExit(daemon(data_root()))

if sys.argv[1:] == ["--sentinel"]:
    from siyu_guard.guard import sentinel
    from siyu_guard.storage import data_root
    raise SystemExit(sentinel(data_root()))

if sys.argv[1:] == ["--register-autostart"]:
    from siyu_guard.autostart import enable_autostart
    enable_autostart()
    raise SystemExit(0)

from siyu_guard.ui import main
main()
