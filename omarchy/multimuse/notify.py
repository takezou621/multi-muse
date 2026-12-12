"""notify-send の非ブロッキングラッパー（設計 §5.1 / R13）。

- Gio.Subprocess で起動し、UI を止めない。
- 失敗したら一度だけログに残し、以後は通知しない（デーモン不在でも動く）。
- テスト時は MULTIMUSE_NOTIFY_CMD で差し替えできる。
"""

from __future__ import annotations

import os
import shlex
import sys

APP_NAME = "MultiMuse"


class Notifier:
    def __init__(self) -> None:
        self.failed = False
        self.app_name = APP_NAME

    def _command(self, title: str, body: str, urgency: str = "normal") -> list[str] | None:
        override = os.environ.get("MULTIMUSE_NOTIFY_CMD", "")
        if override:
            return shlex.split(override) + [self.app_name, title, body]
        return ["notify-send", "-a", self.app_name, "-u", urgency, "--", title, body]

    def send(self, title: str, body: str, urgency: str = "normal") -> None:
        if self.failed:
            return
        cmd = self._command(title, body, urgency)
        if not cmd:
            return
        try:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio
            Gio.Subprocess.new(cmd, Gio.SubprocessFlags.NONE)
        except Exception as e:   # デーモン不在・gi 未ロード環境
            print(f"notify: 通知に失敗しました（以後通知しません）: {e}",
                  file=sys.stderr)
            self.failed = True
