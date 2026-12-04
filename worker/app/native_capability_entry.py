"""Frozen, pipe-only skill host entry point. It is not a Worker service."""
import sys

from app.native_capability_host import main


if sys.argv[1:] == ['--check-runtime-imports']:
    from app import douyin_marketing_transport  # Verify the packaged host includes the marketing transport.
    raise SystemExit(0)
if sys.argv[1:] == ['--native-capability-host']:
    raise SystemExit(main())
raise SystemExit(2)
