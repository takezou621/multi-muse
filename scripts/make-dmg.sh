#!/bin/bash
# MultiMuse.app から DMG インストーラーを作る。
# 使い方: scripts/make-dmg.sh   (SIGN_IDENTITY=... は build-app.sh へそのまま渡る。
#         指定した場合は DMG 本体もその証明書で署名する)
set -euo pipefail
cd "$(dirname "$0")/.."

APP="build/MultiMuse.app"
VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' Support/Info.plist)"
DMG="dist/multi-muse-$VERSION.dmg"

echo "== build .app =="
scripts/build-app.sh

echo "== stage =="
mkdir -p dist
WORK="$(mktemp -d dist/make-dmg.XXXXXX)"
STAGING="$WORK/staging"
TMP_DMG="$WORK/$(basename "$DMG")"
trap 'rm -rf "$WORK"' EXIT
mkdir "$STAGING"
ditto "$APP" "$STAGING/MultiMuse.app"
codesign --verify --strict "$STAGING/MultiMuse.app"
ln -s /Applications "$STAGING/Applications"

echo "== hdiutil create =="
hdiutil create -volname "multi-muse $VERSION" -srcfolder "$STAGING" -format UDZO "$TMP_DMG"

if [ -n "${SIGN_IDENTITY:-}" ]; then
  echo "== codesign DMG ($SIGN_IDENTITY) =="
  codesign --sign "$SIGN_IDENTITY" "$TMP_DMG"
fi

echo "== hdiutil verify =="
hdiutil verify "$TMP_DMG"

mv -f "$TMP_DMG" "$DMG"

echo "DMG: $DMG"
echo "Size: $(du -h "$DMG" | cut -f1)"
echo "SHA256: $(shasum -a 256 "$DMG" | cut -d' ' -f1)"
