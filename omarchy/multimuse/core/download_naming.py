"""ダウンロード保存先のユニーク命名（DownloadNaming.swift の移植）。

WebKitGTK の Download は宛先に既存ファイルがあると失敗するため、
必ずユニークなパスを返す。in_flight は処理中の予約パスとの衝突判定に使う。
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable


def unique_destination(directory: Path, suggested: str,
                       exists: Callable[[Path], bool],
                       in_flight: frozenset[Path] | None = None) -> Path:
    """directory 内で suggested が衝突していれば "name (1).ext", "name (2).ext" … を返す。

    suggested はページ由来のためパス区切りを含む可能性がある。
    basename だけでディレクトリ脱出を防ぎ、"." / ".." / 空は "download" に置き換える。
    """
    raw = Path(str(suggested)).name  # lastPathComponent 相当
    if raw in ("", ".", "..", "/"):
        raw = "download"
    name = raw
    base, ext = name, ""
    if "." in name and not name.startswith(".") and not name.endswith("."):
        base, ext = name.rsplit(".", 1)
    in_flight = in_flight or frozenset()

    def candidate(stem: str) -> Path:
        return directory / (f"{stem}.{ext}" if ext else stem)

    def taken(path: Path) -> bool:
        return path in in_flight or exists(path)

    path = candidate(base)
    if not taken(path):
        return path
    n = 1
    while True:
        path = candidate(f"{base} ({n})")
        if not taken(path):
            return path
        n += 1
