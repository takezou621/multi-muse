"""制御 API のプロトコル定義（gi 非依存・標準ライブラリのみ）。

トランスポート: AF_UNIX SOCK_STREAM、UTF-8 の JSON Lines（1 行 1 メッセージ）。
  要求: {"v": 1, "id": "...", "token": "<secret>", "op": "...", "params": {...}}
  応答: {"v": 1, "id": "...", "ok": true, "data": {...}}
        {"v": 1, "id": "...", "ok": false, "error": {"code": "...", "message": "...", "details": {...}}}
macOS 版を実装するときも同じ形を使う（README の「制御 API」節を参照）。
"""

from __future__ import annotations

PROTOCOL_VERSION = 1
MAX_LINE_BYTES = 1024 * 1024
MAX_WAIT_SECONDS = 600.0

OPS = ("ping", "status", "send", "wait", "result", "diagnose", "clear_draft")


class ErrorCode:
    UNAUTHORIZED = "UNAUTHORIZED"
    BAD_REQUEST = "BAD_REQUEST"
    UNKNOWN_OP = "UNKNOWN_OP"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"
    PANE_BUSY = "PANE_BUSY"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ControlError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


# ペイン単位の進行（ジョブの panes[*].phase）
DELIVERING = "delivering"
AWAITING_REPLY = "awaiting_reply"
REPLIED = "replied"
UNDELIVERED = "undelivered"
FAILED = "failed"
REPLY_TIMEOUT = "reply_timeout"
TERMINAL_PHASES = frozenset({REPLIED, UNDELIVERED, FAILED, REPLY_TIMEOUT})

UNTIL_REPLY = "reply"
UNTIL_DELIVERY = "delivery"
# 目標（--wait-for）ごとの「到達した」phase と「これ以上待っても変わらない」phase。
# delivery 目標では、届いた後に返信待ちがタイムアウトしたペインも到達として数える。
_REACHED = {UNTIL_REPLY: frozenset({REPLIED}),
            UNTIL_DELIVERY: frozenset({AWAITING_REPLY, REPLIED})}
_SETTLED = {UNTIL_REPLY: TERMINAL_PHASES,
            UNTIL_DELIVERY: TERMINAL_PHASES | {AWAITING_REPLY}}


def _reached(pane: dict, until: str) -> bool:
    if until == UNTIL_DELIVERY and pane.get("delivered"):
        return True
    return pane["phase"] in _REACHED[until]


def settled(phases: list[str], until: str) -> bool:
    """全ペインが目標について確定したか（wait を終えてよいか）。"""
    return all(p in _SETTLED[until] for p in phases)


# ---- 終了コード（multimuse-ctl）----

EXIT_OK = 0
EXIT_INTERNAL = 1
EXIT_USAGE = 2
EXIT_UNREACHABLE = 3
EXIT_UNAUTHORIZED = 4
EXIT_REJECTED = 5
EXIT_PARTIAL = 10
EXIT_ALL_FAILED = 11
EXIT_WAIT_TIMEOUT = 12

EXIT_FOR_ERROR = {
    ErrorCode.UNAUTHORIZED: EXIT_UNAUTHORIZED,
    ErrorCode.BAD_REQUEST: EXIT_USAGE,
    ErrorCode.UNKNOWN_OP: EXIT_USAGE,
    ErrorCode.JOB_NOT_FOUND: EXIT_USAGE,
    ErrorCode.PANE_BUSY: EXIT_REJECTED,
    ErrorCode.INTERNAL_ERROR: EXIT_INTERNAL,
}


def job_exit_code(job: dict, until: str) -> int:
    """ジョブのスナップショット（send/wait/result の data）から終了コードを決める。

    0: 全ペインが目標に到達 / 10: 一部だけ到達 /
    11: 到達 0 で全ペインが確定（未達・失敗） / 12: 到達 0 で待機時間切れ（未確定あり）"""
    phases = [p["phase"] for p in job["panes"].values()]
    reached = sum(1 for p in job["panes"].values() if _reached(p, until))
    if reached == len(phases):
        return EXIT_OK
    if reached > 0:
        return EXIT_PARTIAL
    return EXIT_ALL_FAILED if settled(phases, until) else EXIT_WAIT_TIMEOUT
