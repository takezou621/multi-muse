"""ペイン別セッション（設計 §3）。

各ペインで次を作る（他のペインと完全に分離する）:
1. WebsiteDataManager(base_data_directory=<data>/panes/pN, base_cache_directory=<cache>/panes/pN)
   - is_ephemeral() が False であることを assert する。
2. WebContext(website_data_manager=dm)
   - set_cache_model(WEB_BROWSER)
   - get_cookie_manager().set_persistent_storage(<data>/panes/pN/cookies.sqlite, SQLITE)
     （結果にかかわらず常に呼ぶ = スパイク S2）
   - set_accept_policy(NO_THIRD_PARTY)（設定で ALWAYS に切替可）
3. WebView(web_context=ctx) + Settings

WebContext.get_default() は使わない（grep による静的テスト tests/test_js_generation.py の StaticHygieneTests で担保）。
このモジュール以外で DataManager / WebContext を作ってはならない。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import gi

gi.require_version("WebKit2", "4.1")
gi.require_version("Gtk", "3.0")
from gi.repository import WebKit2  # noqa: E402

from ..core import media_guard

ACCEPT_POLICY_KEYS = {
    "no-third-party": WebKit2.CookieAcceptPolicy.NO_THIRD_PARTY,
    "always": WebKit2.CookieAcceptPolicy.ALWAYS,
    "never": WebKit2.CookieAcceptPolicy.NEVER,
}

# UA 互換トークン（設定 user_agent_safari_compat=true のときだけ付与する。規約上グレー）
SAFARI_COMPAT_TOKEN = " Version/26.0 Safari/605.1.15"

# 実行時メディアガードの判定はプロセス内で 1 回だけ行い、以後はキャッシュを使う
_media_guard_cache: Optional[media_guard.MediaGuardResult] = None


def media_guard_result() -> media_guard.MediaGuardResult:
    """GStreamer レジストリで必須シンク要素（autoaudiosink / autovideosink）を確認する。

    WebKitGTK はこれらが無いと Web プロセスが SIGABRT で落ちるため、起動時に
    1 回だけ判定し、無ければ enable-media=False にして縮退動作させる。
    判定自体が例外になった場合は安全側（メディア無効）に倒す。
    """
    global _media_guard_cache
    if _media_guard_cache is not None:
        return _media_guard_cache
    available: dict[str, bool] = {}
    try:
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        Gst.init(None)
        for name in media_guard.REQUIRED_ELEMENTS:
            available[name] = Gst.ElementFactory.find(name) is not None
        result = media_guard.evaluate(available)
    except Exception:
        result = media_guard.evaluation_failed()
    _media_guard_cache = result
    return result


@dataclass
class PaneSession:
    """1 ペイン分の DataManager / Context / WebView。"""

    pane_value: int
    data_manager: WebKit2.WebsiteDataManager
    context: WebKit2.WebContext
    view: WebKit2.WebView
    data_dir: Path
    # 実行時メディアガードの結果（GStreamer の必須シンク要素が無ければ無効）
    media_enabled: bool = True
    media_disabled_reason: Optional[str] = None

    def cookies_path(self) -> Path:
        return self.data_dir / "cookies.sqlite"


def create_session(pane_value: int, data_dir: Path, cache_dir: Path,
                   accept_policy: str = "no-third-party",
                   safari_compat_ua: bool = False,
                   media_check: Optional[media_guard.MediaGuardResult] = None
                   ) -> PaneSession:
    """ペイン別の独立セッションを作る（WebContext.get_default は使わない）。"""
    data_dir = data_dir.expanduser()
    cache_dir = cache_dir.expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    try:
        data_dir.chmod(0o700)
    except OSError:
        pass

    dm = WebKit2.WebsiteDataManager(base_data_directory=str(data_dir),
                                    base_cache_directory=str(cache_dir))
    assert not dm.is_ephemeral(), "セッションの DataManager は永続化が必要です"

    ctx = WebKit2.WebContext(website_data_manager=dm)
    ctx.set_cache_model(WebKit2.CacheModel.WEB_BROWSER)
    cookie_manager = ctx.get_cookie_manager()
    cookie_manager.set_persistent_storage(str(data_dir / "cookies.sqlite"),
                                          WebKit2.CookiePersistentStorage.SQLITE)
    cookie_manager.set_accept_policy(
        ACCEPT_POLICY_KEYS.get(accept_policy, WebKit2.CookieAcceptPolicy.NO_THIRD_PARTY))

    view = WebKit2.WebView(web_context=ctx)
    settings = view.get_settings()
    settings.set_property("enable-developer-extras", True)
    # 実行時メディアガード: 必須シンク要素が無い環境ではメディアを切る
    # （Web プロセスの SIGABRT クラッシュループ防止）。enable-media だけでなく
    # enable-media-stream / enable-webrtc も連動して無効化する（WebRTC 経路でも
    # GStreamer シンクの生成を試みるため）。README の「メディア（音声・動画・
    # WebRTC）を無効化」と一致させる。
    if media_check is None:
        media_check = media_guard_result()
    media_enabled = bool(media_check.enabled)
    settings.set_property("enable-media", media_enabled)
    settings.set_property("enable-media-stream", media_enabled)
    settings.set_property("enable-webrtc", media_enabled)
    # window.open はユーザ操作起点のみ許可（OAuth ポップアップは click から開く）
    settings.set_property("javascript-can-open-windows-automatically", False)
    if safari_compat_ua:
        ua = settings.get_property("user-agent") or ""
        settings.set_property("user-agent", ua + SAFARI_COMPAT_TOKEN)

    return PaneSession(pane_value=pane_value, data_manager=dm, context=ctx,
                       view=view, data_dir=data_dir,
                       media_enabled=media_check.enabled,
                       media_disabled_reason=media_check.reason)


def clear_session_data(session: PaneSession, callback) -> None:
    """サイトデータを API 経由で全消去する（rm -rf しない）。完了で callback()。"""
    def on_done(dm, result) -> None:
        try:
            dm.clear_finish(result)
        finally:
            callback()

    session.data_manager.clear(WebKit2.WebsiteDataTypes.ALL, 0, None, on_done)
