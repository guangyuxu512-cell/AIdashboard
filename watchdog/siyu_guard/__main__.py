import sys

from siyu_guard.guard import daemon, sentinel
from siyu_guard.storage import data_root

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
    raise SystemExit(bind_cli(data_root(), sys.argv[2:]))

if sys.argv[1:2] == ["--bind-listing-diagnostic"]:
    from siyu_guard.listing_diagnostic import bind_diagnostic_target
    raise SystemExit(0 if len(sys.argv) == 8 and bind_diagnostic_target(data_root(), *sys.argv[2:]) else 1)
if sys.argv[1:] == ["--daemon"]:
    raise SystemExit(daemon(data_root()))
if sys.argv[1:] == ["--sentinel"]:
    raise SystemExit(sentinel(data_root()))

from siyu_guard.ui import main
main()
