"""WebView のポリシーシグナル（decide-policy / permission-request）と接続のまとめ。

- トップレベル遷移は止めない（§6.2）。
- 表示不能 MIME / Content-Disposition: attachment のレスポンスは download()（§6.3）。
- 権限: https の muse.ai ホストかつペイン本体の UserMedia（マイク・カメラ）と DeviceInfo
  のみ許可、それ以外（ポップアップ・http を含む）はすべて拒否（§6.4）。
- run-file-chooser（ファイル添付）と script-dialog は既定ハンドラに任せる（§6.5）。
"""

from __future__ import annotations

from typing import Callable, Optional

import gi

gi.require_version("WebKit2", "4.1")
from gi.repository import WebKit2  # noqa: E402

from ..core import link_policy

ATTACHMENT_DISPOSITION = "attachment"


def on_decide_policy(view, decision, decision_type=None) -> None:
    """decide-policy は (view, decision, PolicyDecisionType) で来る。
    トップレベル遷移は止めない。NEW_WINDOW_ACTION は use() して create に委ねる
    （webkit2gtk では新ウィンドウの実処理は create シグナルで行う: S7 検証済み）。"""
    if isinstance(decision, WebKit2.ResponsePolicyDecision):
        response = decision.get_response()
        if not decision.is_mime_type_supported():
            decision.download()
            return
        try:
            headers = response.get_http_headers()
            disposition = ""
            if headers is not None:
                disposition = (headers.get_one("Content-Disposition") or "").lower()
        except Exception:
            disposition = ""
        if ATTACHMENT_DISPOSITION in disposition:
            decision.download()
            return
    # ナビゲーション（トップレベル遷移・新ウィンドウ起点）は止めない
    decision.use()


def on_permission_request(view, request, *, is_pane_body: bool,
                          external_decider: Optional[Callable[[str, object], bool]] = None) -> bool:
    """権限要求。UserMedia（マイク・カメラ）と DeviceInfo は muse ホストのペイン本体のみ許可。

    - is_pane_body: この view がペイン本体か（ポップアップでは拒否）
    - 戻り値 True = ハンドラで処理済み
    """
    allowed_types = (WebKit2.UserMediaPermissionRequest,
                     WebKit2.DeviceInfoPermissionRequest)
    if isinstance(request, allowed_types):
        uri = ""
        try:
            uri = view.get_uri() or ""
        except Exception:
            pass
        if link_policy.media_permission_allowed(uri, is_pane_body):
            request.allow()
        else:
            request.deny()
        return True
    # Notification / Geolocation / PointerLock / MediaKey / XR / Clipboard 等は拒否
    request.deny()
    return True


def connect_common(view, *, on_web_process_terminated: Optional[Callable[..., None]] = None,
                   on_title_changed: Optional[Callable[[str], None]] = None,
                   on_loading_changed: Optional[Callable[[bool], None]] = None,
                   on_uri_changed: Optional[Callable[[str], None]] = None) -> None:
    """ペイン本体・ポップアップ共通の接続。"""
    if on_web_process_terminated is not None:
        view.connect("web-process-terminated",
                     lambda v, reason: on_web_process_terminated(v, reason))
    if on_title_changed is not None:
        view.connect("notify::title", lambda v, *_: on_title_changed(v.get_title() or ""))
    if on_loading_changed is not None:
        view.connect("notify::is-loading",
                     lambda v, *_: on_loading_changed(v.get_property("is-loading")))
    if on_uri_changed is not None:
        view.connect("notify::uri", lambda v, *_: on_uri_changed(v.get_uri() or ""))
