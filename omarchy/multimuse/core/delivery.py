"""到達確認の状態機械（DeliveryTracker.swift の移植、設計 §2/§3）。

定数と遷移規則は Swift 正本と同じ。時刻は float 秒（実行時は time.monotonic、
テストでは任意の値を注入する）。1 送信に対して「出現」と「反応」を観測し、
確認できるまでリトライ / 再送する。二重送信の防止規則は Swift 版と同一。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Optional
from uuid import uuid4

if TYPE_CHECKING:
    from .send_result import SendResult


class DeliveryOrigin(str, Enum):
    BROADCAST = "broadcast"
    TASK = "task"
    NUDGE = "nudge"
    RELAY = "relay"
    MANUAL_RESEND = "manualResend"

    @property
    def japanese(self) -> str:
        return {"broadcast": "ブロードキャスト", "task": "タスク", "nudge": "ナッジ",
                "relay": "転送", "manualResend": "再送"}[self.value]


class DeliveryPhase(str, Enum):
    WAITING_READY = "waitingReady"
    AWAITING_APPEARANCE = "awaitingAppearance"
    AWAITING_REACTION = "awaitingReaction"
    DELIVERED = "delivered"
    UNDELIVERED = "undelivered"

    @property
    def is_running(self) -> bool:
        return self in (DeliveryPhase.WAITING_READY, DeliveryPhase.AWAITING_APPEARANCE,
                        DeliveryPhase.AWAITING_REACTION)


class DeliveryIssue(str, Enum):
    LOGGED_OUT = "loggedOut"
    APPROVAL_WAITING = "approvalWaiting"
    GENERATING = "generating"
    OFF_CHAT = "offChat"
    LOADING = "loading"
    DRAFT_PRESENT = "draftPresent"
    INJECT_FAILED = "injectFailed"
    SEND_BUTTON_MISSING = "sendButtonMissing"
    SEND_NOT_CONFIRMED = "sendNotConfirmed"
    NOT_APPEARED = "notAppeared"
    NO_REACTION = "noReaction"
    PROBE_FAILED = "probeFailed"
    JS_MISMATCH = "jsMismatch"

    @property
    def japanese(self) -> str:
        return {
            DeliveryIssue.LOGGED_OUT: "未ログインのため送信できません",
            DeliveryIssue.APPROVAL_WAITING: "承認待ちのため送信を保留中",
            DeliveryIssue.GENERATING: "生成中のため送信を保留中",
            DeliveryIssue.OFF_CHAT: "チャット画面以外を表示中（別画面）",
            DeliveryIssue.LOADING: "ページ読み込み中",
            DeliveryIssue.DRAFT_PRESENT: "入力欄に下書きがあるため保留中",
            DeliveryIssue.INJECT_FAILED: "入力欄に書き込めませんでした",
            DeliveryIssue.SEND_BUTTON_MISSING: "送信ボタンが見つかりません（入力済み・未送信）",
            DeliveryIssue.SEND_NOT_CONFIRMED: "送信操作が反映されません（入力欄が残っています）",
            DeliveryIssue.NOT_APPEARED: "会話にメッセージが表示されません",
            DeliveryIssue.NO_REACTION: "表示済みですが反応がありません",
            DeliveryIssue.PROBE_FAILED: "ページ状態を確認できません",
            DeliveryIssue.JS_MISMATCH: "JS 不整合（Omarchy）",
        }[self]

    @property
    def short_jp(self) -> str:
        return {
            DeliveryIssue.LOGGED_OUT: "未ログイン",
            DeliveryIssue.APPROVAL_WAITING: "承認待ち",
            DeliveryIssue.GENERATING: "生成中",
            DeliveryIssue.OFF_CHAT: "別画面",
            DeliveryIssue.LOADING: "読み込み中",
            DeliveryIssue.DRAFT_PRESENT: "下書きあり",
            DeliveryIssue.INJECT_FAILED: "注入失敗",
            DeliveryIssue.SEND_BUTTON_MISSING: "送信ボタン不明",
            DeliveryIssue.SEND_NOT_CONFIRMED: "送信未確認",
            DeliveryIssue.NOT_APPEARED: "会話に表示されない",
            DeliveryIssue.NO_REACTION: "反応なし",
            DeliveryIssue.PROBE_FAILED: "状態確認不能",
            DeliveryIssue.JS_MISMATCH: "JS不整合",
        }[self]


class DeliveryReaction(str, Enum):
    GENERATING = "generating"
    NEW_ASSISTANT = "newAssistant"
    APPROVAL = "approval"


@dataclass
class DeliveryTiming:
    fast_poll_interval: float = 0.5
    fast_window_seconds: float = 6.0
    poll_interval: float = 1.0
    appear_timeout: float = 8.0
    resubmit_after: float = 2.0
    max_injections: int = 3
    max_resubmits: int = 2
    no_reaction_notice: float = 15.0
    deadline: float = 55.0
    # deadline までの残り時間がこの秒数に足りないときは注入・再送を始めない
    # （ボタン出現待ちポーリング最大 1.5 秒 + クリア待ち 0.7 秒を含む注入 1 回分に
    # 足りないと、半端な注入のまま deadline を迎える。watchdog と注入の競合を避ける）
    injection_reserve_seconds: float = 3.0


STANDARD_TIMING = DeliveryTiming()


@dataclass
class DeliveryBaseline:
    user_matches: int = 0
    loose_matches: int = 0
    assistant_count: int = 0
    last_assistant_sig: Optional[str] = None
    last_block_matches: bool = False

    @classmethod
    def from_probe(cls, probe: "DeliveryProbeResult") -> "DeliveryBaseline":
        return cls(user_matches=probe.user_matches, loose_matches=probe.loose_matches,
                   assistant_count=probe.assistant_count,
                   last_assistant_sig=probe.last_assistant_sig,
                   last_block_matches=probe.last_block_matches)


@dataclass
class DeliveryProbeResult:
    """delivery probe の戻り値。欠けたキーは既定値で受け入れる。"""

    ok: bool
    reason: Optional[str] = None
    url: Optional[str] = None
    input_present: bool = False
    input_empty: bool = True
    input_has_needle: bool = False
    user_matches: int = 0
    loose_matches: int = 0
    last_block_matches: bool = False
    # 強い階層セレクタが捉えた会話のユーザー発言の総数（needle と無関係）。
    # 検出器が実機の DOM に合っているか（blind 判定）に使う。
    user_total: int = 0
    assistant_count: int = 0
    last_assistant_sig: Optional[str] = None
    tier: Optional[str] = None
    samples: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, json_text: Optional[str]) -> Optional["DeliveryProbeResult"]:
        try:
            raw = json.loads(json_text) if isinstance(json_text, str) else None
        except (ValueError, TypeError):
            raw = None
        if not isinstance(raw, dict) or "ok" not in raw:
            return None
        samples = raw.get("samples")
        return cls(ok=bool(raw["ok"]), reason=raw.get("reason"), url=raw.get("url"),
                   input_present=bool(raw.get("inputPresent", False)),
                   input_empty=bool(raw.get("inputEmpty", True)),
                   input_has_needle=bool(raw.get("inputHasNeedle", False)),
                   user_matches=int(raw.get("userMatches", 0) or 0),
                   loose_matches=int(raw.get("looseMatches", 0) or 0),
                   last_block_matches=bool(raw.get("lastBlockMatches", False)),
                   user_total=int(raw.get("userTotal", 0) or 0),
                   assistant_count=int(raw.get("assistantCount", 0) or 0),
                   last_assistant_sig=raw.get("lastAssistantSig"),
                   tier=raw.get("tier"),
                   samples=list(samples) if isinstance(samples, list) else [])


@dataclass
class DeliveryObservation:
    """1 回の観測（now は float 秒）。probe は評価できなければ None。"""

    now: float
    pane_state: Optional[object] = None     # PaneState | None
    probe: Optional[DeliveryProbeResult] = None
    is_loading: bool = False


@dataclass(frozen=True)
class DeliveryAction:
    """next() の戻り値。kind は wait / inject / resubmit / finishDelivered / finishUndelivered。"""

    kind: str
    require_empty_input: Optional[bool] = None
    issue: Optional[DeliveryIssue] = None


def _pane_state_value(state) -> Optional[str]:
    if state is None:
        return None
    return getattr(state, "value", state)


def deferral_reason(issue: "DeliveryIssue") -> Optional[str]:
    """delivery の待機理由を relay の見送り（再試行対象）reason コードに写像する。
    待機理由が出た時点で最初の注入結果として見送りを返し、relay は従来の
    defer_relay（クールダウン後の再試行）に到達できる。relay の上限カウント
    （core.relay.DEFERRAL_LIMIT_EXEMPT_REASONS）と表示文言（FAILURE_REASON_JP）
    はこのコードで判定するので、日本語文を渡さないこと。
    - APPROVAL_WAITING は実行待ち（pane-queued、旧 pane-busy）と別コードにして
      上限カウントの対象にする（N-1b: 承認待ちは無限に続く恐れがある）。
    - PROBE_FAILED は「注入前の probe 失敗」＝書き込みを試みていない状態なので、
      書き込みの成否不明（wrote_or_possibly_sent に含まれる）の注入時
      evaluate-failed とは区別する（N-3）。"""
    return {
        DeliveryIssue.DRAFT_PRESENT: "input-not-empty",
        DeliveryIssue.GENERATING: "pane-generating",
        DeliveryIssue.APPROVAL_WAITING: "pane-approval-waiting",
        DeliveryIssue.LOGGED_OUT: "pane-logged-out",
        DeliveryIssue.OFF_CHAT: "host-unknown",
        DeliveryIssue.LOADING: "host-unknown",
        DeliveryIssue.PROBE_FAILED: "probe-failed",
    }.get(issue)


def wrote_or_possibly_sent(result: Optional[SendResult]) -> bool:
    """relay から見て「入力欄への書き込みまで至った、または至ったか不明だが
    実際には送信されている可能性がある」結果か。
    - ok / send-not-executed / send-not-confirmed: 書き込みまで至った（評価は
      成功している。送信クリックの成否だけが不明）。
    - evaluate-failed: 評価がタイムアウトを含めて失敗したため書き込みの成否も
      不明だが、実際には書き込まれて送信されている可能性がある。
    これらの結果のときは relay を再試行（defer）せず delivery に送信・出現確認を
    任せる。delivery には baseline があるので出現・反応の追跡を続けられ、
    書き込まれていなければ出現タイムアウト後の再注入で救われる。"""
    if result is None:
        return False
    if result.ok:
        return True
    return result.reason in ("send-not-executed", "send-not-confirmed", "evaluate-failed")


def cancellable_first_injection(result: Optional[SendResult]) -> bool:
    """relay の見送りで delivery を静かに止めてよいか。
    書き込みまで至った（可能性のある）結果は止めない（wrote_or_possibly_sent 参照）。
    注入前に確定した失敗（no-input など）だけを止める。"""
    return not wrote_or_possibly_sent(result)


@dataclass
class DeliverySnapshot:
    """UI・履歴・セルフテストが読む簡易スナップショット。"""

    id: str
    pane: object
    origin: str
    batch_id: Optional[str]
    phase: DeliveryPhase
    issue: Optional[DeliveryIssue]
    attempts: int
    resubmits: int
    elapsed: float
    t_appear: Optional[float]
    t_react: Optional[float]
    appearance_verified: bool
    duplicate_suspected: bool
    reacted: bool
    finished_at: Optional[float]
    # 実際に送信した（注入 ok / 再送クリック ok の）時刻。タスクの完了判定の
    # 「送信以降」の基準にする。まだ送信していない（注入前の失敗・待機中）は None。
    last_sent_at: Optional[float]
    # 以下は制御 API（multimuse-ctl）向け。monotonic の実行開始時刻・反応の種類・
    # 最初の注入直前に数えたアシスタント発言数（同一文の返答を新規と判定するため）。
    started_at: Optional[float] = None
    reaction: Optional[str] = None
    baseline_assistant_count: Optional[int] = None


@dataclass
class Delivery:
    """1 送信の到達確認（純粋な状態遷移。JS・タスクを持たない）。"""

    pane: object
    origin: DeliveryOrigin
    text: str
    require_empty_input: bool
    started_at: float
    timing: DeliveryTiming = field(default_factory=DeliveryTiming)
    id: str = field(default_factory=lambda: str(uuid4()))
    batch_id: Optional[str] = None
    # 注入前に入力欄で見つけた送信文を「前回の delivery の残り」とみなして再送クリック
    # してよいか（既定: Swift 版と同じ）。制御 API は False: 送信文を含む入力欄は
    # ユーザーの下書きかもしれないので、自分で注入するまでは下書きとして扱う。
    adopt_stale_input: bool = True
    phase: DeliveryPhase = DeliveryPhase.WAITING_READY
    attempts: int = 0
    resubmits: int = 0
    baseline: Optional[DeliveryBaseline] = None
    last_sent_at: Optional[float] = None
    # 直近の再送クリックの時刻（waitingReady での連続 resubmit の間隔制御に使う）
    last_resubmit_at: Optional[float] = None
    appeared_at: Optional[float] = None
    reacted_at: Optional[float] = None
    reaction: Optional[DeliveryReaction] = None
    appearance_verified: bool = False
    duplicate_suspected: bool = False
    issue: Optional[DeliveryIssue] = None
    finished_at: Optional[float] = None
    first_injection_result: Optional[object] = None    # SendResult
    cancelled: bool = False

    # ---- 基本操作 ----

    def is_terminal(self) -> bool:
        return self.phase in (DeliveryPhase.DELIVERED, DeliveryPhase.UNDELIVERED)

    def elapsed(self, now: float) -> float:
        end = self.finished_at if (self.is_terminal() and self.finished_at is not None) else now
        return end - self.started_at

    def begin(self, at: float) -> None:
        """キュー待ちを実際の実行開始時刻へ合わせる（deadline の起点を揃える）。"""
        if self.phase == DeliveryPhase.WAITING_READY and self.last_sent_at is None and self.attempts == 0:
            self.started_at = at

    def set_baseline(self, baseline: DeliveryBaseline) -> None:
        self.baseline = baseline

    def cancel(self) -> None:
        self.cancelled = True

    # ---- 判定（設計 §2.3）----

    def _appearance_detected(self, probe: DeliveryProbeResult) -> bool:
        if not probe.ok or self.baseline is None:
            return False
        base = self.baseline
        # tier は診断用のため判定に使わない（Swift 版と同じ）
        if probe.user_matches > base.user_matches:
            return True
        if probe.loose_matches > base.loose_matches:
            return True
        if probe.last_block_matches and not base.last_block_matches:
            return True
        return False

    def _duplicate_detected(self, probe: DeliveryProbeResult) -> bool:
        if not probe.ok or self.baseline is None:
            return False
        base = self.baseline
        return (probe.user_matches >= base.user_matches + 2
                or probe.loose_matches >= base.loose_matches + 2)

    def _detector_blind(self, probe: DeliveryProbeResult) -> bool:
        """強い階層（ユーザー発言）セレクタが会話のユーザー発言を 1 つも捉えられて
        いない（user_total == 0）のにアシスタント要素は見えている状態。検出器の
        強い階層が実機の DOM に合っていない可能性が高く、出現検知は弱い階層と
        末尾ブロックだけに頼ることになる。needle が見つからないとき「まだ描画されて
        いない」と区別できず再注入は二重送信につながるため、反応の観測だけを続けて
        deadline で終わらせる。既存会話で送信文だけが見つからない（user_total > 0）
        ケースは検出器が機能しているので、通常どおり出現タイムアウトからの再注入に
        任せる。"""
        return probe.ok and probe.user_total == 0 and probe.assistant_count > 0

    def _reaction_detected(self, obs: DeliveryObservation) -> Optional[DeliveryReaction]:
        if self.last_sent_at is None or obs.now < self.last_sent_at:
            return None
        if obs.probe is not None and obs.probe.ok and self.baseline is not None:
            if obs.probe.assistant_count > self.baseline.assistant_count:
                return DeliveryReaction.NEW_ASSISTANT
            sig = obs.probe.last_assistant_sig
            base_sig = self.baseline.last_assistant_sig
            if sig is not None and base_sig is not None and sig != base_sig:
                return DeliveryReaction.NEW_ASSISTANT
        state_value = _pane_state_value(obs.pane_state)
        if state_value == "generating":
            return DeliveryReaction.GENERATING
        if state_value == "approvalWaiting":
            return DeliveryReaction.APPROVAL
        return None

    # ---- 遷移（設計 §2.4）----

    def next(self, obs: DeliveryObservation) -> DeliveryAction:
        if self.is_terminal() or self.cancelled:
            return DeliveryAction("wait")
        if obs.now - self.started_at >= self.timing.deadline:
            issue = self.issue or self._default_issue()
            self.finish_undelivered(issue, obs.now)
            return DeliveryAction("finishUndelivered", issue=issue)
        if self.phase == DeliveryPhase.WAITING_READY:
            return self._next_waiting_ready(obs)
        if self.phase == DeliveryPhase.AWAITING_APPEARANCE:
            return self._next_awaiting_appearance(obs)
        if self.phase == DeliveryPhase.AWAITING_REACTION:
            return self._next_awaiting_reaction(obs)
        return DeliveryAction("wait")

    def _next_waiting_ready(self, obs: DeliveryObservation) -> DeliveryAction:
        # 再注入待ちの間に出現していたら注入しない（二重送信防止）
        if self.appeared_at is not None or (obs.probe is not None
                                            and self._appearance_detected(obs.probe)):
            if self.appeared_at is None:
                self.appeared_at = obs.now
            self.issue = None
            self.phase = DeliveryPhase.AWAITING_REACTION
            return DeliveryAction("wait")
        if obs.is_loading:
            self.issue = DeliveryIssue.LOADING
            return DeliveryAction("wait")
        if obs.probe is not None and not obs.probe.ok:
            if obs.probe.reason == "js-mismatch":
                self.finish_undelivered(DeliveryIssue.JS_MISMATCH, obs.now)
                return DeliveryAction("finishUndelivered", issue=DeliveryIssue.JS_MISMATCH)
            self.issue = (DeliveryIssue.OFF_CHAT if obs.probe.reason == "not-muse-host"
                          else DeliveryIssue.PROBE_FAILED)
            return DeliveryAction("wait")
        if obs.probe is None:
            self.issue = DeliveryIssue.PROBE_FAILED
            return DeliveryAction("wait")
        state_value = _pane_state_value(obs.pane_state)
        if state_value == "loggedOut":
            self.issue = DeliveryIssue.LOGGED_OUT
            return DeliveryAction("wait")
        if state_value == "approvalWaiting":
            self.issue = DeliveryIssue.APPROVAL_WAITING
            return DeliveryAction("wait")
        if state_value == "generating":
            self.issue = DeliveryIssue.GENERATING
            return DeliveryAction("wait")
        probe = obs.probe
        if not probe.input_present:
            self.issue = DeliveryIssue.OFF_CHAT
            return DeliveryAction("wait")
        # 入力欄の送信文を自分の注入の残りとみなせるのは、実際に書き込んだ（かもしれない）
        # 後だけ（last_sent_at は書き込み済み・送信未確認の結果でだけ入る）。未書き込みの
        # 失敗（input-not-empty 等）の後に attempts だけで判断すると、送信文を含む
        # ユーザーの下書きを再送クリックで送ってしまう。
        own_text = probe.input_has_needle and (self.adopt_stale_input
                                               or self.last_sent_at is not None)
        if self.require_empty_input and not probe.input_empty and not own_text:
            self.issue = DeliveryIssue.DRAFT_PRESENT
            return DeliveryAction("wait")
        if own_text:
            # 前回の delivery が入力欄に残した文を送り直す。出現判定の基準を
            # この観測から確定しないと、再送クリックが成功しても出現を検知できず
            # （baseline が None のため）、クリア後の再注入で二重送信になる。
            if self.baseline is None:
                self.set_baseline(DeliveryBaseline.from_probe(probe))
            if self.resubmits >= self.timing.max_resubmits:
                self.issue = DeliveryIssue.SEND_NOT_CONFIRMED
                return DeliveryAction("wait")
            # 送信と再送クリックの両方を最新側で見る（awaitingAppearance と同じ基準）
            candidates = [t for t in (self.last_resubmit_at, self.last_sent_at)
                          if t is not None]
            last_send = max(candidates) if candidates else None
            if last_send is not None and obs.now - last_send < self.timing.resubmit_after:
                self.issue = DeliveryIssue.SEND_NOT_CONFIRMED
                return DeliveryAction("wait")
            return DeliveryAction("resubmit")
        return DeliveryAction("inject", require_empty_input=self.attempts > 0 or self.require_empty_input)

    def _next_awaiting_appearance(self, obs: DeliveryObservation) -> DeliveryAction:
        now = obs.now
        # 出現を先に確かめる（反応と同時に観測されたら「表示あり」と記録する）
        if obs.probe is not None and self._appearance_detected(obs.probe):
            if self.appeared_at is None:
                self.appeared_at = now
            if self._duplicate_detected(obs.probe):
                self.duplicate_suspected = True
            self.appearance_verified = True
            self.issue = None
            self.phase = DeliveryPhase.AWAITING_REACTION
            return DeliveryAction("wait")
        reaction = self._reaction_detected(obs)
        if reaction is not None:
            self._record_reaction(reaction, now)
            self.finish_delivered(now)
            return DeliveryAction("finishDelivered")
        if self.last_sent_at is None:
            return DeliveryAction("wait")
        # resubmit 判定は再送クリック（失敗も含む）の直後にも間隔を置く（N6）。
        # last_sent_at だけを見ると record_resubmit(失敗) の後で間隔を守らず連打する。
        # appear_timeout は設計 §2.4 のとおり「各注入の送信から」のまま。
        last_attempt = max(t for t in (self.last_sent_at, self.last_resubmit_at)
                           if t is not None)
        since_attempt = now - last_attempt
        if (since_attempt >= self.timing.resubmit_after
                and obs.probe is not None and obs.probe.ok and obs.probe.input_has_needle
                and self.resubmits < self.timing.max_resubmits):
            return DeliveryAction("resubmit")
        if now - self.last_sent_at >= self.timing.appear_timeout:
            if obs.probe is not None and obs.probe.ok:
                if self.attempts < self.timing.max_injections and obs.probe.input_empty:
                    if self._detector_blind(obs.probe):
                        # 検出器が実機の DOM に合っていない可能性が高い。再注入すると
                        # 二重送信の危険があるため、反応の観測だけを続けて deadline で
                        # 終わらせる（反応を観測したら delivered になる経路は維持）。
                        self.issue = DeliveryIssue.NOT_APPEARED
                        return DeliveryAction("wait")
                    # 次の tick で再注入（waitingReady で出現を再確認してから）
                    self.phase = DeliveryPhase.WAITING_READY
                    return DeliveryAction("wait")
                if not obs.probe.input_empty:
                    # 送信文がまだ入力欄にある: 送信操作が反映されていない
                    if self.issue not in (DeliveryIssue.SEND_NOT_CONFIRMED, DeliveryIssue.SEND_BUTTON_MISSING):
                        self.issue = DeliveryIssue.SEND_NOT_CONFIRMED
                    return DeliveryAction("wait")
                self.issue = DeliveryIssue.NOT_APPEARED
                return DeliveryAction("wait")
            # プローブ不能: 現在の issue のまま待機（deadline で終端する）
            return DeliveryAction("wait")
        return DeliveryAction("wait")

    def _next_awaiting_reaction(self, obs: DeliveryObservation) -> DeliveryAction:
        reaction = self._reaction_detected(obs)
        if reaction is not None:
            self._record_reaction(reaction, obs.now)
            self.finish_delivered(obs.now)
            return DeliveryAction("finishDelivered")
        state_value = _pane_state_value(obs.pane_state)
        if state_value == "loggedOut":
            self.issue = DeliveryIssue.LOGGED_OUT
            return DeliveryAction("wait")
        if self.appeared_at is not None and obs.now - self.appeared_at >= self.timing.no_reaction_notice:
            self.issue = DeliveryIssue.NO_REACTION
        return DeliveryAction("wait")

    def _record_reaction(self, reaction: DeliveryReaction, at: float) -> None:
        if self.reaction is None:
            self.reaction = reaction
            self.reacted_at = at

    def _default_issue(self) -> DeliveryIssue:
        if self.issue is not None:
            return self.issue
        if self.phase == DeliveryPhase.AWAITING_REACTION:
            return DeliveryIssue.NO_REACTION
        if self.phase == DeliveryPhase.AWAITING_APPEARANCE:
            return DeliveryIssue.NOT_APPEARED
        return DeliveryIssue.PROBE_FAILED

    # ---- 注入結果の反映（設計 §2.4 の表）----

    def record_injection(self, result, at: float) -> None:
        """注入の結果（SendResult）を反映する。"""
        # 終端後の遅着きの結果で状態を動かさない（phase・attempts を壊さない）
        if self.is_terminal() or self.cancelled:
            return
        if self.first_injection_result is None:
            self.first_injection_result = result
        self.attempts += 1
        if result.reason == "js-mismatch":
            self.finish_undelivered(DeliveryIssue.JS_MISMATCH, at)
            return
        if result.ok:
            self.phase = DeliveryPhase.AWAITING_APPEARANCE
            self.last_sent_at = at
            self.issue = None
            return
        reason = result.reason
        if reason == "send-not-executed":
            self.phase = DeliveryPhase.AWAITING_APPEARANCE
            self.last_sent_at = at
            self.issue = DeliveryIssue.SEND_BUTTON_MISSING
        elif reason == "send-not-confirmed":
            self.phase = DeliveryPhase.AWAITING_APPEARANCE
            self.last_sent_at = at
            self.issue = DeliveryIssue.SEND_NOT_CONFIRMED
        elif reason == "evaluate-failed":
            # 評価がタイムアウトしただけで、実際には書き込まれて送信されている
            # 可能性がある。即時の再注入は二重送信につながるため send-not-confirmed
            # と同じ扱いにし、appear_timeout と出現再確認を経てから再注入する。
            self.phase = DeliveryPhase.AWAITING_APPEARANCE
            self.last_sent_at = at
            self.issue = DeliveryIssue.PROBE_FAILED
        elif reason in ("no-input", "set-value-failed"):
            self.phase = DeliveryPhase.WAITING_READY
            self.issue = DeliveryIssue.INJECT_FAILED
        elif reason == "input-not-empty":
            self.phase = DeliveryPhase.WAITING_READY
            self.issue = DeliveryIssue.DRAFT_PRESENT
        elif reason == "input-unknown":
            self.phase = DeliveryPhase.WAITING_READY
            self.issue = DeliveryIssue.PROBE_FAILED
        elif reason in ("not-muse-host", "host-unknown"):
            self.phase = DeliveryPhase.WAITING_READY
            self.issue = DeliveryIssue.OFF_CHAT
        else:
            self.phase = DeliveryPhase.WAITING_READY
            self.issue = DeliveryIssue.PROBE_FAILED

    def record_resubmit(self, ok: bool, at: float) -> None:
        # 終端後の遅着きの結果で状態を動かさない（resubmits を壊さない）
        if self.is_terminal() or self.cancelled:
            return
        self.resubmits += 1
        self.last_resubmit_at = at
        if ok:
            # クリックで送信できた: 以後は注入後と同じく出現・反応を監視する
            self.phase = DeliveryPhase.AWAITING_APPEARANCE
            self.last_sent_at = at
            self.issue = None

    # ---- 終端 ----

    def finish_delivered(self, at: float) -> None:
        if self.is_terminal():
            return
        self.phase = DeliveryPhase.DELIVERED
        self.issue = None
        self.finished_at = at

    def finish_undelivered(self, issue: DeliveryIssue, at: float) -> None:
        if self.is_terminal():
            return
        self.phase = DeliveryPhase.UNDELIVERED
        self.issue = issue
        self.finished_at = at

    def snapshot(self, now: float) -> DeliverySnapshot:
        return DeliverySnapshot(
            id=self.id, pane=self.pane, origin=self.origin.value,
            batch_id=self.batch_id, phase=self.phase, issue=self.issue,
            attempts=self.attempts, resubmits=self.resubmits,
            elapsed=self.elapsed(now),
            t_appear=(None if self.appeared_at is None else self.appeared_at - self.started_at),
            t_react=(None if self.reacted_at is None else self.reacted_at - self.started_at),
            appearance_verified=self.appearance_verified,
            duplicate_suspected=self.duplicate_suspected,
            reacted=self.reaction is not None,
            finished_at=self.finished_at,
            last_sent_at=self.last_sent_at,
            started_at=self.started_at,
            reaction=None if self.reaction is None else self.reaction.value,
            baseline_assistant_count=(None if self.baseline is None
                                      else self.baseline.assistant_count))
