#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
out=$1
app="$out/思余管家.app"
test ! -e "$app"
mkdir -p "$app/Contents/Helpers" "$app/Contents/MacOS" "$app/Contents/Resources"
export CLANG_MODULE_CACHE_PATH="$TMPDIR/modules"
xcrun swiftc -O -swift-version 5 -target arm64-apple-macos13.0 -import-objc-header Monitor.h \
  main.swift State.swift Supervisor.swift Collector.swift -o "$app/Contents/MacOS/SiyuManager"
helper="$app/Contents/Helpers/BrowserCare"
xcrun swiftc -O -swift-version 5 -parse-as-library -target arm64-apple-macos13.0 BrowserCare.swift -o "$helper"
codesign -s - --identifier cn.siyu.manager.browser-care --timestamp=none "$helper"
cp Info.plist "$app/Contents/"
cp release.py collector.py resources.py publisher.pem "$app/Contents/Resources/"
codesign -s - --identifier cn.siyu.manager.mac --timestamp=none "$app"
codesign --verify --deep --strict "$app"
version=$(plutil -extract CFBundleShortVersionString raw Info.plist)
ditto -c -k --keepParent --norsrc "$app" "$out/SiyuManager-$version-arm64.zip"
