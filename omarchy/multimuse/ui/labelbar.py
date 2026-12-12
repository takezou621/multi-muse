"""ペイン上部のラベルバー（LabelBar.swift の移植）。

ラベル+アカウント、状態ドット+状態名、最終アクティビティ時刻、
転送メニュー（手動転送 + 自動転送トグル）、催促（ナッジ）、ホーム、再読み込み。
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import GLib, Gtk, Gdk, Pango  # noqa: E402

from ..core.state import PaneState
from ..panes import ALL_PANES, PaneID, config_for
from ..web.pane import PaneController

STATE_COLORS = {
    PaneState.GENERATING: "#f57900",
    PaneState.IDLE: "#4e9a06",
    PaneState.APPROVAL_WAITING: "#cc0000",
    PaneState.LOGGED_OUT: "#888a85",
    PaneState.UNKNOWN: "#9a9996",
}


class LabelBar(Gtk.Box):
    HEIGHT = 30

    def __init__(self, pane: PaneController, *,
                 on_relay: Callable[[PaneID, PaneID], None],
                 on_auto_relay_toggled: Callable[[PaneID, bool], None],
                 on_nudge_configure: Callable[[PaneID], None],
                 on_home: Callable[[PaneID], None],
                 on_reload: Callable[[PaneID], None],
                 on_status_clicked: Callable[[PaneID], None]):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.pane = pane
        self.on_status_clicked = on_status_clicked

        self._dot = Gtk.Label()
        self._state_label = Gtk.Label()
        self._state_label.set_size_request(56, -1)
        self._state_label.get_style_context().add_class("state")
        self.pack_start(self._dot, False, False, 0)
        self.pack_start(self._state_label, False, False, 0)

        self._label = Gtk.Label()
        self._label.set_markup(f"<b>{pane.config.label}</b>")
        self.pack_start(self._label, False, False, 0)
        self._account = Gtk.Label()
        self._account.set_markup(f"<small>{pane.config.account}</small>")
        self._account.get_style_context().add_class("dim-label")
        self.pack_start(self._account, False, False, 0)

        self._attention = Gtk.Label()
        self.pack_start(self._attention, False, False, 0)

        self._status_button = Gtk.Button()
        self._status_button.set_relief(Gtk.ReliefStyle.NONE)
        self._status_button.connect("clicked",
                                    lambda *_: on_status_clicked(pane.config.id))
        self._status_button.set_no_show_all(True)
        self.pack_start(self._status_button, False, False, 0)

        self._message = Gtk.Label()
        self._message.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self._status_button.add(self._message)
        self._status_button.get_style_context().add_class("link")

        self._spacer = Gtk.Label()
        self.pack_start(self._spacer, True, True, 0)

        self._activity = Gtk.Label()
        self._activity.get_style_context().add_class("dim-label")
        self._activity.set_tooltip_text("最終アクティビティ（状態変化・送信）")
        self.pack_start(self._activity, False, False, 0)

        # 転送メニュー（紙飛行機）: 手動転送 + 自動転送トグル
        self._relay_menu = Gtk.Menu()
        for target in ALL_PANES:
            if target == pane.config.id:
                continue
            item = Gtk.MenuItem(label=f"{target.label} へ転送")
            item.connect("activate", lambda _i, t=target: on_relay(pane.config.id, t))
            self._relay_menu.append(item)
        self._relay_menu.append(Gtk.SeparatorMenuItem())
        if pane.config.id != PaneID(1):
            self._auto_relay_item = Gtk.CheckMenuItem(label="生成完了時に 1号 へ自動転送")
            self._auto_relay_item.connect(
                "toggled",
                lambda _i: on_auto_relay_toggled(pane.config.id, _i.get_active()))
            self._relay_menu.append(self._auto_relay_item)
        else:
            note = Gtk.MenuItem(label="1号 は転送先のため自動転送なし")
            note.set_sensitive(False)
            self._relay_menu.append(note)
        self._relay_menu.show_all()
        self._relay_button = Gtk.MenuButton()
        self._relay_button.set_popup(self._relay_menu)   # GTK3: MenuButton.popup
        self._relay_button.set_tooltip_text("回答の転送")
        self._relay_button.get_style_context().add_class("flat")
        self.pack_start(self._relay_button, False, False, 0)

        # ナッジ（催促）
        self._nudge_button = Gtk.Button(label="催促")
        self._nudge_button.set_tooltip_text("自動催促（ナッジ）設定")
        self._nudge_button.get_style_context().add_class("flat")
        self._nudge_button.connect("clicked", lambda *_: on_nudge_configure(pane.config.id))
        self.pack_start(self._nudge_button, False, False, 0)

        home = Gtk.Button(label="ホーム")
        home.set_tooltip_text("muse.ai ホームへ戻る (Ctrl+Shift+H)")
        home.get_style_context().add_class("flat")
        home.connect("clicked", lambda *_: on_home(pane.config.id))
        self.pack_start(home, False, False, 0)

        reload_btn = Gtk.Button(label="再読込")
        reload_btn.set_tooltip_text("再読み込み (Ctrl+R)")
        reload_btn.get_style_context().add_class("flat")
        reload_btn.connect("clicked", lambda *_: on_reload(pane.config.id))
        self.pack_start(reload_btn, False, False, 0)

        self.set_size_request(-1, self.HEIGHT)

    # ---- 更新 ----

    def refresh(self, *, js_mismatch: bool = False) -> None:
        pane = self.pane
        state = pane.state
        color = STATE_COLORS[state]
        self._dot.set_markup(f'<span color="{color}">●</span>')
        self._state_label.set_markup(f'<span color="{color}" size="9000">'
                                     f'{state.japanese}</span>')
        self._attention.set_markup(
            '<span color="#cc0000" size="9000">!</span>' if pane.pending_attention else "")
        now = datetime.now()
        delta = (now - pane.last_activity_at).total_seconds()
        if delta < 60:
            activity = f"{int(delta)}秒前"
        elif delta < 3600:
            activity = f"{int(delta // 60)}分前"
        else:
            activity = pane.last_activity_at.strftime("%H:%M")
        self._activity.set_text(activity)
        if pane.nudge_active:
            remaining = pane.nudge.remaining
            self._nudge_button.set_label(f"催促(残{remaining})")
            self._nudge_button.get_style_context().add_class("suggested-action")
        else:
            self._nudge_button.set_label("催促")
            self._nudge_button.get_style_context().remove_class("suggested-action")
        if self._auto_relay_item is not None and \
                self._auto_relay_item.get_active() != pane.auto_relay_enabled:
            self._auto_relay_item.set_active(pane.auto_relay_enabled)
        if pane.status_message:
            self._message.set_text(
                (pane.status_message + ("  [JS不整合]" if js_mismatch else "")))
            self._status_button.show()
        else:
            if js_mismatch:
                self._message.set_text("[JS不整合: 再生成してください]")
                self._status_button.show()
            else:
                self._status_button.hide()

    def mark_auto_relay(self, active: bool) -> None:
        if self._auto_relay_item is not None:
            self._auto_relay_item.set_active(active)

    _auto_relay_item: Optional[Gtk.CheckMenuItem] = None
