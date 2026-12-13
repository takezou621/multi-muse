#!/bin/bash
# 検証一式: ビルド + 単体テスト + .app 組み立て + スナップショット/自己テスト実行。
set -euo pipefail
cd "$(dirname "$0")/.."

run_with_timeout() {
  local secs="$1"; shift
  # GNU/BSD timeout があればそれを使う（監視プロセスが残らない）
  if command -v timeout >/dev/null 2>&1; then
    timeout "$secs" "$@"
    return $?
  fi
  if command -v gtimeout >/dev/null 2>&1; then
    gtimeout "$secs" "$@"
    return $?
  fi
  "$@" &
  local pid=$!
  ( sleep "$secs"; kill -TERM "$pid" 2>/dev/null ) &
  local watcher=$!
  set +e
  wait "$pid"
  local rc=$?
  set -e
  kill "$watcher" 2>/dev/null || true
  pkill -P "$watcher" 2>/dev/null || true
  wait "$watcher" 2>/dev/null || true
  return "$rc"
}

echo "== swift build =="
swift build

echo "== swift test (core) =="
swift test --filter MultiMuseCoreTests

echo "== swift test (webkit mock) =="
if ! swift test --filter MockChatWebViewTests; then
  echo "FAIL: WKWebView モックテストが失敗しました"
  exit 1
fi

echo "== build-app.sh =="
scripts/build-app.sh
APP="build/MultiMuse.app"
BIN="$APP/Contents/MacOS/MultiMuse"

echo "== codesign identity check =="
codesign -dv "$APP" 2>&1 | grep -E "Identifier=com.multimuse.app" || { echo "FAIL: bundle id"; exit 1; }

echo "== snapshot run (pane screenshots without screen recording permission) =="
rm -rf /tmp/mm-verify && mkdir -p /tmp/mm-verify
run_with_timeout 90 "$BIN" -MMSnapshotDir /tmp/mm-verify -MMQuitAfterSnapshot YES || true
ls -l /tmp/mm-verify || true
missing=0
for n in 1 2 3 4; do
  if [ -f "/tmp/mm-verify/pane$n.png" ]; then
    sips -g pixelWidth -g pixelHeight "/tmp/mm-verify/pane$n.png" >/dev/null
    echo "pane$n.png OK"
  else
    echo "FAIL: /tmp/mm-verify/pane$n.png がありません"
    missing=1
  fi
done
if [ -f /tmp/mm-verify/window-chrome.png ]; then
  echo "window-chrome.png OK（ラベルバー + ブロードキャストバー + ペイン領域のレイアウト証拠）"
else
  echo "FAIL: /tmp/mm-verify/window-chrome.png がありません"
  missing=1
fi
[ "$missing" -eq 0 ] || exit 1

echo "== selftest: data store isolation (write then read) =="
run_with_timeout 90 "$BIN" -MMSnapshotDir /tmp/mm-verify -MMSelfTest write
run_with_timeout 90 "$BIN" -MMSnapshotDir /tmp/mm-verify -MMSelfTest read
test -f /tmp/mm-verify/selftest.json || { echo "FAIL: selftest.json がありません"; exit 1; }
cat /tmp/mm-verify/selftest.json

echo "== selftest: JS mock (injection / probe / extraction) =="
run_with_timeout 90 "$BIN" -MMSelfTestJS builtin

echo "== selftest: delivery loop timing (mock + production timing) =="
run_with_timeout 300 "$BIN" -MMSelfTestDelivery builtin

echo "== verify.sh done =="
