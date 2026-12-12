"""ダウンロード処理（DownloadCoordinator.swift の移植 + 履歴/通知）。

- ペインごとに Context が別なので ctx の download-started でペインを一意に特定できる。
- decide-destination で unique_destination（処理中の予約パスも衝突判定に含める）。
- 完了・失敗はラベルバー表示 + 通知 + 履歴（download 種別）。
- WebKit は失敗時にも failed の後で finished を出すので、failed を見たエントリは
  finished で成功として記録しない。
- 保存先: XDG DOWNLOAD（settings で差し替え可、テスト時は $MULTIMUSE_DATA_DIR/downloads）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("GLib", "2.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, WebKit2  # noqa: E402

from ..core.download_naming import unique_destination
from ..core.history import HistoryRecord


def path_from_uri(uri: Optional[str]) -> Optional[Path]:
    """file:// URI をパスへ（%20 等をデコード）。file 以外・不正なら None。"""
    if not uri:
        return None
    try:
        filename, _host = GLib.filename_from_uri(uri)
    except Exception:
        return None
    return Path(filename) if filename else None


@dataclass
class _Entry:
    download: object          # id() の再利用を防ぐため参照を保持する
    pane: object
    destination: Optional[Path] = None
    failed: bool = False


class DownloadCoordinator:
    def __init__(self, downloads_dir: Path,
                 on_status: Callable[[object, str], None],
                 on_finished: Optional[Callable[[object, Path, bool, str | None], None]] = None):
        """on_status(pane, message) / on_finished(pane, path, ok, error)。
        on_finished は履歴・通知のために window 側から渡される。"""
        self.downloads_dir = downloads_dir
        self.on_status = on_status
        self.on_finished = on_finished
        # 処理中のダウンロードだけを持つ（finished で必ず取り除く）
        self._entries: dict[int, _Entry] = {}

    def attach_context(self, context: WebKit2.WebContext, pane: object) -> None:
        """ペインの Context に download-started を接続する（ペイン帰属が明確）。"""
        context.connect("download-started", lambda ctx, download: self.register(download, pane))

    def register(self, download: WebKit2.Download, pane: object) -> None:
        download.connect("decide-destination", self._on_decide_destination, pane)
        download.connect("failed", self._on_failed, pane)
        download.connect("finished", self._on_finished, pane)
        self._entries[id(download)] = _Entry(download=download, pane=pane)

    def reserved_paths(self) -> frozenset[Path]:
        return frozenset(e.destination for e in self._entries.values()
                         if e.destination is not None)

    def _on_decide_destination(self, download, suggested: str, pane) -> bool:
        directory = self.downloads_dir
        directory.mkdir(parents=True, exist_ok=True)
        destination = unique_destination(
            directory, suggested,
            exists=lambda path: path.exists(),
            in_flight=self.reserved_paths())
        entry = self._entries.get(id(download))
        if entry is None:
            entry = _Entry(download=download, pane=pane)
            self._entries[id(download)] = entry
        entry.destination = destination
        self.on_status(pane, f"保存中… {destination.name}")
        download.set_allow_overwrite(False)
        download.set_destination(destination.as_uri())
        return True

    def _on_failed(self, download, error, pane) -> None:
        entry = self._entries.get(id(download))
        if entry is not None:
            entry.failed = True
        path = entry.destination if entry and entry.destination else Path()
        message = getattr(error, "message", None) or str(error)
        self.on_status(pane, f"ダウンロード失敗: {message}")
        if self.on_finished is not None:
            self.on_finished(pane, path, False, message)

    def _on_finished(self, download, pane) -> None:
        entry = self._entries.pop(id(download), None)
        if entry is not None and entry.failed:
            return   # failed で記録済み（成功として二重記録しない）
        path = entry.destination if entry is not None else None
        if path is None:
            try:
                path = path_from_uri(download.get_destination())
            except Exception:
                path = None
        if path is None:
            return
        self.on_status(pane, f"保存完了: {path.name}")
        if self.on_finished is not None:
            self.on_finished(pane, path, True, None)


def make_history_recorder(stores, notifier=None) -> Callable[[object, Path, bool, Optional[str]], None]:
    """ダウンロード結果を履歴 + 通知に残すコールバックを作る。"""

    def record(pane, path: Path, ok: bool, error: Optional[str]) -> None:
        name = path.name if path.name else "download"
        stores.history_append(HistoryRecord.make_download(
            filename=name, path=str(path) if path.name else "", ok=ok, error=error))
        if notifier is not None:
            label = getattr(getattr(pane, "config", None), "label", "")
            if ok:
                notifier.send(f"{label} ダウンロード完了", f"{name} を保存しました")
            else:
                notifier.send(f"{label} ダウンロード失敗", error or name)
    return record
