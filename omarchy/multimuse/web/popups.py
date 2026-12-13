"""ポップアップ（window.open / target=_blank）と OAuth 自動クローズ（設計 §6.1）。

WebKitGTK では create シグナルで WebView を返すと opener 付きポップアップになる。
WebView(related_view=parent) で親と同じ Context / DataManager（= 同一セッション）を共有し、
認証結果はそのペインのセッションに入る。ポップアップ用に新しい Context は作らない。

- create: LinkPolicy.decide_new_window でアプリ内ポップアップか外部ブラウザか決める。
  （webkit2gtk-4.1 に NEW_WINDOW_ACTION の decide-policy はないため create 1 段で判定する）
- OAuth 自動クローズ: 認証ホストを通過した後に muse.ai へ戻ったら 0.5 秒後に
  親ペインを reload してポップアップを閉じる（ヒューリスティック）。
"""

from __future__ import annotations

from typing import Callable, Optional

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

from ..core import crash_policy, link_policy, media_guard
from . import policy as web_policy

DEFAULT_POPUP_WIDTH = 500
DEFAULT_POPUP_HEIGHT = 700


def open_uri_externally(uri: str, fallback: Callable[[str], None]) -> None:
    """http/https だけを既定アプリ（ブラウザ）で開く。失敗したら fallback（xdg-open）。"""
    scheme = (uri.split(":", 1)[0] or "").lower()
    if scheme not in ("http", "https"):
        return
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
        Gio.AppInfo.launch_default_for_uri(uri, None)
        return
    except Exception:
        pass
    fallback(uri)


def xdg_open(uri: str) -> None:
    """シェルを通さず xdg-open を起動する（非ブロッキング）。"""
    try:
        import shlex, subprocess
        subprocess.Popen(["xdg-open", uri])
    except Exception as e:  # pragma: no cover - 環境依存
        print(f"xdg-open 失敗: {e}")


class PopupController:
    """1 つのポップアップウィンドウ（ペインごとに 0..N 個）。

    クラッシュ再読込のポリシー・停止状態・待機中タイマーはポップアップ
    それぞれが持つ（複数ポップアップが 1 つの状態を共有して干渉しないように）。
    """
    def __init__(self, pane, view: WebKit2.WebView, external_opener: Callable[[str], None],
                 parent_window=None, manager: Optional["PopupManager"] = None):
        self.pane = pane
        self.view = view
        self.external_opener = external_opener
        self.saw_auth_host = False
        self.window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.window.set_default_size(DEFAULT_POPUP_WIDTH, DEFAULT_POPUP_HEIGHT)
        self.window.set_title(f"{pane.config.label} — ポップアップ")
        if parent_window is not None:
            self.window.set_transient_for(parent_window)
        self.window.add(view)
        self.window.connect("destroy", self._on_destroy)
        self._oauth_close_scheduled = False
        self._manager = manager
        # クラッシュ再読込ポリシー（ペイン本体と同じもの。手動 reload でリセット）
        self.crash_policy = crash_policy.CrashPolicy()
        self.crash_loop_stopped = False
        self.pending_reload_source: Optional[int] = None

    def show(self) -> None:
        self.window.show_all()

    def close(self) -> None:
        if self.window is not None:
            self.window.destroy()

    def _on_destroy(self, *_args) -> None:
        # ウィンドウの × 閉じ（destroy）でも WebKit の close シグナルは発火しない。
        # ここで必ず待機中タイマーを止め、マネージャの一覧から取り除く。
        self.cancel_pending_reload()
        if self._manager is not None:
            self._manager.forget(self)
        try:
            self.view.stop_loading()
        except Exception:
            pass

    def cancel_pending_reload(self) -> None:
        """待機中の遅延再読込タイマーを取り消す。"""
        if self.pending_reload_source is not None:
            GLib.source_remove(self.pending_reload_source)
            self.pending_reload_source = None

    def handle_load_event(self, view, event) -> None:
        """OAuth 自動クローズの判定（load-changed）。"""
        if event != WebKit2.LoadEvent.FINISHED:
            return
        uri = ""
        try:
            uri = view.get_uri() or ""
        except Exception:
            pass
        host = link_policy._host_of(uri)
        if host and link_policy.is_auth_host(host):
            self.saw_auth_host = True
        elif self.saw_auth_host and host and link_policy.is_muse_host(host):
            if not self._oauth_close_scheduled:
                self._oauth_close_scheduled = True

                def finish() -> bool:
                    manager = self._manager
                    if manager is not None:
                        # 親ペインの reload は手動扱い（ポリシー・停止状態・
                        # 待機中タイマーをリセットする）。macOS 版と同じ挙動。
                        manager.manual_reload_pane()
                    else:
                        # マネージャ無しで単独利用される場合のフォールバック
                        # （OAuth 完了後に親ペインが再読込されないのを防ぐ）
                        self.pane.reload()
                    self.close()
                    return False

                GLib.timeout_add(500, finish)


class PopupManager:
    """ペインごとのポップアップ管理。"""

    def __init__(self, pane, external_opener: Callable[[str], None],
                 open_external_links_in_browser: bool = True,
                 parent_window=None,
                 on_crash_status: Optional[Callable[[str], None]] = None,
                 on_manual_reload: Optional[Callable[[], None]] = None,
                 reporter=None,
                 on_crash_notify: Optional[Callable[[str], None]] = None):
        self.pane = pane
        self.external_opener = external_opener
        self.open_external_links_in_browser = open_external_links_in_browser
        self.parent_window = parent_window
        self.popups: list[PopupController] = []
        self._create_connected = False
        # OAuth 完了後の親ペイン reload（手動再読込扱い: ポリシー等をリセットする）
        self._on_manual_reload = on_manual_reload
        self._on_crash_status = on_crash_status
        self._reporter = reporter
        # クラッシュループ停止時のデスクトップ通知（macOS 版と同じ挙動）。
        # 未指定なら通知だけしない（ステータス更新・レポート送信は行う）。
        self._on_crash_notify = on_crash_notify

    def set_external_links_in_browser(self, value: bool) -> None:
        self.open_external_links_in_browser = value

    def attach(self, view: WebKit2.WebView, is_pane_body: bool = True) -> None:
        """view に create / close / load-changed を接続する。"""
        view.connect("create", self.on_create)
        view.connect("close", self._on_close)
        # ペイン本体・ポップアップのどちらもロードイベントで OAuth 判定する
        view.connect("load-changed", self._on_load_changed)

    def on_create(self, view, navigation_action) -> Optional[WebKit2.WebView]:
        """window.open / target=_blank。関連 view を作ってポップアップ/外部へ。

        webkit2gtk-4.1 の create では windowFeatures が取れないため
        has_popup_features=False で判定する（API 差異: 設計 §6.1 の代替案に従い
        create 1 段で決める）。OAuth は空 URL / 認証ホストで来るためアプリ内になる。
        """
        uri = ""
        try:
            uri = navigation_action.get_request().get_uri() or ""
        except Exception:
            pass
        decision = link_policy.decide_new_window(
            uri, has_popup_features=False,
            open_external_links_in_browser=self.open_external_links_in_browser)
        if decision == link_policy.NewWindowDecision.EXTERNAL_BROWSER:
            open_uri_externally(uri, xdg_open)
            return None
        popup_view = WebKit2.WebView(related_view=view)
        # related_view が親の Settings を継承するかは実装詳細のため、メディア系の
        # 3 プロパティ（enable-media / enable-media-stream / enable-webrtc）は
        # 作成時に明示コピーする（enable-media 無効時は WebRTC 経路も無効化する）。
        try:
            parent_settings = view.get_settings()
            popup_settings = popup_view.get_settings()
            for prop in ("enable-media", "enable-media-stream", "enable-webrtc"):
                popup_settings.set_property(prop,
                                            parent_settings.get_property(prop))
        except Exception:
            pass   # 取れない場合は related_view の継承に任せる
        controller = PopupController(self.pane, popup_view, self.external_opener,
                                     parent_window=self.parent_window, manager=self)
        self.popups.append(controller)
        self.attach(popup_view, is_pane_body=False)
        # ポップアップの権限要求は既定ハンドラに任せず明示的に拒否する（ペイン本体のみ許可）
        popup_view.connect(
            "permission-request",
            lambda v, req: web_policy.on_permission_request(v, req, is_pane_body=False))
        popup_view.connect("ready-to-show", lambda v: controller.show())
        popup_view.connect("web-process-terminated",
                           lambda v, reason: self.on_web_process_terminated(
                               controller, reason))
        return popup_view

    def _on_close(self, view) -> None:
        for popup in self.popups:
            if popup.view is view:
                self.forget(popup)
                popup.close()
                break

    def forget(self, popup: PopupController) -> None:
        """一覧から取り除く（destroy / close どちらの経路でも呼ばれる）。"""
        if popup in self.popups:
            self.popups.remove(popup)

    def manual_reload_pane(self) -> None:
        """親ペインの手動再読込（OAuth 完了後など）。ポリシー等をリセットする。"""
        if self._on_manual_reload is not None:
            self._on_manual_reload()
        else:
            # コールバック無しで単独利用される場合のフォールバック
            self.pane.reload()

    # ---- Web プロセス異常終了（ペイン本体と同じポリシー） ----

    def on_web_process_terminated(self, popup: PopupController, reason) -> None:
        """即 reload せず、バックオフつきで遅延再読込する。

        停止済みポップアップでは先頭で抜ける（60 秒経過後の終了イベントで
        自動再読込が再開しないようにする・停止中の追加報告もしない）。
        """
        if popup.crash_loop_stopped:
            return   # 停止済みのポップアップでは二重に報告しない
        now = GLib.get_monotonic_time() / 1e6   # マイクロ秒 → 秒（monotonic）
        decision = popup.crash_policy.record(now)
        self._report_terminated(reason, popup, restarts=decision.total)
        if decision.action is crash_policy.CrashAction.STOP:
            popup.cancel_pending_reload()
            popup.crash_loop_stopped = True
            message = ("ポップアップの Web プロセス異常終了が繰り返されるため"
                       "自動再読込を停止しました"
                       f"（60 秒窓内 {decision.window_count} 回 / "
                       f"累計 {decision.total} 回）。{media_guard.INSTALL_HINT}")
            if self._reporter is not None:
                try:
                    self._reporter.report_crash_loop_stopped(
                        pane=self.pane.config.id.value,
                        url=_safe_uri(popup.view), restarts=decision.total,
                        media_disabled_reason=self._media_disabled_reason())
                except Exception:
                    pass
            if self._on_crash_status is not None:
                self._on_crash_status(message)
            # STOP 時はデスクトップ通知も出す（macOS 版のペイン・ポップアップと
            # 同じ挙動。ステータス表示だけだとユーザーに届かないため）
            if self._on_crash_notify is not None:
                self._on_crash_notify(message)
            return
        popup.cancel_pending_reload()
        popup.pending_reload_source = GLib.timeout_add(
            int(decision.delay * 1000), self._reload_popup, popup)

    def _reload_popup(self, popup: PopupController) -> bool:
        popup.pending_reload_source = None
        try:
            popup.view.reload()
        except Exception:
            pass
        if self._on_crash_status is not None:
            self._on_crash_status("Web プロセス終了後に自動で再読み込みしました")
        return GLib.SOURCE_REMOVE

    def manual_reload_popup(self, popup: PopupController) -> None:
        """手動再読込（Ctrl+R 等）。ポリシーをリセットし、待機中の自動再読込を止める。"""
        popup.cancel_pending_reload()
        popup.crash_policy.reset()
        popup.crash_loop_stopped = False
        popup.view.reload()

    def _media_disabled_reason(self) -> Optional[str]:
        try:
            return self.pane.session.media_disabled_reason
        except Exception:
            return None

    def _report_terminated(self, reason, popup: PopupController,
                           restarts: Optional[int] = None) -> None:
        if self._reporter is None:
            return
        try:
            self._reporter.report_web_process_terminated(
                pane=self.pane.config.id.value,
                reason=termination_reason_name(reason),
                url=_safe_uri(popup.view),
                restarts=restarts,
                media_disabled_reason=self._media_disabled_reason())
        except Exception:
            pass   # レポートの失敗で復旧処理を止めない

    def _on_load_changed(self, view, event) -> None:
        for popup in self.popups:
            if popup.view is view:
                popup.handle_load_event(view, event)
                return

    def close_all(self) -> None:
        for popup in list(self.popups):
            popup.cancel_pending_reload()
            popup.close()
        self.popups.clear()

    def has_window(self, window) -> bool:
        return any(p.window is window for p in self.popups)

    def reload_active(self, window) -> bool:
        """Ctrl+R がポップアップを対象にするか（keyWindow 相当は UI から渡す）。

        手動再読込として扱う（クラッシュポリシーをリセットする）。"""
        for popup in self.popups:
            if popup.window is window and popup.window.get_window() is not None:
                self.manual_reload_popup(popup)
                return True
        return False


def _safe_uri(view: WebKit2.WebView) -> str:
    """レポート用の URI。取れない場合は空文字（ホスト名だけが残る）。"""
    try:
        return view.get_uri() or ""
    except Exception:
        return ""


def termination_reason_name(reason) -> str:
    """WebKit2.WebViewTerminationReason をレポート用の小文字コードへ。

    例: WEBKIT_WEB_VIEW_TERMINATION_REASON_CRASHED → "crashed"
    """
    try:
        raw = getattr(reason, "value_name", "") or str(reason)
        return raw.rsplit("_", 1)[-1].lower()
    except Exception:
        return "terminated"
