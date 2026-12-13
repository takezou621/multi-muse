#!/bin/bash
# ユーザローカルインストール（pacman を使わず ~/.local へ置く）。
# 実行はユーザの明示的な意思で行うこと。アンインストール手順は README 参照。
#
# MULTIMUSE_INSTALL_ROOT=<dir> を指定すると <dir>/share/multimuse-app, <dir>/bin,
# <dir>/share/applications に置く（verify.sh のインストール検証用。実環境は汚さない）。
set -eu

OMARCHY_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
if [ -n "${MULTIMUSE_INSTALL_ROOT:-}" ]; then
  DEST_SHARE="$MULTIMUSE_INSTALL_ROOT/share/multimuse-app"
  DEST_BIN="$MULTIMUSE_INSTALL_ROOT/bin"
  DEST_DESKTOP="$MULTIMUSE_INSTALL_ROOT/share/applications"
else
  # 注意: $XDG_DATA_HOME/multimuse はセッション（ログイン状態）の置き場なので使わない
  DEST_SHARE="${XDG_DATA_HOME:-$HOME/.local/share}/multimuse-app"
  DEST_BIN="${HOME}/.local/bin"
  DEST_DESKTOP="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
fi

case "$DEST_SHARE" in
  *'|'*|*'&'*|*'\'*) echo "!! インストール先に使えない文字を含みます: $DEST_SHARE" >&2; exit 1 ;;
esac

echo "install: $DEST_SHARE"
install -d "$DEST_SHARE" "$DEST_BIN" "$DEST_DESKTOP"
# パッケージ本体のみ置く（古い版の残骸を避けるため multimuse/ は入れ替える）
rm -rf "$DEST_SHARE/multimuse"
cp -a "$OMARCHY_DIR/multimuse" "$DEST_SHARE/"
find "$DEST_SHARE/multimuse" -name '__pycache__' -type d -prune -exec rm -rf {} +
# ランチャーには実インストール先を埋め込む（~/.local/bin/.. には multimuse/ がないため）
# multimuse-ctl（制御 CLI）も同じ方法で置く
for launcher in multimuse multimuse-ctl; do
  sed "s|@MULTIMUSE_INSTALLED_HOME@|$DEST_SHARE|" "$OMARCHY_DIR/bin/$launcher" > "$DEST_BIN/$launcher.tmp"
  chmod 755 "$DEST_BIN/$launcher.tmp"
  mv "$DEST_BIN/$launcher.tmp" "$DEST_BIN/$launcher"
  echo "installed: $DEST_BIN/$launcher"
done
install -m644 "$OMARCHY_DIR/packaging/multimuse.desktop" "$DEST_DESKTOP/multimuse.desktop"
echo "desktop entry: $DEST_DESKTOP/multimuse.desktop"

# GStreamer の必須シンク要素の確認（無いと WebKitGTK が異常終了する）。
# 警告だけ出してインストール自体は成功させる。gst-inspect-1.0 が無い環境でも落ちない。
if command -v gst-inspect-1.0 >/dev/null 2>&1; then
  missing=""
  for elem in autoaudiosink autovideosink; do
    if ! gst-inspect-1.0 "$elem" >/dev/null 2>&1; then
      missing="$missing $elem"
    fi
  done
  if [ -n "$missing" ]; then
    echo "!! 注意: GStreamer 要素が見つかりません:$missing"
    echo "   このままでは WebKitGTK の Web プロセスが異常終了する可能性があります。"
    echo "   multi-muse はメディアを無効化して起動します（通知と履歴は通常どおり使えます）。"
    echo "   対処: sudo pacman -S --needed gst-plugins-good gst-plugins-base gst-plugins-bad"
  else
    echo "ok: autoaudiosink / autovideosink が利用できます"
  fi
else
  echo "注意: gst-inspect-1.0 が見つからないため GStreamer 要素の確認をスキップしました"
  echo "      対処: sudo pacman -S --needed gst-plugins-good gst-plugins-base gst-plugins-bad"
fi

echo
echo "アンインストール:"
echo "  rm -rf '$DEST_SHARE' '$DEST_BIN/multimuse' '$DEST_BIN/multimuse-ctl' '$DEST_DESKTOP/multimuse.desktop'"
echo "  （セッション/履歴は \$XDG_DATA_HOME/multimuse 等に残ります。消す場合は手動で。）"
