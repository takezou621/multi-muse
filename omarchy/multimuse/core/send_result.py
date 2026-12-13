"""注入送信の結果型と日本語理由（ChatInjector.swift の純粋部分の移植）。"""

from __future__ import annotations

import json
from dataclasses import dataclass

FAILURE_REASON_JP: dict[str, str] = {
    "no-input": "入力欄が見つかりません",
    "set-value-failed": "入力への書き込みに失敗しました",
    "evaluate-failed": "ページの評価に失敗しました",
    "send-not-confirmed": "送信を確認できませんでした（入力欄がクリアされません）",
    "send-not-executed": "送信ボタンが見つからず送信できません",
    "not-muse-host": "muse.ai 以外のページには送信できません",
    "host-unknown": "ページの状態を確認できませんでした（muse.ai かどうか不明）",
    "input-not-empty": "入力欄に下書きがあるため送信しません",
    "input-unknown": "入力欄の状態を確認できませんでした",
    "pane-unavailable": "ペインが利用できません",
    "js-mismatch": "JS 不整合のため送信しません（tools/extract_js.py で再生成してください）",
    "input-mismatch": "入力欄の内容が一致しないため再送しません",
    "no-send-target": "送信操作の対象が見つかりません",
    "clear-failed": "入力欄を消去できませんでした",
    "pane-generating": "生成中のため送信を保留中",
    "pane-approval-waiting": "承認待ちのため送信を保留中",
    "pane-queued": "他の送信の完了を待っています",
    "pane-logged-out": "未ログインのため送信できません",
    "probe-failed": "ページ状態を確認できません",
}


@dataclass
class SendResult:
    """JS 注入 + 送信操作 + 事後確認までの結果。ok はサーバ送達を保証しない。"""

    ok: bool
    reason: str | None = None
    send_method: str | None = None   # "button" | "enter"
    input_selector: str | None = None
    candidates: int = 0

    @property
    def failure_reason_jp(self) -> str | None:
        if self.ok:
            return None
        return FAILURE_REASON_JP.get(self.reason or "",
                                     f"失敗（{self.reason or 'unknown'}）")

    @property
    def method_label(self) -> str:
        return {"button": "送信ボタン", "enter": "Enter 送信"}.get(self.send_method or "", "")

    @classmethod
    def parse(cls, json_text: str | None) -> "SendResult":
        """JS 側は失敗時に全フィールドを返すとは限らないため、欠損キーに耐える。"""
        try:
            raw = json.loads(json_text) if isinstance(json_text, str) else None
        except (ValueError, TypeError):
            raw = None
        if not isinstance(raw, dict) or "ok" not in raw:
            return cls(ok=False, reason="parse-failed")
        return cls(
            ok=bool(raw["ok"]),
            reason=raw.get("reason"),
            send_method=raw.get("sendMethod"),
            input_selector=raw.get("inputSelector"),
            candidates=int(raw.get("candidates", 0) or 0),
        )


@dataclass
class InjectionOutcome:
    """注入 JS が返す生の結果（送信実行の別フィールド付き）。"""

    ok: bool
    reason: str | None = None
    send_executed: bool | None = None
    send_method: str | None = None
    input_selector: str | None = None
    candidates: int | None = None

    @classmethod
    def parse(cls, json_text: str | None) -> "InjectionOutcome | None":
        try:
            raw = json.loads(json_text) if isinstance(json_text, str) else None
        except (ValueError, TypeError):
            raw = None
        if not isinstance(raw, dict) or "ok" not in raw:
            return None
        return cls(ok=bool(raw["ok"]), reason=raw.get("reason"),
                   send_executed=(raw["sendExecuted"] if "sendExecuted" in raw else None),
                   send_method=raw.get("sendMethod"),
                   input_selector=raw.get("inputSelector"),
                   candidates=(raw.get("candidates") if "candidates" in raw else None))


@dataclass
class ClearCheck:
    """事後確認 JS（confirm_cleared）が返す結果。"""

    present: bool = False
    empty: bool = True

    @classmethod
    def parse(cls, json_text: str | None) -> "ClearCheck | None":
        try:
            raw = json.loads(json_text) if isinstance(json_text, str) else None
        except (ValueError, TypeError):
            raw = None
        if not isinstance(raw, dict) or "present" not in raw or "empty" not in raw:
            return None
        return cls(present=bool(raw["present"]), empty=bool(raw["empty"]))

    @property
    def blocked(self) -> bool:
        """下書きあり = present かつ empty でない。"""
        return self.present and not self.empty


@dataclass
class ResubmitOutcome:
    """resubmit JS の戻り値。input-mismatch は「書き換えられたか送信済み」なので
    呼び出し側は何もしない。"""

    ok: bool
    send_method: str | None = None
    reason: str | None = None

    @classmethod
    def parse(cls, json_text: str | None) -> "ResubmitOutcome":
        try:
            raw = json.loads(json_text) if isinstance(json_text, str) else None
        except (ValueError, TypeError):
            raw = None
        if not isinstance(raw, dict) or "ok" not in raw:
            return cls(ok=False, reason="evaluate-failed")
        return cls(ok=bool(raw["ok"]), send_method=raw.get("sendMethod"),
                   reason=raw.get("reason"))
