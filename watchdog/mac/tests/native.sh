#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
# Resolve /var -> /private/var on hosted runners before applying the same strict path checks.
export TMPDIR="$(cd "${TMPDIR:?}" && pwd -P)"
/usr/bin/python3 -B tests/test_collector.py -v
/usr/bin/python3 -B tests/test_resources.py -v
export CLANG_MODULE_CACHE_PATH="$TMPDIR/modules"
export SIYU_TEST_HOME="$(mktemp -d "$TMPDIR/guard-test.XXXXXXXX")"
xcrun swiftc -D TESTING -swift-version 5 -import-objc-header Monitor.h State.swift Supervisor.swift Collector.swift tests/main.swift -o "$SIYU_TEST_HOME/test-agent"
xcrun clang -framework AppKit tests/client.m -o "$SIYU_TEST_HOME/test-client"
"$SIYU_TEST_HOME/test-agent"
