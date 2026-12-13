"""メインウィンドウ: 2x2 ペイン（GtkPaned 入れ子）+ キーボード + フォーカス + 状態表示。

- 縦 Paned の中に横 Paned を 2 つ入れ、上下のディバイダー位置を同期・永続化する。
- Ctrl+R / Ctrl+1-4 / Ctrl+Shift+H / Ctrl+Shift+O / Ctrl+Shift+B / Ctrl+Q。
  Ctrl+Enter（一斉送信）は一斉送信欄にフォーカスがあるときだけ BroadcastBar が処理する。
- 通知バッジの代わりにタイトル "(n) multi-muse" と urgency hint。
"""

from __future__ import annotations

import asyncio
from typing import Optional

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Gio", "2.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from ..core import link_policy
from ..core.nudge import NudgeConfig, NudgeScheduler
from ..core.presets import Preset
from ..panes import ALL_PANES, HOME_URL, PaneID
from ..web import policy as web_policy
from ..web.downloads import DownloadCoordinator, make_history_recorder
from ..web.jsbridge import JSBundle
from ..web.pane import PaneController
from ..web.popups import PopupManager, xdg_open
from ..coordinator import Coordinator
from ..notify import Notifier
from ..stores import AppStores
from .broadcast_bar import BroadcastBar
from .dialogs import (show_history_dialog, show_nudge_dialog,
                      show_preset_editor, show_results_dialog)
from .labelbar import LabelBar

CSS = b"""
.pane { background: @theme_bg_color; }
.pane.focused { border: 2px solid @theme_selected_bg_color; }
.labelbar.focused { background: alpha(@theme_selected_bg_color, 0.12); }
.dim-label { opacity: 0.6; }
"""

MIN_PANE_SIZE = 240
RATIO_CLAMP = (0.15, 0.85)


class AppWindow(Gtk.ApplicationWindow):
    def __init__(self, application: Gtk.Application, *, loop: asyncio.AbstractEventLoop,
                 paths, stores: AppStores, bundle: JSBundle, notifier: Notifier,
                 sessions: list, panes: list[PaneController],
                 application_id_suffix: str = ""):
        super().__init__(application=application)
        self.loop = loop
        self.paths = paths
        self.stores = stores
        self.bundle = bundle
        self.notifier = notifier
        self.sessions = sessions
        self.panes = panes
        self.application_id_suffix = application_id_suffix

        self.coordinator = Coordinator(panes, stores, notifier, loop)
        self.focused: PaneID = PaneID(1)
        self._open_dialogs: dict[str, Gtk.Dialog] = {}
        self._save_ratio_timer: Optional[int] = None
        self._syncing_dividers = False
        self._did_restore = False

        self.set_title("multi-muse")
        self.set_default_size(1440, 960)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        # ---- ポップアップ / ダウンロード / シグナル接続 ----
        self.popup_managers: dict[PaneID, PopupManager] = {}
        history_recorder = make_history_recorder(stores, notifier)
        self.download_coordinator = DownloadCoordinator(
            paths.downloads,
            on_status=lambda pane, message: self._set_pane_status(pane.config.id, message),
            on_finished=lambda pane, path, ok, err: (
                setattr(pane, "last_download_path", path if ok else pane.last_download_path),
                history_recorder(pane, path, ok, err)))
        for pane, session in zip(panes, sessions):
            manager = PopupManager(
                pane, xdg_open,
                open_external_links_in_browser=bool(
                    stores.settings.get("open_external_links_in_browser")),
                parent_window=self)
            manager.attach(pane.view)
            self.popup_managers[pane.config.id] = manager
            pane.view.connect("decide-policy", web_policy.on_decide_policy)
            pane.view.connect(
                "permission-request",
                lambda v, req, _pane=pane: web_policy.on_permission_request(
                    v, req, is_pane_body=True))
            web_policy.connect_common(
                pane.view,
                on_web_process_terminated=lambda v, reason, _p=pane: _p.reload(),
                on_title_changed=lambda t, _p=pane: setattr(_p, "title", t),
                on_loading_changed=lambda loading, _p=pane: setattr(_p, "is_loading", loading))
            pane.view.connect("button-press-event",
                              lambda v, e, _p=pane: (self.focus_pane(_p.config.id), False)[1])
            self.download_coordinator.attach_context(session.context, pane)

        # ---- レイアウト ----
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        self.vpaned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        self.vpaned.set_wide_handle(False)
        root.pack_start(self.vpaned, True, True, 0)
        self.hpaneds: list[Gtk.Paned] = []
        self.pane_boxes: list[Gtk.Widget] = []
        self.label_bars: dict[PaneID, LabelBar] = {}
        for row in range(2):
            hpaned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            hpaned.set_wide_handle(False)
            for col in range(2):
                index = row * 2 + col
                pane = panes[index]
                box = self._make_pane_box(pane)
                if col == 0:
                    hpaned.pack1(box, True, False)
                else:
                    hpaned.pack2(box, True, False)
            hpaned.connect("notify::position", self._on_divider_moved)
            self.hpaneds.append(hpaned)
            if row == 0:
                self.vpaned.pack1(hpaned, True, False)
            else:
                self.vpaned.pack2(hpaned, True, False)
        self.vpaned.connect("notify::position", lambda *_: self._schedule_save_ratios())

        self.broadcast = BroadcastBar(
            initial_targets=set(ALL_PANES),
            on_send=self._on_send_broadcast,
            on_preset_send=self._on_preset_send,
            on_edit_presets=lambda: self._toggle_dialog("presets", self._open_presets),
            on_show_results=lambda: self._toggle_dialog("results", self._open_results),
            on_show_history=lambda: self._toggle_dialog("history", self._open_history),
            on_copy_fallback=self.coordinator.copy_fallback_to_clipboard,
            on_focus_entry=lambda: self.broadcast.focus_entry())
        self.broadcast.set_presets(stores.presets.presets)
        self._add_settings_menu()
        root.pack_start(self.broadcast, False, False, 0)

        # ---- coordinator の UI フック ----
        ui = self.coordinator.ui
        ui.set_pane_status = self._set_pane_status
        ui.send_summary = self.broadcast.set_summary
        ui.set_delivery = self._set_delivery
        ui.clear_broadcast_text = self._clear_broadcast_text
        ui.set_clipboard_fallback = lambda text: (
            self.broadcast.set_clipboard_fallback_visible(text is not None))
        ui.attention_changed = self._update_attention
        ui.focus_pane = self.focus_pane
        ui.set_clipboard = self._set_clipboard
        ui.nudge_state_changed = lambda pid: self._refresh_label(pid)

        self._register_actions()
        self.connect("map-event", lambda *_: self._restore_ratios_once())
        self.focus_pane(PaneID(1))
        self.coordinator.start()
        self._ui_timer = GLib.timeout_add(1000, self._on_ui_tick)

    # ---- ペイン構成 ----

    def _make_pane_box(self, pane: PaneController) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.get_style_context().add_class("pane")
        bar = LabelBar(
            pane,
            on_relay=self._on_relay,
            on_auto_relay_toggled=self._on_auto_relay_toggled,
            on_nudge_configure=self._on_nudge_configure,
            on_home=lambda pid: self.panes[pid.index].go_home(),
            on_reload=lambda pid: self.panes[pid.index].reload(),
            on_status_clicked=self._on_status_clicked,
            on_delivery_resend=self._on_delivery_resend,
            on_delivery_copy=self._on_delivery_copy)
        bar.get_style_context().add_class("labelbar")
        box.pack_start(bar, False, False, 0)
        box.pack_start(pane.view, True, True, 0)
        pane.view.set_size_request(MIN_PANE_SIZE, MIN_PANE_SIZE)
        bar.show_all()
        self.label_bars[pane.config.id] = bar
        self.pane_boxes.append(box)
        return box

    # ---- アクション / キーボード ----

    def _register_actions(self) -> None:
        def action(name: str, callback, accel: Optional[str]) -> None:
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda a, s: callback())
            self.add_action(act)
            if accel:
                app = self.get_application()
                app.set_accels_for_action(f"win.{name}", [accel])

        action("reload", self.smart_reload, "<control>R")
        for pid in ALL_PANES:
            action(f"focus{pid.value}", lambda p=pid: self.focus_pane(p),
                   f"<control>{pid.value}")
        # ページ側の編集キー（Ctrl+H/O/B 等）を奪わないよう Shift 付きにする
        action("home", lambda: self.panes[self.focused.index].go_home(),
               "<control><shift>H")
        action("open-clipboard-url", self._load_clipboard_url, "<control><shift>O")
        action("focus-entry", lambda: self.broadcast.focus_entry(), "<control><shift>B")
        # Ctrl+Enter はアクセラレータにしない（ページの Ctrl+Enter を奪うため）。
        # 一斉送信欄にフォーカスがあるときだけ BroadcastBar が処理する。
        action("quit", lambda: self.get_application().quit(), "<control>Q")

    def smart_reload(self) -> None:
        """ポップアップがアクティブならそれを、そうでなければフォーカス中ペインを。"""
        for manager in self.popup_managers.values():
            for popup in manager.popups:
                if popup.window is not None and popup.window.is_active():
                    popup.view.reload()
                    return
        self.panes[self.focused.index].reload()

    def focus_pane(self, pid: PaneID) -> None:
        self.focused = pid
        for pane in self.panes:
            pane.is_focused = pane.config.id == pid
            box_ctx = self.pane_boxes[pane.config.id.index].get_style_context()
            bar_ctx = self.label_bars[pane.config.id].get_style_context()
            if pane.is_focused:
                box_ctx.add_class("focused")
                bar_ctx.add_class("focused")
            else:
                box_ctx.remove_class("focused")
                bar_ctx.remove_class("focused")
        pane = self.panes[pid.index]
        self.coordinator.pane_focused(pane)
        pane.view.grab_focus()

    # ---- ディバイダー同期・永続化 ----

    def _on_divider_moved(self, *_args) -> None:
        if self._syncing_dividers:
            return
        self._syncing_dividers = True
        try:
            positions = [h.get_position() for h in self.hpaneds]
            if len(set(positions)) > 1:
                target = positions[0]
                for h in self.hpaneds:
                    if h.get_position() != target:
                        h.set_position(target)
        finally:
            self._syncing_dividers = False
        self._schedule_save_ratios()

    def _schedule_save_ratios(self) -> None:
        if self._save_ratio_timer is not None:
            GLib.source_remove(self._save_ratio_timer)
        self._save_ratio_timer = GLib.timeout_add(400, self._save_ratios)

    def _save_ratios(self) -> bool:
        self._save_ratio_timer = None
        width = self.hpaneds[0].get_allocated_width()
        height = self.vpaned.get_allocated_height()
        if width > 10:
            ratio = min(max(self.hpaneds[0].get_position() / width, RATIO_CLAMP[0]),
                        RATIO_CLAMP[1])
            self.stores.settings.data["grid_col_ratio"] = ratio
        if height > 10:
            ratio = min(max(self.vpaned.get_position() / height, RATIO_CLAMP[0]),
                        RATIO_CLAMP[1])
            self.stores.settings.data["grid_row_ratio"] = ratio
        try:
            self.stores.settings.save()
        except OSError:
            pass
        return False

    def _restore_ratios_once(self) -> None:
        if self._did_restore:
            return
        width = self.hpaneds[0].get_allocated_width()
        height = self.vpaned.get_allocated_height()
        if width <= 10 or height <= 10:
            return
        self._did_restore = True
        col = min(max(float(self.stores.settings.get("grid_col_ratio", 0.5)),
                      RATIO_CLAMP[0]), RATIO_CLAMP[1])
        row = min(max(float(self.stores.settings.get("grid_row_ratio", 0.5)),
                      RATIO_CLAMP[0]), RATIO_CLAMP[1])
        self._syncing_dividers = True
        for h in self.hpaneds:
            h.set_position(int(width * col))
        self.vpaned.set_position(int(height * row))
        self._syncing_dividers = False

    # ---- UI 更新 ----

    def _on_ui_tick(self) -> bool:
        for pid in ALL_PANES:
            self._refresh_label(pid)
        return True

    def _refresh_label(self, pid: PaneID) -> None:
        bar = self.label_bars.get(pid)
        if bar is not None:
            bar.refresh(js_mismatch=not self.bundle.ok)

    def _set_pane_status(self, pid: PaneID, message: str) -> None:
        pane = self.panes[pid.index]
        pane.status_message = message
        self._refresh_label(pid)

    def _set_delivery(self, pid: PaneID, snapshot) -> None:
        """到達確認のスナップショットを UI に反映する（coordinator の ui フック）。
        ラベルバーのチップ・ドット・再送メニューと結果バーの配線。"""
        bar = self.label_bars.get(pid)
        if bar is not None:
            bar.set_delivery(snapshot)
        self.broadcast.set_delivery_results(dict(self.coordinator.deliveries.deliveries))
        self._refresh_label(pid)

    def _clear_broadcast_text(self, expected: str) -> None:
        """バッチ内の全ペインで最初の注入が終わったときの本文クリア（macOS 版と同じ
        タイミング）。送信したテキストと一致する本文だけを消す。"""
        if self.broadcast.get_text() == expected:
            self.broadcast.clear_text()

    def _on_delivery_resend(self, pid: PaneID) -> None:
        self.coordinator.deliveries.resend(self.panes[pid.index])

    def _on_delivery_copy(self, pid: PaneID) -> None:
        text = self.coordinator.deliveries.undelivered_text(pid)
        if text:
            self._set_clipboard(text)
            self._set_pane_status(pid, "未達のテキストをクリップボードにコピーしました")

    def _update_attention(self) -> None:
        count = sum(1 for p in self.panes if p.pending_attention)
        self.set_title(f"({count}) multi-muse" if count else "multi-muse")
        self.set_urgency_hint(count > 0)

    def _on_status_clicked(self, pid: PaneID) -> None:
        """ダウンロード完了メッセージをクリックしたらファイルの場所を通知する。"""
        pane = self.panes[pid.index]
        if pane.last_download_path is not None:
            pane.status_message = f"保存先: {pane.last_download_path}"
            self._refresh_label(pid)

    # ---- クリップボード ----

    def _set_clipboard(self, text: str) -> None:
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(text, -1)
        clipboard.store()
        # Wayland で GTK の外へ貼り付けられない場合のフォールバック。
        # 本文は argv（ps で他ユーザから見える・"-" 始まりがオプション扱い）ではなく stdin で渡す。
        try:
            proc = Gio.Subprocess.new(
                ["wl-copy"], Gio.SubprocessFlags.STDIN_PIPE
                | Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE)
            def _done(p, result, *_args) -> None:
                try:
                    p.communicate_utf8_finish(result)
                except Exception:
                    pass

            proc.communicate_utf8_async(text, None, _done)
        except Exception:
            pass

    def _load_clipboard_url(self) -> None:
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        text = (clipboard.wait_for_text() or "").strip()
        if not text:
            self._set_pane_status(self.focused, "クリップボードに URL がありません")
            return
        try:
            from urllib.parse import urlsplit
            scheme = (urlsplit(text).scheme or "").lower()
        except ValueError:
            scheme = ""
        if scheme not in ("http", "https"):
            self._set_pane_status(self.focused, "クリップボードに URL がありません")
            return
        self.panes[self.focused.index].load_url(text)

    # ---- 送信 / プリセット / 転送 / ナッジ ----

    def _on_send_broadcast(self, text: str, targets: list[PaneID],
                           track_as_task: bool) -> None:
        if self.coordinator.is_sending:
            return
        self.broadcast.set_sending(True)

        async def run() -> None:
            try:
                await self.coordinator.send_broadcast(text, targets, track_as_task)
            finally:
                self.broadcast.set_sending(False)
                # 本文のクリアは delivery の最初の注入が揃った時点（clear_broadcast_text）。
                # 送信ボタン直後に消すと、下書き保護の待機や注入前失敗のときに本文が失われる。

        self.loop.create_task(run())

    def _on_preset_send(self, preset: Preset) -> None:
        self._on_send_broadcast(preset.text, sorted(self.broadcast.targets,
                                                   key=lambda p: p.value), False)

    def _on_relay(self, frm: PaneID, to: PaneID) -> None:
        self.loop.create_task(self.coordinator.relay(frm, to, auto=False))

    def _on_auto_relay_toggled(self, pid: PaneID, active: bool) -> None:
        self.panes[pid.index].auto_relay_enabled = active

    def _on_nudge_configure(self, pid: PaneID) -> None:
        pane = self.panes[pid.index]

        def on_start(config: NudgeConfig) -> None:
            pane.nudge = NudgeScheduler(config=config)
            pane.nudge_active = True
            pane.status_message = (f"自動催促を開始（{config.interval_minutes} 分間隔 / "
                                   f"最大 {config.max_count} 回）")
            self._set_pane_status(pid, pane.status_message)

        def on_stop() -> None:
            pane.status_message = pane.nudge.stop_reason or "手動停止"
            self._set_pane_status(pid, pane.status_message)

        show_nudge_dialog(self, pane,
                          [p.short_label for p in self.stores.presets.presets],
                          on_start=on_start, on_stop=on_stop)

    # ---- ダイアログ管理 ----

    def _toggle_dialog(self, key: str, factory) -> None:
        existing = self._open_dialogs.pop(key, None)
        if existing is not None:
            existing.destroy()
            return
        dialog = factory()
        self._open_dialogs[key] = dialog
        dialog.connect("destroy", lambda *_: self._open_dialogs.pop(key, None))

    def _open_history(self) -> Gtk.Dialog:
        return show_history_dialog(self, self.stores)

    def _open_presets(self) -> Gtk.Dialog:
        dialog = show_preset_editor(self, self.stores.presets)
        dialog.connect("destroy", lambda *_: self.broadcast.set_presets(
            self.stores.presets.presets))
        return dialog

    def _open_results(self) -> Gtk.Dialog:
        return show_results_dialog(self, self.coordinator.tasks)

    # ---- 設定メニュー ----

    def _add_settings_menu(self) -> None:
        menu = Gtk.Menu()
        self._external_item = Gtk.CheckMenuItem(label="外部リンクを既定のブラウザで開く")
        self._external_item.set_active(
            bool(self.stores.settings.get("open_external_links_in_browser")))
        self._external_item.connect(
            "toggled", self._on_external_links_toggled)
        menu.append(self._external_item)

        self._ua_item = Gtk.CheckMenuItem(label="Safari 互換 UA を付与（規約上グレー）")
        self._ua_item.set_active(bool(self.stores.settings.get("user_agent_safari_compat")))
        self._ua_item.set_tooltip_text(
            "変更は次回起動時に適用されます。OAuth の UA 判定対策。既定は無効。")
        self._ua_item.connect("toggled", self._on_ua_toggled)
        menu.append(self._ua_item)

        menu.append(Gtk.SeparatorMenuItem())
        clear_item = Gtk.MenuItem(label="フォーカス中のペインのデータを消去…")
        clear_item.connect("activate", lambda *_: self._confirm_clear_data())
        menu.append(clear_item)
        menu.show_all()

        button = Gtk.MenuButton(label="設定")
        button.set_popup(menu)
        self.broadcast.pack_menu_button(button)

    def _on_external_links_toggled(self, item) -> None:
        value = bool(item.get_active())
        self.stores.settings.set("open_external_links_in_browser", value)
        for manager in self.popup_managers.values():
            manager.set_external_links_in_browser(value)

    def _on_ua_toggled(self, item) -> None:
        self.stores.settings.set("user_agent_safari_compat", bool(item.get_active()))

    def _confirm_clear_data(self) -> None:
        pid = self.focused
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.OK_CANCEL,
            text="このペインのサイトデータを消去しますか？",
            secondary_text=f"{pid.label} の Cookie 等をすべて削除し、ログアウト状態に戻します。")
        if dialog.run() == Gtk.ResponseType.OK:
            session = self.sessions[pid.index]

            def done() -> None:
                self.panes[pid.index].go_home()
                self._set_pane_status(pid, "サイトデータを消去しました")

            from ..web.session import clear_session_data
            clear_session_data(session, done)
        dialog.destroy()
