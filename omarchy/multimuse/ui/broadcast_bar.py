"""ウィンドウ下部の一斉送信バー（BroadcastBar.swift の移植）。

対象チェック（1号〜4号 / 全員 / 解除）、プリセット（1 クリック送信 + 編集）、
複数行入力、「タスクとして記録」チェック、送信ボタン、ペイン別成否ドット、
失敗時の「失敗テキストをコピー」、タスク結果 / 履歴ボタン。
"""

from __future__ import annotations

from typing import Callable, Optional

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from ..core.presets import Preset
from ..panes import ALL_PANES, PaneID

_SEND_KEYS = (Gdk.KEY_Return, Gdk.KEY_KP_Enter)


def is_send_shortcut(keyval: int, state) -> bool:
    """Ctrl+Enter（Shift/Alt なし）か。"""
    mods = state & Gtk.accelerator_get_default_mod_mask()
    return keyval in _SEND_KEYS and mods == Gdk.ModifierType.CONTROL_MASK


class BroadcastBar(Gtk.Box):
    def __init__(self, *, initial_targets: set[PaneID],
                 on_send: Callable[[str, list[PaneID], bool], None],
                 on_preset_send: Callable[[Preset], None],
                 on_edit_presets: Callable[[], None],
                 on_show_results: Callable[[], None],
                 on_show_history: Callable[[], None],
                 on_copy_fallback: Callable[[], None],
                 on_focus_entry: Callable[[], None]):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._targets: set[PaneID] = set(initial_targets)
        self._checks: dict[PaneID, Gtk.CheckButton] = {}
        self._preset_buttons: list[Gtk.Button] = []
        self._result_labels: dict[PaneID, Gtk.Label] = {}
        self._on_send = on_send
        self._on_preset_send = on_preset_send
        self._delivery_results: dict = {}
        self._track_as_task = Gtk.CheckButton(label="タスクとして記録")
        self._fallback_button: Optional[Gtk.Button] = None

        self.set_margin_start(8)
        self.set_margin_end(8)
        self.set_margin_top(4)
        self.set_margin_bottom(4)

        # 対象行
        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row1.pack_start(Gtk.Label(label="対象"), False, False, 0)
        for pid in ALL_PANES:
            check = Gtk.CheckButton(label=pid.label)
            check.set_active(pid in self._targets)
            check.connect("toggled", self._on_target_toggled, pid)
            self._checks[pid] = check
            row1.pack_start(check, False, False, 0)
        all_btn = Gtk.Button(label="全員")
        all_btn.connect("clicked", lambda *_: self._set_all(True))
        row1.pack_start(all_btn, False, False, 0)
        clear_btn = Gtk.Button(label="解除")
        clear_btn.connect("clicked", lambda *_: self._set_all(False))
        row1.pack_start(clear_btn, False, False, 0)
        row1.pack_start(Gtk.Label(), True, True, 0)
        results_btn = Gtk.Button(label="タスク結果…")
        results_btn.connect("clicked", lambda *_: on_show_results())
        row1.pack_start(results_btn, False, False, 0)
        history_btn = Gtk.Button(label="履歴…")
        history_btn.connect("clicked", lambda *_: on_show_history())
        row1.pack_start(history_btn, False, False, 0)
        presets_btn = Gtk.Button(label="プリセット編集…")
        presets_btn.connect("clicked", lambda *_: on_edit_presets())
        row1.pack_start(presets_btn, False, False, 0)
        self.pack_start(row1, False, False, 0)

        # プリセット行
        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row2.pack_start(Gtk.Label(label="定型文"), False, False, 0)
        self._preset_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row2.pack_start(self._preset_box, False, False, 0)
        row2.pack_start(Gtk.Label(), True, True, 0)
        self._summary = Gtk.Label(label="送信先のペインを選択してください")
        self._summary.get_style_context().add_class("dim-label")
        self._summary.set_ellipsize(3)
        row2.pack_start(self._summary, False, False, 0)
        self.pack_start(row2, False, False, 0)

        # 入力欄 + 送信
        row3 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(56)
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._entry = Gtk.TextView()
        self._entry.get_buffer().set_text("選択したペインのチャットに送るテキスト…", 0)
        self._placeholder_shown = True
        self._entry.connect("focus-in-event", self._clear_placeholder)
        self._entry.connect("key-press-event", self._on_entry_key_press)
        self._placeholder = "選択したペインのチャットに送るテキスト…"
        buf = self._entry.get_buffer()
        buf.connect("changed", self._on_entry_changed)
        scroll.add(self._entry)
        row3.pack_start(scroll, True, True, 0)

        send_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._send_button = Gtk.Button(label="送信")
        self._send_button.get_style_context().add_class("suggested-action")
        self._send_button.set_size_request(90, -1)
        self._send_button.connect("clicked", lambda *_: self._on_send_clicked())
        send_box.pack_start(self._send_button, False, False, 0)
        send_box.pack_start(self._track_as_task, False, False, 0)
        row3.pack_start(send_box, False, False, 0)
        self.pack_start(row3, False, False, 0)

        # 成否ドット行
        row4 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for pid in ALL_PANES:
            label = Gtk.Label()
            label.set_no_show_all(True)
            self._result_labels[pid] = label
            row4.pack_start(label, False, False, 0)
        self._fallback_button = Gtk.Button(label="失敗テキストをコピー")
        self._fallback_button.set_no_show_all(True)
        self._fallback_button.connect("clicked", lambda *_: on_copy_fallback())
        row4.pack_start(self._fallback_button, False, False, 0)
        row4.pack_start(Gtk.Label(), True, True, 0)
        self._result_row = row4
        self.pack_start(row4, False, False, 0)

    # ---- 対象 ----

    def _on_target_toggled(self, check: Gtk.CheckButton, pid: PaneID) -> None:
        if check.get_active():
            self._targets.add(pid)
        else:
            self._targets.discard(pid)
        self._update_send_sensitivity()

    def _set_all(self, active: bool) -> None:
        for pid, check in self._checks.items():
            check.set_active(active)
        self._targets = set(ALL_PANES) if active else set()
        self._update_send_sensitivity()

    def _update_send_sensitivity(self) -> None:
        if self._send_button.get_label() == "送信中…":
            return
        self._send_button.set_sensitive(
            bool(self.get_text().strip()) and bool(self._targets))

    @property
    def targets(self) -> set[PaneID]:
        return set(self._targets)

    # ---- 入力欄 ----

    def _clear_placeholder(self, *_args) -> None:
        if self._placeholder_shown:
            self._entry.get_buffer().set_text("", 0)
            self._placeholder_shown = False

    def _on_entry_changed(self, buf) -> None:
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        if self._placeholder_shown and text != self._placeholder:
            self._placeholder_shown = False
        self._send_button.set_sensitive(
            not self._placeholder_shown and bool(text.strip()) and bool(self._targets))

    def get_text(self) -> str:
        buf = self._entry.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        return "" if self._placeholder_shown else text

    def clear_text(self) -> None:
        self._entry.get_buffer().set_text("", 0)
        self._placeholder_shown = False

    def focus_entry(self) -> None:
        self._entry.grab_focus()

    def _on_send_clicked(self) -> None:
        text = self.get_text()
        if not text.strip() or not self._targets or not self._send_button.get_sensitive():
            return
        self._on_send(text, sorted(self._targets, key=lambda p: p.value),
                      self._track_as_task.get_active())

    def _on_entry_key_press(self, _widget, event) -> bool:
        """一斉送信欄にフォーカスがあるときだけ Ctrl+Enter で送信する
        （ウィンドウ全体のアクセラレータにするとページの Ctrl+Enter を奪う）。"""
        if is_send_shortcut(event.keyval, event.state):
            self._on_send_clicked()
            return True
        return False

    # ---- プリセット ----

    def set_presets(self, presets: list[Preset]) -> None:
        for child in self._preset_box.get_children():
            self._preset_box.remove(child)
        self._preset_buttons.clear()
        for preset in presets[:4]:
            button = Gtk.Button(label=preset.short_label)
            button.set_tooltip_text(preset.text)
            button.get_style_context().add_class("flat")
            button.connect("clicked", lambda _b, p=preset: self._on_preset(p))
            self._preset_box.pack_start(button, False, False, 0)
            self._preset_buttons.append(button)
        self._preset_box.show_all()

    def _on_preset(self, preset: Preset) -> None:
        if self._targets:
            self._on_preset_send(preset)

    # ---- 結果表示 ----

    def set_delivery_results(self, deliveries: dict) -> None:
        """到達確認のスナップショット（ui フック）。注入結果より優先して表示する。"""
        self._delivery_results = deliveries
        self._render_results()

    def _render_results(self) -> None:
        """ドットは delivery の局面から決める（灰=確認中、緑=到達、赤=未達）。"""
        any_visible = False
        for pid, label in self._result_labels.items():
            snapshot = self._delivery_results.get(pid)
            if snapshot is None:
                label.hide()
                continue
            from ..core.delivery import DeliveryPhase
            if snapshot.phase == DeliveryPhase.DELIVERED:
                color = "#4e9a06"
                tip = (f"到達（{'表示・反応あり' if snapshot.appearance_verified else '反応のみ'}、"
                       f"{int(snapshot.elapsed)}秒、注入{snapshot.attempts}回）")
            elif snapshot.phase == DeliveryPhase.UNDELIVERED:
                color = "#cc0000"
                issue = snapshot.issue
                tip = (f"未達: {issue.japanese if issue else '理由不明'}"
                       f"（{int(snapshot.elapsed)}秒、注入{snapshot.attempts}回）")
            else:
                color = "#9a9996"
                issue = snapshot.issue
                tip = (f"到達確認中{('・' + issue.japanese) if issue else ''}"
                       f"（{int(snapshot.elapsed)}秒、注入{snapshot.attempts}回）")
            label.set_markup(f'<span color="{color}" size="8000">●</span>'
                             f'<span size="8000"> {pid.label}</span>')
            label.set_tooltip_text(tip)
            label.show()
            any_visible = True
        if any_visible:
            self._result_row.show_all()

    def set_summary(self, text: str) -> None:
        self._summary.set_text(text)

    def set_clipboard_fallback_visible(self, visible: bool) -> None:
        if visible:
            self._fallback_button.show()
        else:
            self._fallback_button.hide()

    def set_sending(self, sending: bool) -> None:
        text_ok = not self._placeholder_shown and bool(self.get_text().strip())
        self._send_button.set_sensitive(not sending and text_ok and bool(self._targets))
        if sending:
            self._send_button.set_label("送信中…")
        else:
            self._send_button.set_label("送信")

    def pack_menu_button(self, button: Gtk.Widget) -> None:
        """設定メニューなど、対象行の末尾（右端）に置くウィジェット。"""
        row = self.get_children()[0]
        row.pack_start(button, False, False, 0)
        button.show_all()
