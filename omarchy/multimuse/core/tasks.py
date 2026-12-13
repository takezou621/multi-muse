"""タスク派遣・回収の状態遷移（TaskTracker.swift の全件移植）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional
from uuid import UUID, uuid4

from .extract import normalize as _normalize
from ..panes import PaneID

COMPLETION_MINIMUM_IDLE_SECONDS = 4.0
FALLBACK_MINIMUM_IDLE_SECONDS = 10.0
FALLBACK_MINIMUM_SINCE_SEND_SECONDS = 15.0
FALLBACK_ECHO_RESIDUAL_MAX_LENGTH = 20
TASK_TIMEOUT_SECONDS = 600.0
MAX_TASK_RECORDS = 20


class PaneTaskStatus(str, Enum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"
    TIMEOUT = "timeout"


@dataclass
class TaskEntry:
    pane: PaneID
    status: PaneTaskStatus = PaneTaskStatus.PENDING
    answer: Optional[str] = None
    finished_at: Optional[datetime] = None
    baseline: Optional[str] = None
    via_fallback: Optional[bool] = None
    # 到達確認の結果（macOS 版の deliveryNote / lastSentAt と対応）
    delivery_note: Optional[str] = None
    # delivery が実際に送信した時刻。タスクの完了判定（polling_can_complete /
    # fallback_timing_satisfied）の「送信以降」の基準にする。送信していない
    # （delivery が待機中・進行中）は None で、そのエントリは完了判定から外す。
    last_sent_at: Optional[datetime] = None
    # delivery が最初の注入直前に数えたアシスタント発言数。前回と同じ文面の返答
    # （「OK」→「OK」）でも、発言数が増えていれば新しい回答として回収するのに使う。
    delivery_assistant_count: Optional[int] = None


@dataclass
class TaskRecord:
    id: UUID = field(default_factory=uuid4)
    text: str = ""
    sent_at: datetime = field(default_factory=datetime.now)
    timeout_seconds: float = TASK_TIMEOUT_SECONDS
    entries: list[TaskEntry] = field(default_factory=list)
    label: Optional[str] = None

    @property
    def is_complete(self) -> bool:
        return all(e.status != PaneTaskStatus.PENDING for e in self.entries)

    @property
    def status_counts(self) -> tuple[int, int, int]:
        done = failed = pending = 0
        for e in self.entries:
            if e.status == PaneTaskStatus.DONE:
                done += 1
            elif e.status in (PaneTaskStatus.FAILED, PaneTaskStatus.TIMEOUT):
                failed += 1
            else:
                pending += 1
        return done, failed, pending


def display_signature(records: list[TaskRecord]) -> tuple:
    """結果ダイアログに表示される内容の指紋。変わったときだけ描き直すのに使う。"""
    return tuple(
        (r.id, r.text, tuple((e.pane, e.status, e.answer, e.via_fallback)
                             for e in r.entries))
        for r in records)


def is_generation_transition(frm, to) -> bool:
    from .state import PaneState
    return frm == PaneState.GENERATING and to == PaneState.IDLE


def polling_can_complete(state, last_generating_at: Optional[datetime],
                         idle_since: Optional[datetime], sent_at: datetime,
                         now: datetime,
                         minimum_idle_seconds: float = COMPLETION_MINIMUM_IDLE_SECONDS) -> bool:
    """毎秒ポーリングでの完了判定。idle + baseline 差分だけでは完了にしない。
    「送信以降に generating を観測 + idle が一定秒継続」を要求する。"""
    from .state import PaneState
    if state != PaneState.IDLE:
        return False
    if last_generating_at is None or last_generating_at <= sent_at:
        return False
    if idle_since is None or now - idle_since < timedelta(seconds=minimum_idle_seconds):
        return False
    return True


def fallback_timing_satisfied(state, idle_since: Optional[datetime], sent_at: datetime,
                              now: datetime,
                              minimum_idle_seconds: float = FALLBACK_MINIMUM_IDLE_SECONDS,
                              minimum_since_send_seconds: float = FALLBACK_MINIMUM_SINCE_SEND_SECONDS) -> bool:
    """生成を観測できなかった短い生成向けのフォールバック（時間条件）。"""
    from .state import PaneState
    if state != PaneState.IDLE or idle_since is None:
        return False
    if now - sent_at < timedelta(seconds=minimum_since_send_seconds):
        return False
    effective_since = max(idle_since, sent_at)   # 送信前から続く idle は送信時刻から数える
    return now - effective_since >= timedelta(seconds=minimum_idle_seconds)


_WHITESPACE_RE = re.compile(r"\s+")


def _removing_whitespace(s: str) -> str:
    return _WHITESPACE_RE.sub("", s)


def fallback_answer_acceptable(extracted: Optional[str], baseline: Optional[str],
                               sent_text: str) -> bool:
    """フォールバック完了で採用してよい抽出結果か。
    基準応答から変化していることに加え、自分の送信文（またはそのエコー）でないことを要求する。
    比較は空白・改行をすべて除いた形で行う。"""
    if extracted is None or baseline is None:
        return False
    answer = _normalize(extracted)
    if not answer or answer == _normalize(baseline):
        return False
    compact_answer = _removing_whitespace(answer)
    compact_sent = _removing_whitespace(sent_text)
    if not compact_sent:
        return True
    if compact_answer in compact_sent:      # 送信文の一部（表示の切り詰め等）
        return False
    if compact_sent not in compact_answer:  # 送信文を含まない本物の回答
        return True
    # 送信文を含む抽出: 残り（空白除去後）がラベル程度ならエコーとみなす
    residual = compact_answer.replace(compact_sent, "")
    return len(residual) > FALLBACK_ECHO_RESIDUAL_MAX_LENGTH


def fallback_repeat_answer_acceptable(extracted: Optional[str], baseline: Optional[str],
                                      sent_text: str) -> bool:
    """baseline と同じ文面の抽出（「OK」→「OK」の同一返答）を、フォールバックで採用して
    よい形か。アシスタント発言数が増えたことの確認は呼び出し側が行う（必須）。
    送信文そのもの（エコー）は除く。"""
    if extracted is None or baseline is None:
        return False
    answer = _normalize(extracted)
    if not answer or answer != _normalize(baseline):
        return False
    return _removing_whitespace(answer) != _removing_whitespace(sent_text)


# extract.js が muse.ai ページ上で「応答がまだ無い」ことを示す理由
NO_ANSWER_REASONS = frozenset({"no-candidate", "empty-text"})


def baseline_from_extraction(ok: bool, text: Optional[str],
                             reason: Optional[str]) -> Optional[str]:
    """送信前の抽出結果から baseline を作る。
    - 抽出成功: その本文
    - 前の回答なし（新しいチャット等）: ""（以後どんな非空の回答も差分として扱える）
    - 抽出失敗（評価失敗・muse 外・JS 不整合など）: None（比較不能。ポーリング完了の対象外）"""
    if ok and text:
        return text
    if reason in NO_ANSWER_REASONS:
        return ""
    return None


def update_entry(record: TaskRecord, pane: PaneID, status: PaneTaskStatus,
                 answer: Optional[str], at: datetime,
                 via_fallback: bool = False) -> bool:
    """1 エントリを更新する（pending 以外への二重更新は無視）。適用されたかを返す。"""
    for entry in record.entries:
        if entry.pane == pane:
            if entry.status != PaneTaskStatus.PENDING:
                return False
            entry.status = status
            entry.answer = answer
            entry.finished_at = at
            entry.via_fallback = True if via_fallback else None
            return True
    return False


def apply_timeouts(record: TaskRecord, now: datetime) -> list[PaneID]:
    """タイムアウト適用。更新があった pane を返す。"""
    changed: list[PaneID] = []
    if record.is_complete:
        return changed
    deadline = record.sent_at + timedelta(seconds=record.timeout_seconds)
    if now < deadline:
        return changed
    for entry in record.entries:
        if entry.status == PaneTaskStatus.PENDING:
            entry.status = PaneTaskStatus.TIMEOUT
            entry.finished_at = now
            changed.append(entry.pane)
    return changed


def delivery_task_record_id(records: "list[TaskRecord]", pane: PaneID,
                            batch_task_record_id: Optional[UUID],
                            origin: str) -> Optional[UUID]:
    """到達確認 delivery をタスク記録に結び付ける（バッチ → タスク、なければ
    pending の最新タスク）。タスク配信（task）以外の delivery
    （broadcast・nudge・relay・manualResend）は pending タスクの検索に使わない:
    batch に紐付かない無関係な delivery の終端が pending タスクの状態を変えない
    ようにする。手動再送（manualResend）も検索対象から外す（N-2）: 未達文の再送は
    タスクに紐付かず、batchID なしで検索するとそのペインの無関係な pending タスクを
    failed にしてしまう。元のタスク配信が未達になった時点で entry は failed 記録済み
    なので、再送の成否をタスクに反映する経路は不要。"""
    if batch_task_record_id is not None:
        return batch_task_record_id
    if origin != "task":
        return None
    for record in records:
        if any(e.pane == pane and e.status == PaneTaskStatus.PENDING
               for e in record.entries):
            return record.id
    return None


def completion_sent_at(entry_last_sent_at: Optional[datetime], record_sent_at: datetime,
                       delivery_running: bool) -> Optional[datetime]:
    """タスク完了判定の「送信以降」の基準時刻。delivery が実際に送信した時刻
    （entry.last_sent_at）を優先する。None のとき、そのペインに delivery が存在
    しない（旧データ・再起動後などで送信時刻が残っていない）エントリだけ
    record.sent_at で代替する。delivery がまだ走っている（送信待ち）エントリは
    判定から外すため None を返す。"""
    if entry_last_sent_at is not None:
        return entry_last_sent_at
    if delivery_running:
        return None
    return record_sent_at


class TaskStore:
    """タスク記録の保持（最新 MAX_TASK_RECORDS 件）。上限を超えたら完了済みの古いものから
    捨てる。回答待ち（pending）の記録は押し出さない（押し出すと回答を回収できず、
    busy 判定からも外れて後続の送信と回答が混線する。pending はタイムアウトで必ず完了する）。"""

    def __init__(self) -> None:
        self.records: list[TaskRecord] = []   # 新しいものが先頭

    def begin(self, text: str, targets: list[PaneID],
              timeout_seconds: float = TASK_TIMEOUT_SECONDS,
              sent_at: Optional[datetime] = None) -> TaskRecord:
        record = TaskRecord(text=text, sent_at=sent_at or datetime.now(),
                            timeout_seconds=timeout_seconds,
                            entries=[TaskEntry(pane=p) for p in targets])
        self.records.insert(0, record)
        for i in range(len(self.records) - 1, 0, -1):
            if len(self.records) <= MAX_TASK_RECORDS:
                break
            if self.records[i].is_complete:
                del self.records[i]
        return record

    def find(self, task_id: UUID) -> Optional[TaskRecord]:
        for r in self.records:
            if r.id == task_id:
                return r
        return None

    def first_pending_for(self, pane: PaneID) -> Optional[TaskRecord]:
        for r in self.records:
            if any(e.pane == pane and e.status == PaneTaskStatus.PENDING
                   for e in r.entries):
                return r
        return None

    def apply_timeouts(self, now: datetime) -> list[tuple[UUID, list[PaneID]]]:
        changes: list[tuple[UUID, list[PaneID]]] = []
        for record in self.records:
            changed = apply_timeouts(record, now)
            if changed:
                changes.append((record.id, changed))
        return changes
