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

from ..core import link_policy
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
    """1 つのポップアップウィンドウ（ペインごとに 0..N 個）。"""

    def __init__(self, pane, view: WebKit2.WebView, external_opener: Callable[[str], None],
                 parent_window=None):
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

    def show(self) -> None:
        self.window.show_all()

    def close(self) -> None:
        if self.window is not None:
            self.window.destroy()

    def _on_destroy(self, *_args) -> None:
        try:
            self.view.stop_loading()
        except Exception:
            pass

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
                    self.pane.reload()
                    self.close()
                    return False

                GLib.timeout_add(500, finish)


class PopupManager:
    """ペインごとのポップアップ管理。"""

    def __init__(self, pane, external_opener: Callable[[str], None],
                 open_external_links_in_browser: bool = True,
                 parent_window=None):
        self.pane = pane
        self.external_opener = external_opener
        self.open_external_links_in_browser = open_external_links_in_browser
        self.parent_window = parent_window
        self.popups: list[PopupController] = []
        self._create_connected = False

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
        controller = PopupController(self.pane, popup_view, self.external_opener,
                                     parent_window=self.parent_window)
        self.popups.append(controller)
        self.attach(popup_view, is_pane_body=False)
        # ポップアップの権限要求は既定ハンドラに任せず明示的に拒否する（ペイン本体のみ許可）
        popup_view.connect(
            "permission-request",
            lambda v, req: web_policy.on_permission_request(v, req, is_pane_body=False))
        popup_view.connect("ready-to-show", lambda v: controller.show())
        return popup_view

    def _on_close(self, view) -> None:
        for popup in self.popups:
            if popup.view is view:
                popup.close()
                self.popups.remove(popup)
                break

    def _on_load_changed(self, view, event) -> None:
        for popup in self.popups:
            if popup.view is view:
                popup.handle_load_event(view, event)
                return

    def close_all(self) -> None:
        for popup in list(self.popups):
            popup.close()
        self.popups.clear()

    def has_window(self, window) -> bool:
        return any(p.window is window for p in self.popups)

    def reload_active(self, window) -> bool:
        """Ctrl+R がポップアップを対象にするか（keyWindow 相当は UI から渡す）。"""
        for popup in self.popups:
            if popup.window is window and popup.window.get_window() is not None:
                popup.view.reload()
                return True
        return False
