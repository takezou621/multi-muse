#!/bin/bash
# 検証一式（設計 §7）。テスト用データは必ず /tmp 直下の一時ディレクトリに作る。
# 使い方: omarchy/scripts/verify.sh [--with-smoke]
#   --with-smoke: 実 Wayland セッションで GUI 起動スモークも実行する
set -u

OMARCHY_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
REPO_DIR="$(dirname -- "$OMARCHY_DIR")"
cd "$OMARCHY_DIR"

# WebKitGTK の DMABUF/GL 描画問題の既定回避（bin/multimuse と同じ既定。S8/R6）
export WEBKIT_DISABLE_DMABUF_RENDERER="${WEBKIT_DISABLE_DMABUF_RENDERER:-1}"
# 検証中の実 Issue 誤送信を防ぐ（送信経路の検証は MULTIMUSE_GH_BIN でモックに差し替える）
export MULTIMUSE_CRASH_REPORT=off

FAIL=0
step() { printf '\n==== %s ====\n' "$1"; }
check() { if [ "$1" -ne 0 ]; then FAIL=1; echo "!! FAIL: $2"; fi; }

step "0. gi import（WebKit2 4.1 / Gtk 3）"
python3 - <<'EOF'
import gi
gi.require_version("WebKit2", "4.1")
gi.require_version("Gtk", "3.0")
from gi.repository import WebKit2, Gtk
print(f"WebKit2 {WebKit2.get_major_version()}.{WebKit2.get_minor_version()}.{WebKit2.get_micro_version()} / Gtk {Gtk.get_major_version()}.{Gtk.get_minor_version()}")
EOF
check $? "gi import"

step "1. extract_js --check（Swift 正本と生成物の一致）"
python3 tools/extract_js.py --check
check $? "extract_js --check"

step "2. 単体テスト（core / 生成物 / 静的検査）"
python3 -m unittest discover -s tests -v 2>&1 | tail -5
check ${PIPESTATUS[0]} "unittest"

step "2b. シェルスクリプト構文（launcher / install-local / verify）"
sh -n bin/multimuse && sh -n bin/multimuse-ctl && bash -n packaging/install-local.sh && bash -n scripts/verify.sh
check $? "shell syntax"

step "3. テスト用データディレクトリ作成"
WORK="$(mktemp -d /tmp/mm-selftest-XXXXXX)"
case "$WORK" in
  /tmp/mm-selftest-*) ;;
  *) echo "!! mktemp が /tmp 外を返しました: $WORK"; exit 1 ;;
esac
echo "WORK=$WORK"
export MULTIMUSE_DATA_DIR="$WORK/testdata"

step "3b. インストール結果の起動（install-local.sh を \$WORK/install に配置 → 別 cwd で --version）"
INSTALL_ROOT="$WORK/install"
MULTIMUSE_INSTALL_ROOT="$INSTALL_ROOT" bash packaging/install-local.sh >/dev/null
check $? "install-local"
# リポジトリ経由で import できないよう PYTHONPATH を空にし、/ から起動する
VERSION_OUT="$(cd / && env -u PYTHONPATH -u MULTIMUSE_HOME "$INSTALL_ROOT/bin/multimuse" --version 2>&1)"
RC=$?
echo "$VERSION_OUT"
case "$VERSION_OUT" in
  *"($INSTALL_ROOT/share/multimuse-app/multimuse)"*) [ "$RC" -eq 0 ] ;;
  *) false ;;
esac
check $? "installed launcher --version（インストール先から読み込むこと）"
if grep -q '@MULTIMUSE_INSTALLED_HOME@' "$INSTALL_ROOT/bin/multimuse"; then
  echo "!! ランチャーにインストール先が埋め込まれていません"; FAIL=1
fi
# 制御 CLI: インストール先から読み込めること・アプリ未起動なら終了コード 3（接続不能）
CTL_OUT="$(cd / && env -u PYTHONPATH -u MULTIMUSE_HOME MULTIMUSE_CONTROL_DIR="$WORK/no-app" \
  "$INSTALL_ROOT/bin/multimuse-ctl" status 2>/dev/null)"
CTL_RC=$?
echo "multimuse-ctl status（アプリ未起動）: exit=$CTL_RC"
[ "$CTL_RC" -eq 3 ] && printf '%s' "$CTL_OUT" | python3 -c 'import json,sys; assert json.load(sys.stdin)["exit_code"] == 3'
check $? "installed multimuse-ctl（未起動で終了コード 3 と JSON）"
# relay はローカルソケットを使わない: gh が無ければ GitHub に触れず終了コード 3（GH_MISSING）
RELAY_OUT="$(cd / && env -u PYTHONPATH -u MULTIMUSE_HOME MULTIMUSE_GH_BIN="$WORK/no-gh" \
  "$INSTALL_ROOT/bin/multimuse-ctl" relay send --from 2 --to 3 'verify' 2>/dev/null)"
RELAY_RC=$?
echo "multimuse-ctl relay send（gh なし）: exit=$RELAY_RC"
[ "$RELAY_RC" -eq 3 ] && printf '%s' "$RELAY_OUT" | python3 -c 'import json,sys; assert json.load(sys.stdin)["error"]["code"] == "GH_MISSING"'
check $? "installed multimuse-ctl relay（gh なしで終了コード 3 と JSON）"
if grep -q '@MULTIMUSE_INSTALLED_HOME@' "$INSTALL_ROOT/bin/multimuse-ctl"; then
  echo "!! multimuse-ctl にインストール先が埋め込まれていません"; FAIL=1
fi
if [ "${1:-}" = "--with-smoke" ]; then
  WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" \
    bash -c 'cd / && env -u PYTHONPATH timeout 60 "$1" --smoke-seconds 4' _ "$INSTALL_ROOT/bin/multimuse"
  check $? "installed launcher smoke"
fi

step "4. モック JS セルフテスト（L2: OffscreenWindow + 実 WebKitGTK）"
LAUNCH=(python3 -m multimuse --selftest-js)
if command -v timeout >/dev/null 2>&1; then LAUNCH=(timeout 120 "${LAUNCH[@]}"); fi
WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" "${LAUNCH[@]}"
check $? "selftest-js"

step "4b. 到達確認の時間計測セルフテスト（モック + 本番と同じ DeliveryTiming、設計 §7.2）"
LAUNCH=(python3 -m multimuse --selftest-delivery)
if command -v timeout >/dev/null 2>&1; then LAUNCH=(timeout 300 "${LAUNCH[@]}"); fi
WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" "${LAUNCH[@]}"
check $? "selftest-delivery"

step "5. セッション分離 write → read（L3: 別プロセスで永続化を実証）"
WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" timeout 120 python3 -m multimuse --selftest-isolation write
check $? "isolation write"
WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" timeout 120 python3 -m multimuse --selftest-isolation read
check $? "isolation read"

if [ "${1:-}" = "--with-smoke" ]; then
  step "6. GUI 起動スモーク（実 Wayland・数秒で自ら終了）"
  WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" \
    timeout 60 python3 -m multimuse --smoke-seconds 6
  check $? "smoke"
fi

step "7. 掃除"
case "$WORK" in
  /tmp/mm-selftest-*) rm -rf "$WORK" && echo "removed $WORK" ;;
  *) echo "!! 予期しないパスは削除しない: $WORK"; FAIL=1 ;;
esac

if [ "$FAIL" -eq 0 ]; then
  echo; echo "verify: ALL PASS"
else
  echo; echo "verify: FAILURES PRESENT"
fi
exit "$FAIL"
