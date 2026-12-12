"""設定・プリセット・履歴の永続化（macOS 版 Stores.swift + 設計 §6.8）。

- presets.json / settings.json: tmp に書いて fsync → replace の原子的書込。
  ファイルが壊れていたら .broken-<時刻> に退避して既定で起動する。
- history.jsonl: core.history.HistoryStore（追記書込）。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from .core import presets as presets_core
from .core.history import HistoryRecord, HistoryStore
from .paths import AppPaths


def atomic_write(path: Path, text: str) -> None:
    """tmp に書いて fsync → rename で置き換える原子的書込。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + str(os.getpid()))
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def quarantine_broken(path: Path) -> Path | None:
    """壊れたファイルを .broken-<時刻> に退避する。退避先を返す（失敗は None）。"""
    if not path.exists():
        return None
    dest = path.with_name(path.name + ".broken-" + str(int(time.time())))
    try:
        os.replace(path, dest)
        return dest
    except OSError:
        return None


class PresetStore:
    """presets.json の永続化。"""

    def __init__(self, path: Path):
        self.path = path
        self.presets: list[presets_core.Preset] = []
        self.load_quiet: bool = True
        self.load()

    def load(self) -> None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except (FileNotFoundError, IsADirectoryError, PermissionError):
            text = None
        if text is not None:
            loaded = presets_core.decode(text)
            if loaded is None or not loaded:
                quarantine_broken(self.path)
                loaded = None
            if loaded:
                self.presets = loaded
                return
        self.presets = presets_core.defaults()

    def save(self) -> None:
        atomic_write(self.path, presets_core.encode(self.presets))

    @classmethod
    def detached_copy(cls, store: "PresetStore") -> "PresetStore":
        """編集用の作業コピー（ファイルは読まず、Preset も複製する）。"""
        copy = cls.__new__(cls)
        copy.path = store.path
        copy.load_quiet = store.load_quiet
        copy.presets = [presets_core.Preset(id=p.id, text=p.text) for p in store.presets]
        return copy

    def replace_all(self, presets: list[presets_core.Preset]) -> None:
        """作業コピーの内容で置き換える（空なら既定に戻す）。"""
        self.presets = ([presets_core.Preset(id=p.id, text=p.text) for p in presets]
                        or presets_core.defaults())

    def add(self) -> None:
        self.presets.append(presets_core.Preset.new(""))

    def remove_at(self, index: int) -> None:
        if 0 <= index < len(self.presets):
            self.presets.pop(index)
        if not self.presets:
            self.presets = presets_core.defaults()

    def text_for_index(self, index: int) -> str | None:
        if not self.presets:
            return None
        i = min(max(index, 0), len(self.presets) - 1)
        return self.presets[i].text


DEFAULT_SETTINGS: dict[str, Any] = {
    # 外部リンク（muse・認証ホスト以外の target=_blank 等）を既定ブラウザで開く
    "open_external_links_in_browser": True,
    # Safari 系 UA トークンを付与する（規約上グレーのため既定 OFF・設計 R2）
    "user_agent_safari_compat": False,
    # 第三者 Cookie を拒否（Safari と同じ）。iframe 型ログインで問題が出たら ALWAYS に
    "cookie_accept_policy": "no-third-party",
    # グリッドのディバイダー位置（0.15..0.85 にクランプ）
    "grid_col_ratio": 0.5,
    "grid_row_ratio": 0.5,
    # ペインごとの自動転送トグル（既定 OFF）
    "auto_relay": {},
}


class Settings:
    """settings.json の永続化（壊れていたら既定に戻す）。"""

    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, Any] = dict(DEFAULT_SETTINGS)
        try:
            text = path.read_text(encoding="utf-8")
            loaded = json.loads(text)
            if isinstance(loaded, dict):
                for key, value in loaded.items():
                    if key in DEFAULT_SETTINGS:
                        self.data[key] = value
        except (FileNotFoundError, IsADirectoryError, PermissionError,
                ValueError):
            quarantine_broken(path)

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, DEFAULT_SETTINGS.get(key, default))

    def set(self, key: str, value: Any) -> None:
        if key not in DEFAULT_SETTINGS:
            raise KeyError(f"未知の設定キー: {key}")
        self.data[key] = value
        self.save()

    def save(self) -> None:
        atomic_write(self.path, json.dumps(self.data, ensure_ascii=False, indent=1))


class AppStores:
    """アプリ全体で使うストアの束。"""

    def __init__(self, paths: AppPaths):
        self.paths = paths
        self.settings = Settings(paths.settings_file)
        self.presets = PresetStore(paths.presets_file)
        self.history = HistoryStore(paths.history_file)
        self.history.load()   # 既存の履歴を読み込む（壊れた行は無視）

    def history_append(self, record: HistoryRecord) -> None:
        self.history.append(record)
