"""リンク・ホスト判定（LinkPolicy.swift の移植）。

OAuth で通すことを許可する認証ホストの allowlist と、新規ウィンドウの開き先判定。
"""

from __future__ import annotations

from enum import Enum
from urllib.parse import urlsplit

AUTH_HOST_ALLOWLIST: frozenset[str] = frozenset({
    "accounts.google.com",
    "appleid.apple.com",
    "github.com",
    "login.microsoftonline.com",
    "login.live.com",
    "www.facebook.com",
    "discord.com",
})


def _host_of(url_or_host: str | None) -> str | None:
    """URL か host 文字列か曖昧な入力から host 部を小文字で取り出す。"""
    if not url_or_host:
        return None
    text = str(url_or_host).strip()
    if "://" in text:
        try:
            host = urlsplit(text).hostname
        except ValueError:
            return None
        return host.lower() if host else None
    # スキームなし: host として扱う（ポートが付いていれば落とす）
    host = text.split("/")[0].split(":")[0]
    return host.lower() or None


def is_muse_host(host_or_url: str | None) -> bool:
    host = _host_of(host_or_url)
    if not host:
        return False
    return host == "muse.ai" or host.endswith(".muse.ai")


def media_permission_allowed(uri: str | None, is_pane_body: bool) -> bool:
    """マイク・カメラ等（UserMedia / DeviceInfo）を許可してよいか。
    ペイン本体で、https かつ muse.ai / *.muse.ai のページに限る（http は拒否）。"""
    return is_pane_body and is_secure_muse_url(uri)


def is_secure_muse_url(uri: str | None) -> bool:
    """https かつ muse.ai / *.muse.ai の URL か（http やスキームなしは False）。"""
    if not uri:
        return False
    try:
        scheme = (urlsplit(str(uri).strip()).scheme or "").lower()
    except ValueError:
        return False
    return scheme == "https" and is_muse_host(uri)


class MusePageCheck(Enum):
    MUSE = "muse"
    NOT_MUSE = "notMuse"
    UNKNOWN = "unknown"   # 遷移中。恒久拒否ではなく再試行対象


def classify_muse_page(href: str | None) -> MusePageCheck:
    """ページの location.href から注入先を判定する。about: 系は遷移途中の可能性があるため
    unknown にする（macOS 版と同じ）。"""
    if not href:
        return MusePageCheck.UNKNOWN
    text = str(href).strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return MusePageCheck.UNKNOWN
    if (parts.scheme or "").lower() == "about" or not parts.scheme:
        return MusePageCheck.UNKNOWN
    host = parts.hostname
    if not host:
        return MusePageCheck.UNKNOWN
    # 注入は https の muse.ai に限る（権限判定 media_permission_allowed と同じ基準）
    return MusePageCheck.MUSE if is_secure_muse_url(text) else MusePageCheck.NOT_MUSE


def is_auth_host(host_or_url: str | None) -> bool:
    host = _host_of(host_or_url)
    if not host:
        return False
    if host in AUTH_HOST_ALLOWLIST:
        return True
    return any(host.endswith("." + a) for a in AUTH_HOST_ALLOWLIST)


class NewWindowDecision(Enum):
    IN_APP_POPUP = "inAppPopup"
    EXTERNAL_BROWSER = "externalBrowser"


def decide_new_window(url: str | None, has_popup_features: bool,
                      open_external_links_in_browser: bool) -> NewWindowDecision:
    """判定ルール（順に評価。macOS 版 LinkPolicy と同一）:
    1. url が None / 空 / about: → .inAppPopup（OAuth の popup は空 URL で開くことが多い）
    2. muse.ai 系または認証ホスト → .inAppPopup
    3. javascript: / data: のようなホストなしスキーム → .inAppPopup
    4. windowFeatures に width/height がある → .inAppPopup
    5. open_external_links_in_browser が true → .externalBrowser、false → .inAppPopup
    """
    if not url:
        return NewWindowDecision.IN_APP_POPUP
    text = str(url).strip()
    if not text:
        return NewWindowDecision.IN_APP_POPUP
    try:
        parts = urlsplit(text)
    except ValueError:
        return NewWindowDecision.IN_APP_POPUP
    scheme = (parts.scheme or "").lower()
    if scheme in ("about", ""):
        return NewWindowDecision.IN_APP_POPUP
    host = (parts.hostname or "").lower()
    if host:
        if is_muse_host(host) or is_auth_host(host):
            return NewWindowDecision.IN_APP_POPUP
    elif scheme in ("javascript", "data"):
        return NewWindowDecision.IN_APP_POPUP
    if has_popup_features:
        return NewWindowDecision.IN_APP_POPUP
    return (NewWindowDecision.EXTERNAL_BROWSER if open_external_links_in_browser
            else NewWindowDecision.IN_APP_POPUP)
