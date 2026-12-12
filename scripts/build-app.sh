#!/bin/bash
# MultiMuse.app を組み立てて ad-hoc 署名する。
# 使い方: scripts/build-app.sh   (SIGN_IDENTITY=... で自己署名証明書も指定可)
set -euo pipefail
cd "$(dirname "$0")/.."

CONFIGURATION="${CONFIGURATION:-release}"
APP="build/MultiMuse.app"

echo "== swift build -c $CONFIGURATION =="
swift build -c "$CONFIGURATION"
BIN="$(swift build -c "$CONFIGURATION" --show-bin-path)/MultiMuse"

echo "== assemble $APP =="
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/MultiMuse"
cp Support/Info.plist "$APP/Contents/Info.plist"
cp Support/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
printf 'APPL????' > "$APP/Contents/PkgInfo"
plutil -lint "$APP/Contents/Info.plist"

echo "== codesign (ad-hoc) =="
codesign --force --sign "${SIGN_IDENTITY:--}" --entitlements Support/MultiMuse.entitlements --timestamp=none "$APP"
codesign --verify --strict --verbose=2 "$APP"

echo "Built: $APP"
