import sys

from siyu_guard.guard import daemon, sentinel
from siyu_guard.storage import data_root

if sys.argv[1:2] == ["--bind-listing-diagnostic"]:
    from siyu_guard.listing_diagnostic import bind_diagnostic_target
    raise SystemExit(0 if len(sys.argv) == 7 and bind_diagnostic_target(data_root(), *sys.argv[2:]) else 1)
if sys.argv[1:] == ["--daemon"]:
    raise SystemExit(daemon(data_root()))
if sys.argv[1:] == ["--sentinel"]:
    raise SystemExit(sentinel(data_root()))

from siyu_guard.ui import main
main()
