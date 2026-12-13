"""一斉送信・ナッジ・転送・タスク収集・通知の統括（CoordinationController.swift の移植）。

判断（状態・完了・見送り）は core の純粋関数が持ち、ここは「いつ呼ぶか」と副作用だけ。
UI との結合は ui_hooks（GTK を直接参照しない）で行う。
"""

from __future__ import annotations

import asyncio
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Callable, Optional
from uuid import uuid4

from .core import link_policy, tasks as core_tasks
from .core.delivery import (DeliveryIssue, DeliveryOrigin, DeliveryPhase,
                            DeliverySnapshot, wrote_or_possibly_sent)
from .core.history import HistoryRecord, PaneSendOutcome
from .core.nudge import NudgeScheduler, NudgeTickOutcome
from .core.relay import RETRIABLE_RELAY_REASONS, RelayGuard
from .core.extract import quoted_relay
from .core.send_result import SendResult
from .core.state import PaneState, map_signals
from .core.tasks import PaneTaskStatus
from .delivery_runner import DeliveryRunner
from .panes import ALL_PANES, PaneID
from .stores import AppStores

if TYPE_CHECKING:   # 実行時は gi に依存しない（制御 API のテストを gi なしで回すため）
    from .web.pane import PaneController

RELAY_BLOCK_ATTEMPTS = 4
RELAY_BLOCK_RETRY_SECONDS = 2.0
TICK_ERROR_LOG_LIMIT = 5   # 毎秒同じ例外でログが溢れないよう最初の数回だけ出す


class PanesBusy(Exception):
    """送信先ペインに到達確認中の配信または回答待ちのタスクがある（制御 API 送信の拒否）。"""

    def __init__(self, panes: list[PaneID]):
        super().__init__(", ".join(p.label for p in panes))
        self.panes = panes


@dataclass
class SendSubmission:
    """submit_send の結果。batch は配信バッチの dict（終端スナップショットが
    finish_snapshots に溜まる）、record はタスク記録（返信・タイムアウト）。"""

    batch_id: str
    batch: dict
    record: Optional[core_tasks.TaskRecord]


class UiHooks:
    """UI への副作用のみ。window.py が実装を代入する。"""

    def __init__(self) -> None:
        self.set_pane_status: Callable[[PaneID, str], None] = lambda p, m: None
        self.send_summary: Callable[[str], None] = lambda s: None
        self.set_delivery: Callable[[PaneID, Optional[DeliverySnapshot]], None] = \
            lambda p, s: None
        # バッチ内の全ペインで最初の注入が終わったとき、送信したテキストと一致する
        # 一斉送信欄の本文だけを消す（window 側で本文を比較してから消す）
        self.clear_broadcast_text: Callable[[str], None] = lambda text: None
        self.set_clipboard_fallback: Callable[[Optional[str]], None] = lambda t: None
        self.attention_changed: Callable[[], None] = lambda: None
        self.focus_pane: Callable[[PaneID], None] = lambda p: None
        self.set_clipboard: Callable[[str], None] = lambda t: None
        self.nudge_state_changed: Callable[[PaneID], None] = lambda p: None


class Coordinator:
    def __init__(self, panes: list[PaneController], stores: AppStores,
                 notifier, loop: asyncio.AbstractEventLoop,
                 ui: Optional[UiHooks] = None):
        self.panes = panes
        self.stores = stores
        self.notifier = notifier
        self.loop = loop
        self.ui = ui or UiHooks()
        self.tasks = core_tasks.TaskStore()
        self.relay_guard = RelayGuard()
        # ペインごとの到達確認ループ（DeliveryCoordinator.swift の移植）
        self.deliveries = DeliveryRunner(panes, loop, probe=self._probe)
        self.deliveries.on_first_injection = self._on_delivery_first_injection
        self.deliveries.on_finish = self._on_delivery_finished
        self.deliveries.on_publish = \
            lambda pid, snap: self.ui.set_delivery(pid, snap)

        # ブロードキャストバーの状態
        self.is_sending = False
        self._clipboard_fallback_text: Optional[str] = None
        self.last_relay = {}
        self._tick_counter = 0
        self._tick_errors = 0
        self._background: set[asyncio.Task] = set()
        self._is_processing_tasks = False
        # 送信の準備（baseline 抽出 → tasks.begin → deliveries.start）を直列化する。
        # Python 3.9 では Lock がループに束縛されるので最初の送信時に作る。
        self._send_setup_lock: Optional[asyncio.Lock] = None
        # 回答待ちペインの毎秒プローブが評価待ちで積み重ならないよう、実行中を覚える
        self._fast_probes: set[PaneID] = set()

        # 一斉送信バッチ（全ペインの delivery が終端した時点でサマリ・履歴・退避を更新する）
        self._delivery_batches: dict[str, dict] = {}
        # relay の delivery が未達になったとき履歴に note を残すための文脈
        self._relay_delivery_context: dict[str, tuple[PaneID, PaneID, bool]] = {}

    def _pane_by_id(self, pid: PaneID) -> PaneController:
        """PaneID でペインを引く（リストの並び・件数に依存しない）。"""
        for pane in self.panes:
            if pane.config.id == pid:
                return pane
        raise KeyError(f"ペインが見つかりません: {pid}")

    # ---- 起動 ----

    def start(self) -> None:
        import gi
        gi.require_version("GLib", "2.0")
        from gi.repository import GLib
        self._tick_source = GLib.timeout_add_seconds(1, self._on_tick)
        # 履歴の追記を UI に通知する
        self.stores.history.on_append = lambda record: self._notify_history(record)

    def _notify_history(self, record: HistoryRecord) -> None:
        # 履歴パネルの「件数」表示更新などに使う（UI 側でフックを足す）
        pass

    # ---- Tick ----

    def _on_tick(self) -> bool:
        """GLib タイマー。例外で False 相当になりタイマーが止まらないよう常に True を返す。"""
        try:
            self._tick()
        except Exception:
            self._tick_errors += 1
            if self._tick_errors <= TICK_ERROR_LOG_LIMIT:
                print("coordinator: tick で例外（タイマーは継続）:\n"
                      + traceback.format_exc(), file=sys.stderr)
        return True

    def _spawn(self, coro) -> asyncio.Task:
        """create_task の結果を保持し、例外を握りつぶさずログに出す。"""
        task = self.loop.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._on_background_done)
        return task

    def _on_background_done(self, task: asyncio.Task) -> None:
        self._background.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            print("coordinator: バックグラウンド処理で例外: "
                  + "".join(traceback.format_exception(type(error), error,
                                                       error.__traceback__)),
                  file=sys.stderr)

    def _tick(self) -> None:
        self._tick_counter += 1
        now = datetime.now()

        # 到達確認の deadline 強制（評価が戻らなくても未達通知を出せるようにする）
        self.deliveries.watchdog(time.monotonic())

        # 状態プローブ: 各ペインを 3 秒ごと（位相をずらして）。送信済みで回答待ちの
        # ペイン（delivery は終端済み）は毎秒プローブし、生成完了の検知を早める。
        awaiting = self._panes_awaiting_answer()
        for pane in self.panes:
            pid = pane.config.id
            if (self._tick_counter + pid.value) % 3 == 0:
                self._spawn(self._probe(pane))
            elif pid in awaiting and pid not in self._fast_probes:
                self._spawn(self._fast_probe(pane))

        # ナッジスケジューラ
        for pane in self.panes:
            if not pane.nudge_active:
                continue
            outcome = pane.nudge.tick(now, pane.state)
            if outcome == NudgeTickOutcome.SENT:
                text = self.stores.presets.text_for_index(pane.nudge.config.preset_index)
                if text is not None:
                    # 下書き保護（require_empty_input）で delivery に乗せる。
                    # 送信の成否と到達は delivery が確認し、終端時に履歴へ記録する。
                    self.deliveries.start(pane, text, DeliveryOrigin.NUDGE,
                                          require_empty_input=True)
                    self.stores.history_append(HistoryRecord.make_nudge(
                        pane.config.id,
                        f"送信 {pane.nudge.sent_count}/{pane.nudge.config.effective_max_count}"))
                else:
                    self.stores.history_append(HistoryRecord.make_nudge(
                        pane.config.id, "見送り: 定型文がありません"))
                self.ui.nudge_state_changed(pane.config.id)
            elif outcome == NudgeTickOutcome.STOPPED:
                pane.nudge_active = False
                pane.status_message = pane.nudge.stop_reason
                self.ui.set_pane_status(pane.config.id, pane.nudge.stop_reason or "")
                self.stores.history_append(HistoryRecord.make_nudge(
                    pane.config.id, pane.nudge.stop_reason or ""))
                self.ui.nudge_state_changed(pane.config.id)
            if pane.nudge.finished and pane.nudge_active:
                pane.nudge_active = False
                self.ui.nudge_state_changed(pane.config.id)

        # 生成完了の確定（idle が 4 秒続いたら自動転送とタスク回答の抽出）
        for pane in self.panes:
            if not pane.pending_generation_complete:
                continue
            if pane.state != PaneState.IDLE or pane.idle_since is None:
                continue
            if (now - pane.idle_since).total_seconds() < core_tasks.COMPLETION_MINIMUM_IDLE_SECONDS:
                continue
            pane.pending_generation_complete = False
            pid = pane.config.id
            if (pane.auto_relay_enabled and pid != PaneID(1)
                    and not self.relay_guard.cooldown_active(PaneID(1), now)
                    and pane.last_generating_at is not None):
                self._spawn_auto_relay(pid, pane.last_generating_at, now)
            self._spawn(self._complete_task_entry(pane))

        # 自動転送の取りこぼし補完（直近 60 秒内の生成で未転送なら spawn）
        for pane in self.panes:
            if not pane.auto_relay_enabled or pane.config.id == PaneID(1):
                continue
            if pane.state != PaneState.IDLE or pane.last_generating_at is None:
                continue
            generating = pane.last_generating_at
            if pane.idle_since is None or \
                    (now - pane.idle_since).total_seconds() < core_tasks.COMPLETION_MINIMUM_IDLE_SECONDS:
                continue
            if not self.relay_guard.backstop_due(pane.config.id, generating, now):
                continue
            if self.relay_guard.cooldown_active(PaneID(1), now):
                continue
            self._spawn_auto_relay(pane.config.id, generating, now)

        # タスク収集（再入防止）
        if (not self._is_processing_tasks
                and any(not r.is_complete for r in self.tasks.records)):
            self._is_processing_tasks = True

            async def run() -> None:
                try:
                    await self._process_pending_tasks()
                finally:
                    self._is_processing_tasks = False

            self._spawn(run())

        # タイムアウト
        for task_id, panes in self.tasks.apply_timeouts(now):
            for pid in panes:
                self.stores.history_append(HistoryRecord.make_task_update(
                    task_id, pid, PaneTaskStatus.TIMEOUT))

    async def _fast_probe(self, pane: PaneController) -> None:
        self._fast_probes.add(pane.config.id)
        try:
            await self._probe(pane)
        finally:
            self._fast_probes.discard(pane.config.id)

    async def _probe(self, pane: PaneController) -> None:
        """状態プローブ（delivery ループからも呼ぶ）。1 秒 tick と高速ポーリングが
        同じペインで並行しうるので、old の読み取りと state の更新は await の後に
        同期的に（割り込みなしで）行う。また後から始まったプローブの結果を
        古い結果で上書きしない。"""
        seq = pane.next_probe_seq()
        signals = await pane.probe_signals()
        if signals is None:
            return
        if seq < pane.applied_probe_seq:
            return   # より新しいプローブの結果が既に反映済み
        pane.applied_probe_seq = seq
        pane.last_signals = signals
        old = pane.state
        new = map_signals(signals)
        pane.state = new
        now = datetime.now()
        if new == PaneState.GENERATING:
            pane.last_generating_at = now
        if new == PaneState.IDLE:
            if old != PaneState.IDLE:
                pane.idle_since = now
        else:
            pane.idle_since = None
        if new == old:
            return
        pane.last_activity_at = now
        self.stores.history_append(HistoryRecord.make_state_change(
            pane.config.id, old, new))

        if core_tasks.is_generation_transition(old, new):
            pane.pending_generation_complete = True
            pane.pending_attention = True
            label = pane.config.label
            self.notifier.send(f"{label} 生成完了", f"{label} の応答が完了しました")
            self.ui.attention_changed()
        elif new == PaneState.APPROVAL_WAITING:
            pane.pending_attention = True
            label = pane.config.label
            self.notifier.send(f"{label} 承認待ち",
                               f"{label} で承認が必要な操作が検出された可能性があります")
            self.ui.attention_changed()

    # ---- ブロードキャスト ----

    async def send_broadcast(self, text: str, targets: list[PaneID],
                             track_as_task: bool) -> None:
        if not text or not targets or self.is_sending:
            return
        # 同じテキストのバッチが進行中（全ペインの終端まで残る）なら、
        # 同じ文の二重送信になるので弾く。別テキストの送信は FIFO で直列化される。
        if any(b["text"] == text for b in self._delivery_batches.values()):
            self.ui.send_summary("同じテキストの送信が到達確認中です")
            return
        self.is_sending = True
        try:
            await self.submit_send(text, targets, track_as_task=track_as_task,
                                   require_empty_input=False, from_ui=True)
        finally:
            self.is_sending = False

    def busy_panes(self, targets: list[PaneID]) -> list[PaneID]:
        """到達確認中（実行中・キュー待ち）の配信か、回答待ちのタスクがあるペイン。
        そこへ新しい送信の baseline を採ると前の回答が誤って帰属しうる。"""
        return [pid for pid in targets
                if self.deliveries.has_delivery(pid)
                or self.tasks.first_pending_for(pid) is not None]

    async def submit_send(self, text: str, targets: list[PaneID], *,
                          track_as_task: bool, require_empty_input: bool,
                          from_ui: bool, reject_busy: bool = False) -> SendSubmission:
        """送信の共通入口（UI の一斉送信と制御 API）。

        from_ui=False（制御 API）は一斉送信欄の本文・クリップボード退避・フォーカスに
        触らない。reject_busy=True は busy_panes の判定と送信準備を同じ直列化区間で
        行い、該当があれば PanesBusy を送出する（何も送らない）。"""
        if self._send_setup_lock is None:
            self._send_setup_lock = asyncio.Lock()
        async with self._send_setup_lock:
            if reject_busy:
                busy = self.busy_panes(targets)
                if busy:
                    raise PanesBusy(busy)
            return await self._run_broadcast(text, targets, track_as_task,
                                             require_empty_input, from_ui)

    async def clear_draft(self, targets: list[PaneID], text: str):
        """完全一致ドラフトの消去。submit_send の setup 区間と相互排他にし、
        busy 判定から実行完了まで直列化する（配信競合 TOCTOU 防止）。
        busy なら PanesBusy。"""
        if self._send_setup_lock is None:
            self._send_setup_lock = asyncio.Lock()
        async with self._send_setup_lock:
            busy = self.busy_panes(targets)
            if busy:
                raise PanesBusy(busy)
            panes = [self._pane_by_id(pid) for pid in targets]
            outcomes = await asyncio.gather(*(p.clear_draft(text) for p in panes))
            return panes, outcomes

    async def _run_broadcast(self, text: str, targets: list[PaneID],
                             track_as_task: bool, require_empty_input: bool,
                             from_ui: bool) -> SendSubmission:
        record = None
        if track_as_task:
            # 送信前の直近応答を基準（baseline）として全ペイン分取り終えてから begin() する。
            # 先に begin() すると、取得途中の tick が baseline 未設定のエントリを
            # 前回の回答で完了させてしまう。抽出はペイン間で並行してよい。
            extractions = await asyncio.gather(
                *(self._pane_by_id(pid).extract_latest_response() for pid in targets))
            baselines: dict[PaneID, Optional[str]] = {
                pid: core_tasks.baseline_from_extraction(e.ok, e.text, e.reason)
                for pid, e in zip(targets, extractions)}
            record = self.tasks.begin(text, targets)
            for entry in record.entries:
                entry.baseline = baselines.get(entry.pane)

        outcomes: list[PaneSendOutcome] = []
        failures: list[PaneID] = []
        results: dict[PaneID, SendResult] = {}
        # 送信の成否と到達はペインごとの delivery が確認する。生成中のペインへは
        # 即時に注入せず、入力待ちになるまで待つ。短い生成の観測は delivery の
        # 0.5 秒ポーリングが担う（旧 _probe_rapidly の代替）。
        batch_id = str(uuid4())
        self._delivery_batches[batch_id] = {
            "text": text,
            "targets": list(targets),
            "task_record_id": record.id if record is not None else None,
            "pending_first_injection": set(targets),
            "pre_injection_failure": False,
            "from_ui": from_ui,
            "pending_finish": set(targets),
            # 各ペインの終端スナップショット。後から start された delivery で
            # deliveries[pane] が上書きされても集計に影響しないように保存する。
            "finish_snapshots": {},
        }
        for pid in targets:
            pane = self._pane_by_id(pid)
            self.deliveries.start(pane, text,
                                  DeliveryOrigin.TASK if record is not None else DeliveryOrigin.BROADCAST,
                                  require_empty_input=require_empty_input, batch_id=batch_id,
                                  adopt_stale_input=from_ui)
        return SendSubmission(batch_id, self._delivery_batches[batch_id], record)

    # ---- delivery の結果反映 ----

    def _on_delivery_first_injection(self, pid: PaneID, result: SendResult) -> None:
        """delivery の最初の注入結果の反映（送信結果とバッチの下書きクリア判定）。"""
        pane = self._pane_by_id(pid)
        if result.ok:
            pane.status_message = f"送信しました（{result.method_label}）・到達確認中"
        else:
            pane.status_message = result.failure_reason_jp or "送信に失敗しました"
        self.ui.set_pane_status(pid, pane.status_message)
        snapshot = self.deliveries.deliveries.get(pid)
        batch = self._delivery_batches.get(snapshot.batch_id) if snapshot else None
        if batch is not None:
            batch["pending_first_injection"].discard(pid)
            # 入力欄への書き込みまで至ったか。ここは wrote_or_possibly_sent
            # （evaluate-failed も含む）と意図的に異なる: evaluate-failed は書き込みの
            # 成否が不明なので「書き込み確定」とは数えず、pre_injection_failure を立てて
            # バッチの本文クリアを見送る。書き込まれていなかった場合に、ユーザーが
            # 入力欄に残した本文（送信文のコピー）を誤って消さないための保守的な判定。
            wrote = result.ok or result.reason in ("send-not-executed", "send-not-confirmed")
            if not wrote:
                batch["pre_injection_failure"] = True
            if (not batch["pending_first_injection"] and not batch["pre_injection_failure"]
                    and batch.get("from_ui", True)):
                # 送信したテキストと一致する本文だけを消す（M4、macOS 版と同じタイミング）
                self.ui.clear_broadcast_text(batch["text"])

    def _on_delivery_finished(self, pid: PaneID, snapshot: DeliverySnapshot) -> None:
        """delivery の終端（終端 1 件につき 1 回）。履歴・通知・タスク連携・バッチ集計。"""
        issue = snapshot.issue
        pane = self._pane_by_id(pid)
        if snapshot.phase == DeliveryPhase.DELIVERED:
            outcome = "delivered"
            note = "表示・反応あり" if snapshot.appearance_verified else "反応のみ（表示未確認）"
            if snapshot.duplicate_suspected:
                note += "・二重送信の疑い"
        else:
            outcome = "undelivered"
            note = issue.short_jp if issue is not None else None
        self.stores.history_append(HistoryRecord.make_delivery(
            pid, snapshot.origin, outcome, snapshot.attempts, snapshot.resubmits,
            snapshot.elapsed, note))
        print(f"delivery {pid}: {outcome} attempts={snapshot.attempts} "
              f"resubmits={snapshot.resubmits} elapsed={snapshot.elapsed:.1f} "
              f"issue={issue.value if issue else '-'}", file=sys.stderr)

        if snapshot.phase == DeliveryPhase.DELIVERED:
            pane.status_message = ("届いた・反応あり" if snapshot.appearance_verified
                                   else "反応あり（表示未確認）")
            self.ui.set_pane_status(pid, pane.status_message)
            if snapshot.duplicate_suspected:
                self.notifier.send(f"{pid.label} 二重送信の疑い",
                                   "同じメッセージが複数回表示された可能性があります")
            self._mark_task_delivered(pid, snapshot)
        elif snapshot.phase == DeliveryPhase.UNDELIVERED:
            pane.status_message = f"未達: {issue.japanese if issue else '理由不明'}"
            self.ui.set_pane_status(pid, pane.status_message)
            pane.pending_attention = True
            self.ui.attention_changed()
            self.notifier.send(f"{pid.label} 未達",
                               f"{issue.japanese if issue else '理由不明'}"
                               f"（{int(snapshot.elapsed)}秒、注入{snapshot.attempts}回）",
                               urgency="critical")
            self._mark_task_undelivered(pid, issue, snapshot.batch_id, snapshot.origin)

        # relay の未達は relay の履歴にも残す（再転送が連鎖しないよう戻しはしない）
        if snapshot.phase == DeliveryPhase.UNDELIVERED:
            ctx = self._relay_delivery_context.pop(snapshot.id, None)
            if ctx is not None:
                frm, to, auto = ctx
                self.stores.history_append(HistoryRecord.make_relay(
                    frm, to, 0, auto, note=f"未達: {issue.japanese if issue else '理由不明'}"))

        # relay の delivery が届いたときの文脈はもう不要（終端 1 件につき 1 回の解放）
        elif snapshot.phase == DeliveryPhase.DELIVERED:
            self._relay_delivery_context.pop(snapshot.id, None)

        # バッチ内の全ペインが終端したらサマリ・送信履歴・退避を更新する
        batch = self._delivery_batches.get(snapshot.batch_id) if snapshot.batch_id else None
        if batch is not None:
            batch["pending_finish"].discard(pid)
            batch["finish_snapshots"][pid] = snapshot
            if not batch["pending_finish"]:
                self._delivery_batches.pop(snapshot.batch_id, None)
                self._finish_delivery_batch(batch)

    def _delivery_task_record_id(self, pid: PaneID, batch_id: Optional[str],
                                 origin: str):
        batch_task_record_id = None
        if batch_id is not None:
            batch = self._delivery_batches.get(batch_id)
            if batch is not None:
                batch_task_record_id = batch.get("task_record_id")
        # pending タスクの検索はタスク配信（task / manualResend）の delivery に限る
        return core_tasks.delivery_task_record_id(self.tasks.records, pid,
                                                  batch_task_record_id, origin)

    def _mark_task_undelivered(self, pid: PaneID, issue: Optional[DeliveryIssue],
                               batch_id: Optional[str], origin: str) -> None:
        record_id = self._delivery_task_record_id(pid, batch_id, origin)
        if record_id is None:
            return
        record = next((r for r in self.tasks.records if r.id == record_id), None)
        if record is None:
            return
        applied = core_tasks.update_entry(record, pid, PaneTaskStatus.FAILED, None,
                                          datetime.now())
        if applied:
            entry = next((e for e in record.entries if e.pane == pid), None)
            if entry is not None:
                entry.delivery_note = issue.japanese if issue else None
            self.stores.history_append(HistoryRecord.make_task_update(
                record_id, pid, PaneTaskStatus.FAILED))

    def _mark_task_delivered(self, pid: PaneID, snapshot: DeliverySnapshot) -> None:
        record_id = self._delivery_task_record_id(pid, snapshot.batch_id, snapshot.origin)
        if record_id is None:
            return
        record = next((r for r in self.tasks.records if r.id == record_id), None)
        if record is None:
            return
        entry = next((e for e in record.entries if e.pane == pid), None)
        if entry is not None and entry.status == PaneTaskStatus.PENDING:
            entry.delivery_assistant_count = snapshot.baseline_assistant_count
            if snapshot.last_sent_at is not None:
                # 完了判定の基準は「実際に送信した時刻」（delivery の last_sent_at）。
                # 終端判定時刻を入れると短い生成では生成観測がそれより前になり、
                # polling_can_complete がいつまでも真にならない。monotonic 差を実
                # 時間差に写像して datetime にする。
                sent_before = time.monotonic() - snapshot.last_sent_at
                entry.last_sent_at = datetime.now() - timedelta(seconds=max(sent_before, 0.0))

    def _finish_delivery_batch(self, batch: dict) -> None:
        outcomes: list[PaneSendOutcome] = []
        failures: list[PaneID] = []
        for pid in batch["targets"]:
            # 終端時に保存したスナップショットを使う（同ペインの後続 delivery が
            # deliveries[pid] を上書きしていても集計が狂わない）
            snapshot = batch["finish_snapshots"].get(pid)
            if snapshot is None:
                snapshot = self.deliveries.deliveries.get(pid)
            ok = snapshot is not None and snapshot.phase == DeliveryPhase.DELIVERED
            outcomes.append(PaneSendOutcome(
                pid, ok,
                snapshot.issue.japanese if (snapshot and snapshot.issue) else
                ("届いた" if ok else "確認中")))
            if not ok:
                failures.append(pid)
        self.stores.history_append(HistoryRecord.make_send(
            batch["targets"], batch["text"], outcomes))
        ok_count = sum(1 for o in outcomes if o.ok)
        from_ui = batch.get("from_ui", True)
        # 制御 API の送信はサマリだけ出し、ユーザーのクリップボード退避とフォーカスに触らない
        prefix = "" if from_ui else "制御API: "
        if not failures:
            self.ui.send_summary(f"{prefix}到達 {ok_count}/{len(outcomes)}（全ペインに届きました）")
            if not from_ui:
                return
            self._clipboard_fallback_text = None
            self.ui.set_clipboard_fallback(None)
        else:
            details = "・".join(
                f"{pid.value}号: {batch['finish_snapshots'][pid].issue.short_jp}"
                for pid in failures
                if pid in batch["finish_snapshots"]
                and batch["finish_snapshots"][pid].phase == DeliveryPhase.UNDELIVERED)
            self.ui.send_summary(
                f"{prefix}到達 {ok_count}/{len(outcomes)}・未達 {len(failures)}"
                + (f"（{details}）" if details else ""))
            if not from_ui:
                return
            self._clipboard_fallback_text = batch["text"]
            self.ui.set_clipboard_fallback(batch["text"])
            self.ui.focus_pane(failures[0])

    def copy_fallback_to_clipboard(self) -> None:
        text = getattr(self, "_clipboard_fallback_text", None)
        if not text:
            return
        self.ui.set_clipboard(text)
        self.ui.send_summary(
            "テキストをクリップボードにコピーしました。"
            "失敗したペインに手動で貼り付けてください。")

    # ---- プリセット ----

    async def send_preset(self, text: str, targets: list[PaneID]) -> None:
        await self.send_broadcast(text, targets, track_as_task=False)

    # ---- リレー ----

    def _spawn_auto_relay(self, source: PaneID, generating: datetime,
                          now: datetime) -> None:
        if not self.relay_guard.spawn_allowed(source, generating, now):
            return
        self._spawn(self.relay(source, PaneID(1), auto=True,
                               generating=generating))

    async def relay(self, frm: PaneID, to: PaneID, auto: bool = False,
                    generating: Optional[datetime] = None) -> None:
        if frm == to:
            return
        source = self._pane_by_id(frm)
        destination = self._pane_by_id(to)
        now = datetime.now()

        extraction = await source.extract_latest_response()
        if not extraction.ok or not extraction.text:
            source.status_message = "転送失敗: 直近の応答を取得できませんでした"
            self.ui.set_pane_status(frm, source.status_message)
            self.stores.history_append(HistoryRecord.make_relay(
                frm, to, 0, auto, note="直近の応答を取得できませんでした"))
            return

        # 下書き保護（事前確認）
        blocked = await self._relay_block_reason(destination)
        if blocked is not None:
            self._defer_relay(frm, to, source, destination,
                              blocked[0], blocked[1], auto, generating)
            return

        quoted = quoted_relay(extraction.text, source.config.label, now)
        # 最初の注入結果だけを待ち、その後の到達確認は delivery がバックグラウンドで続ける。
        # 未達になったら履歴に「未達: …」を残す（record は戻さない＝再転送が連鎖しない）。
        delivery_id, result = await self.deliveries.start_awaiting_first_injection(
            destination, quoted, DeliveryOrigin.RELAY)
        self._relay_delivery_context[delivery_id] = (frm, to, auto)
        # 入力欄への書き込みまで至った（evaluate-failed は至ったか不明だが
        # 送信済みの可能性がある）。書き込み済みの可能性がある結果は relay を
        # 再試行せず delivery に送信・出現確認を任せる（wrote_or_possibly_sent 参照）。
        wrote = wrote_or_possibly_sent(result)
        if wrote:
            # 書き込み済み: 送信操作と出現確認は delivery に任せて続ける
            # （resubmit での救済と、未達になったときの履歴への「未達: …」）。
            self.relay_guard.record_attempt(frm, datetime.now())
            destination.status_message = (
                f"{source.config.label} から転送しました（到達確認中）" if result.ok
                else f"{source.config.label} から転送を試みました（送信を確認中）")
            source.status_message = f"{destination.config.label} へ転送しました"
            self.ui.set_pane_status(to, destination.status_message)
            self.ui.set_pane_status(frm, source.status_message)
        else:
            # 注入のなかった delivery は静かに止める（見送り・確定失敗の判定は relay 側）
            self.deliveries.cancel(delivery_id)
            self._relay_delivery_context.pop(delivery_id, None)
            if (result.reason or "") in RETRIABLE_RELAY_REASONS:
                # 見送り: 判定には reason コードを渡し、表示には日本語文言を渡す
                # （N-1: コードで渡さないと上限カウントの除外判定が一致しない）。
                reason_code = result.reason or "unknown"
                self._defer_relay(frm, to, source, destination, reason_code,
                                  result.failure_reason_jp or reason_code,
                                  auto, generating)
                return
            self.relay_guard.record_attempt(frm, datetime.now())
            destination.status_message = (
                f"転送の送信に失敗しました: {result.failure_reason_jp or ''}")
            source.status_message = (
                f"転送失敗: {destination.config.label} へ送信できませんでした")
            self.ui.set_pane_status(to, destination.status_message)
            self.ui.set_pane_status(frm, source.status_message)

        self.stores.history_append(HistoryRecord.make_relay(
            frm, to, len(extraction.text) if result.ok else 0, auto,
            note=None if result.ok else
            f"送信失敗: {result.failure_reason_jp or result.reason or 'unknown'}"))

    def _defer_relay(self, frm: PaneID, to: PaneID, source: PaneController,
                     destination: PaneController, reason: str, reason_jp: str,
                     auto: bool, generating: Optional[datetime]) -> None:
        """転送の見送りを記録する。reason は core.relay の判定用コード、reason_jp は
        UI・履歴の表示文言。上限カウントの対象外は delivery の実行待ち（pane-queued）
        だけ（DEFERRAL_LIMIT_EXEMPT_REASONS 参照）。"""
        gave_up = self.relay_guard.defer(frm, to, reason, auto, generating,
                                         datetime.now())
        if gave_up:
            destination.status_message = f"転送を断念: {reason_jp}"
            source.status_message = f"{destination.config.label} への転送を断念（{reason_jp}）"
            self.stores.history_append(HistoryRecord.make_relay(
                frm, to, 0, auto, note=f"断念: {reason_jp}"))
        else:
            destination.status_message = f"転送を見送り: {reason_jp}"
            source.status_message = f"{destination.config.label} への転送を見送り（{reason_jp}）"
            self.stores.history_append(HistoryRecord.make_relay(
                frm, to, 0, auto, note=f"見送り: {reason_jp}"))
        self.ui.set_pane_status(to, destination.status_message)
        self.ui.set_pane_status(frm, source.status_message)

    async def _relay_block_reason(self, destination: PaneController) -> Optional[tuple[str, str]]:
        """転送先がすぐ受け取れる状態か。None なら転送可（最大 4 回 × 2 秒）。
        戻り値は (判定用コード, 表示文言) のペア。"""
        last_block = ("destination-busy", "転送先の入力欄が使用中")
        for attempt in range(RELAY_BLOCK_ATTEMPTS):
            if attempt > 0:
                await asyncio.sleep(RELAY_BLOCK_RETRY_SECONDS)
            signals = await destination.probe_signals()
            if signals is None:
                return ("destination-probe-failed", "転送先の状態を確認できません")
            if map_signals(signals) == PaneState.GENERATING:
                last_block = ("destination-generating", "転送先が生成中")
                continue
            if signals.chat_input_present and not signals.chat_input_empty:
                last_block = ("destination-draft", "転送先の入力欄に下書きがあります")
                continue
            return None
        return last_block

    # ---- タスク回収 ----

    def _sent_pending_entry(self, pid: PaneID):
        """そのペインの pending エントリのうち、送信済み（完了判定の対象）の最新のもの。
        まだ送信していない後続タスクに前のタスクの回答を帰属させないため、
        _process_pending_tasks と同じ completion_sent_at の条件で絞る。"""
        delivery_running = self.deliveries.has_delivery(pid)
        for record in self.tasks.records:
            for entry in record.entries:
                if (entry.pane == pid and entry.status == PaneTaskStatus.PENDING
                        and core_tasks.completion_sent_at(
                            entry.last_sent_at, record.sent_at, delivery_running) is not None):
                    return record, entry
        return None

    def _panes_awaiting_answer(self) -> set[PaneID]:
        """送信済み（delivery 終端済み）で回答待ちのエントリがあるペイン。"""
        return {entry.pane for record in self.tasks.records for entry in record.entries
                if entry.status == PaneTaskStatus.PENDING and entry.last_sent_at is not None
                and not self.deliveries.has_delivery(entry.pane)}

    async def _answer_is_new(self, pane: PaneController, entry, text: str,
                             sent_text: str) -> bool:
        """抽出した回答が送信前の baseline と異なるか。同じ文面でも、delivery が注入
        直前に数えたアシスタント発言数から増えていれば新しい回答とみなす
        （「OK」→「OK」のような同一の短い返答で回収が止まらないように）。"""
        if text != entry.baseline:
            return True
        return await self._assistant_count_increased(pane, entry, sent_text)

    async def _assistant_count_increased(self, pane: PaneController, entry,
                                         sent_text: str) -> bool:
        if entry.delivery_assistant_count is None:
            return False
        probe = await pane.probe_delivery(sent_text)
        return (probe is not None and probe.ok
                and probe.assistant_count > entry.delivery_assistant_count)

    async def _complete_task_entry(self, pane: PaneController) -> None:
        found = self._sent_pending_entry(pane.config.id)
        if found is None:
            return
        record, entry = found
        extraction = await pane.extract_latest_response()
        # 抽出の一時的失敗は failed に確定しない（pending のままポーリングに委ねる）
        if not extraction.ok or not extraction.text:
            return
        if not await self._answer_is_new(pane, entry, extraction.text, record.text):
            return
        self._mark_task_answer(record, pane, extraction.text)

    async def _process_pending_tasks(self) -> None:
        now = datetime.now()
        for record in self.tasks.records:
            if record.is_complete:
                continue
            if (now - record.sent_at).total_seconds() < 3:
                continue
            for entry in list(record.entries):
                # baseline None = 送信前の抽出に失敗して比較できない（"" は「前の回答なし」）
                if entry.status != PaneTaskStatus.PENDING or entry.baseline is None:
                    continue
                pane = self._pane_by_id(entry.pane)
                # 完了判定の「送信以降」は delivery が実際に送信した時刻
                # （entry.last_sent_at）を基準にする。delivery が待機で遅れている間に
                # 前の回答を生んだ生成を record.sent_at 基準で数えると前の回答で誤完了
                # する。last_sent_at がなくても delivery がもう走っていなければ
                # record.sent_at で代替する（core_tasks.completion_sent_at 参照）。
                sent_at = core_tasks.completion_sent_at(
                    entry.last_sent_at, record.sent_at,
                    self.deliveries.has_delivery(entry.pane))
                if sent_at is None:
                    continue
                if core_tasks.polling_can_complete(
                        pane.state, pane.last_generating_at, pane.idle_since,
                        sent_at, now):
                    extraction = await pane.extract_latest_response()
                    if (extraction.ok and extraction.text
                            and await self._answer_is_new(pane, entry, extraction.text,
                                                          record.text)):
                        self._mark_task_answer(record, pane, extraction.text)
                elif core_tasks.fallback_timing_satisfied(
                        pane.state, pane.idle_since, sent_at, now):
                    extraction = await pane.extract_latest_response()
                    # 生成を観測できない短い返答が前回と同じ文面（「OK」→「OK」）でも、
                    # アシスタント発言数が増えていれば回収する（エコーは除く）
                    if (extraction.ok and extraction.text
                            and (core_tasks.fallback_answer_acceptable(
                                     extraction.text, entry.baseline, record.text)
                                 or (core_tasks.fallback_repeat_answer_acceptable(
                                         extraction.text, entry.baseline, record.text)
                                     and await self._assistant_count_increased(
                                         pane, entry, record.text)))):
                        self._mark_task_answer(record, pane, extraction.text,
                                                via_fallback=True)

    def _mark_task_answer(self, record: core_tasks.TaskRecord, pane: PaneController,
                          text: str, via_fallback: bool = False) -> None:
        applied = core_tasks.update_entry(record, pane.config.id, PaneTaskStatus.DONE,
                                          text, datetime.now(),
                                          via_fallback=via_fallback)
        if not applied:
            return
        pid = pane.config.id
        self.stores.history_append(HistoryRecord.make_task_update(
            record.id, pid, PaneTaskStatus.DONE))
        self.stores.history_append(HistoryRecord.make_answer(
            pid, len(text), text[:200]))

    # ---- フォーカス連動 ----

    def pane_focused(self, pane: PaneController) -> None:
        if pane.pending_attention:
            pane.pending_attention = False
            self.ui.attention_changed()
