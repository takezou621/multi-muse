"""メディアシンク要素の可用性判定（gi 非依存の純粋ロジック）。

WebKitGTK は音声・動画の出力に GStreamer の autoaudiosink / autovideosink を
必要とする。gst-plugins-good が無い環境ではこれらが見つからず、Web プロセスが
SIGABRT で落ちる（約 3 秒周期のクラッシュループになる）。起動時にレジストリを
確認し、無ければ enable-media=False にして縮退動作させる（実測: クラッシュ 0）。

判定そのもの（gi Gst.ElementFactory.find）は web/session.py が行い、結果の
マッピングから enabled / missing / reason を作る純粋部分だけをここに置く。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional

# WebKitGTK が音声・動画シンクの生成に必ず使う要素
REQUIRED_ELEMENTS: tuple[str, ...] = ("autoaudiosink", "autovideosink")

# 不足時の導入コマンド（トラブルシューティング・通知・レポートで共通に使う）
INSTALL_HINT = ("sudo pacman -S --needed gst-plugins-good gst-plugins-base "
                "gst-plugins-bad")

# 判定そのものが例外になったときの安全側（メディア無効）の理由
EVALUATION_FAILED_REASON = (
    "GStreamer 要素の判定中に例外が発生したため、安全側に倒してメディアを無効化しました")


@dataclass(frozen=True)
class MediaGuardResult:
    """メディアガードの判定結果。"""

    enabled: bool
    missing: tuple[str, ...] = field(default_factory=tuple)
    reason: Optional[str] = None  # 無効時の理由（日本語・要素名と導入コマンドを含む）


def evaluation_failed() -> MediaGuardResult:
    """gi が壊れている等で判定自体が失敗したときの安全側の結果。"""
    return MediaGuardResult(enabled=False, missing=(),
                            reason=EVALUATION_FAILED_REASON)


def evaluate(available: Mapping[str, bool]) -> MediaGuardResult:
    """要素名 → 存在可否 のマッピングから判定結果を作る（純粋関数）。

    - 必須要素がすべて揃っていれば enabled=True
    - 1 つでも欠けていれば enabled=False で、理由に不足要素名と導入コマンドを含める
    """
    missing = tuple(name for name in REQUIRED_ELEMENTS
                    if not available.get(name, False))
    if not missing:
        return MediaGuardResult(enabled=True)
    names = "・".join(missing)
    return MediaGuardResult(
        enabled=False, missing=missing,
        reason=f"GStreamer 要素が見つかりません: {names}。{INSTALL_HINT}")
