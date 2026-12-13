"""ペイン状態とプローブシグナル（PaneStateProbe.swift の純粋部分の移植）。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum


class PaneState(str, Enum):
    """ペインの推定状態。unknown は「不明」であり、決して確度のない状態を装わない。"""

    GENERATING = "generating"
    IDLE = "idle"
    APPROVAL_WAITING = "approvalWaiting"
    LOGGED_OUT = "loggedOut"
    UNKNOWN = "unknown"

    @property
    def japanese(self) -> str:
        return {
            PaneState.GENERATING: "生成中",
            PaneState.IDLE: "入力待ち",
            PaneState.APPROVAL_WAITING: "承認待ち",
            PaneState.LOGGED_OUT: "未ログイン",
            PaneState.UNKNOWN: "不明",
        }[self]


@dataclass
class ProbeSignals:
    """ページ側 JS が収集する生のシグナル。判定（map）はこの構造体に対する純粋関数。"""

    stop_button: bool = False
    typing_indicator: bool = False
    login_form: bool = False
    approval_dialog: bool = False
    approval_samples: list[str] = field(default_factory=list)
    send_button: bool = False
    chat_input_present: bool = False
    chat_input_empty: bool = True
    url: str = ""
    samples: list[str] = field(default_factory=list)


def map_signals(s: ProbeSignals) -> PaneState:
    """シグナル → 状態。優先順位: 未ログイン > 承認待ち > 生成中 > 入力待ち > 不明。"""
    if s.login_form:
        return PaneState.LOGGED_OUT
    if s.approval_dialog:
        return PaneState.APPROVAL_WAITING
    if s.stop_button or s.typing_indicator:
        return PaneState.GENERATING
    # 実 DOM（2026-12-13）: 空欄時は送信ボタン自体が無く Attach/Dictate のみ。
    # チャット入力欄があり未ログイン/承認/生成中でなければ入力待ちとみなす。
    if s.chat_input_present:
        return PaneState.IDLE
    return PaneState.UNKNOWN


def decode_signals(json_text: str | None) -> ProbeSignals | None:
    """JS の JSON 文字列をデコードする。失敗時は None（推測で埋めない）。"""
    if not isinstance(json_text, str):
        return None
    try:
        raw = json.loads(json_text)
    except (ValueError, TypeError):
        return None
    if not isinstance(raw, dict):
        return None
    defaults = ProbeSignals()
    try:
        return ProbeSignals(
            stop_button=bool(raw.get("stopButton", defaults.stop_button)),
            typing_indicator=bool(raw.get("typingIndicator", defaults.typing_indicator)),
            login_form=bool(raw.get("loginForm", defaults.login_form)),
            approval_dialog=bool(raw.get("approvalDialog", defaults.approval_dialog)),
            approval_samples=list(raw.get("approvalSamples", [])),
            send_button=bool(raw.get("sendButton", defaults.send_button)),
            chat_input_present=bool(raw.get("chatInputPresent", defaults.chat_input_present)),
            chat_input_empty=bool(raw.get("chatInputEmpty", defaults.chat_input_empty)),
            url=str(raw.get("url", "")),
            samples=list(raw.get("samples", [])),
        )
    except (TypeError, ValueError):
        return None
