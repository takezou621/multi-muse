"""一斉送信・ナッジ・転送・タスク収集・通知の統括（CoordinationController.swift の移植）。

判断（状態・完了・見送り）は core の純粋関数が持ち、ここは「いつ呼ぶか」と副作用だけ。
UI との結合は ui_hooks（GTK を直接参照しない）で行う。
"""

from __future__ import annotations

import asyncio
import sys
import traceback
from datetime import datetime
from typing import Callable, Optional

from .core import link_policy, tasks as core_tasks
from .core.history import HistoryRecord, PaneSendOutcome
from .core.nudge import NudgeScheduler, NudgeTickOutcome
from .core.relay import RETRIABLE_RELAY_REASONS, RelayGuard
from .core.extract import quoted_relay
from .core.send_result import SendResult
from .core.state import PaneState, map_signals
from .core.tasks import PaneTaskStatus
from .panes import ALL_PANES, PaneID
from .stores import AppStores
from .web.pane import PaneController

RELAY_BLOCK_ATTEMPTS = 4
RELAY_BLOCK_RETRY_SECONDS = 2.0
RAPID_PROBE_ATTEMPTS = 12
RAPID_PROBE_INTERVAL = 0.5
TICK_ERROR_LOG_LIMIT = 5   # 毎秒同じ例外でログが溢れないよう最初の数回だけ出す


class UiHooks:
    """UI への副作用のみ。window.py が実装を代入する。"""

    def __init__(self) -> None:
        self.set_pane_status: Callable[[PaneID, str], None] = lambda p, m: None
        self.send_summary: Callable[[str], None] = lambda s: None
        self.set_send_results: Callable[[dict[PaneID, SendResult]], None] = lambda d: None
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

        # ブロードキャストバーの状態
        self.is_sending = False
        self._clipboard_fallback_text: Optional[str] = None
        self.last_relay = {}
        self._tick_counter = 0
        self._tick_errors = 0
        self._background: set[asyncio.Task] = set()
        self._is_processing_tasks = False
        self._rapid_probes: dict[PaneID, asyncio.Task] = {}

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

        # 状態プローブ: 各ペインを 3 秒ごと（位相をずらして）
        for pane in self.panes:
            if (self._tick_counter + pane.config.id.value) % 3 == 0:
                self._spawn(self._probe(pane))

        # ナッジスケジューラ
        for pane in self.panes:
            if not pane.nudge_active:
                continue
            outcome = pane.nudge.tick(now, pane.state)
            if outcome == NudgeTickOutcome.SENT:
                text = self.stores.presets.text_for_index(pane.nudge.config.preset_index)
                if text is not None:
                    self._spawn(self._send_nudge(
                        pane, text, pane.nudge.sent_count,
                        pane.nudge.config.effective_max_count))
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

    async def _probe(self, pane: PaneController) -> None:
        """状態プローブ。1 秒 tick と高速プローブが同じペインで並行しうるので、
        old の読み取りと state の更新は await の後に同期的に（割り込みなしで）行う。
        また後から始まったプローブの結果を古い結果で上書きしない。"""
        seq = pane.next_probe_seq()
        signals = await pane.probe_signals()
        if signals is None:
            return
        if seq < pane.applied_probe_seq:
            return   # より新しいプローブの結果が既に反映済み
        pane.applied_probe_seq = seq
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
        self.is_sending = True
        try:
            await self._run_broadcast(text, targets, track_as_task)
        finally:
            self.is_sending = False

    async def _run_broadcast(self, text: str, targets: list[PaneID],
                             track_as_task: bool) -> None:
        record = None
        if track_as_task:
            # 送信前の直近応答を基準（baseline）として全ペイン分取り終えてから begin() する。
            # 先に begin() すると、取得途中の tick が baseline 未設定のエントリを
            # 前回の回答で完了させてしまう。
            baselines: dict[PaneID, Optional[str]] = {}
            for pid in targets:
                extraction = await self.panes[pid.index].extract_latest_response()
                baselines[pid] = core_tasks.baseline_from_extraction(
                    extraction.ok, extraction.text, extraction.reason)
            record = self.tasks.begin(text, targets)
            for entry in record.entries:
                entry.baseline = baselines.get(entry.pane)

        outcomes: list[PaneSendOutcome] = []
        failures: list[PaneID] = []
        results: dict[PaneID, SendResult] = {}
        for pid in targets:
            pane = self.panes[pid.index]
            # タスク追跡対象は送信と並行して高速プローブ（短い生成の観測取りこぼし防止）
            rapid: Optional[asyncio.Task] = None
            if record is not None and pid not in self._rapid_probes:
                rapid = self.loop.create_task(
                    self._probe_rapidly(pane, RAPID_PROBE_ATTEMPTS, RAPID_PROBE_INTERVAL))
                self._rapid_probes[pid] = rapid
            result = await self._send_to_pane(pane, text)
            results[pid] = result
            if rapid is not None:
                rapid.cancel()
                self._rapid_probes.pop(pid, None)
            outcomes.append(PaneSendOutcome(
                pid, result.ok,
                result.failure_reason_jp or result.method_label))
            if not result.ok:
                failures.append(pid)
                if record is not None:
                    core_tasks.update_entry(record, pid, PaneTaskStatus.FAILED,
                                            None, datetime.now())
            # macOS 版と同じく 1 ペイン完了ごとに成否ドットを更新する
            self.ui.set_send_results(dict(results))

        self.stores.history_append(HistoryRecord.make_send(targets, text, outcomes))
        self.ui.set_send_results(results)
        ok_count = sum(1 for o in outcomes if o.ok)
        if not failures:
            self.ui.send_summary(f"送信完了（{ok_count}/{len(outcomes)} ペイン）")
            self._clipboard_fallback_text = None
            self.ui.set_clipboard_fallback(None)
        else:
            names = "・".join(f"{p.value}号" for p in failures)
            self.ui.send_summary(
                f"送信: {ok_count} 成功 / {len(failures)} 失敗（{names}）")
            self._clipboard_fallback_text = text
            self.ui.set_clipboard_fallback(text)
            self.ui.focus_pane(failures[0])

    async def _probe_rapidly(self, pane: PaneController, attempts: int,
                             interval: float) -> None:
        for _ in range(attempts):
            await asyncio.sleep(interval)
            if pane.unavailable:
                return
            await self._probe(pane)

    async def _send_nudge(self, pane: PaneController, text: str, n: int,
                          total: int) -> None:
        """催促の送信。ユーザの下書きを上書きしない（require_empty_input）。
        見送った場合は履歴とラベルバーに理由を残す（回数は試行として数える）。"""
        result = await self._send_to_pane(pane, text, require_empty_input=True)
        pid = pane.config.id
        if result.ok:
            note = f"送信 {n}/{total}"
        else:
            reason = result.failure_reason_jp or result.reason or "unknown"
            note = f"見送り {n}/{total}: {reason}"
            pane.status_message = f"催促を見送り: {reason}"
            self.ui.set_pane_status(pid, pane.status_message)
        self.stores.history_append(HistoryRecord.make_nudge(pid, note))
        self.ui.nudge_state_changed(pid)

    async def _send_to_pane(self, pane: PaneController, text: str,
                            require_empty_input: bool = False) -> SendResult:
        result = await pane.inject_text(text, require_empty_input=require_empty_input)
        pid = pane.config.id
        if result.ok:
            pane.status_message = f"送信しました（{result.method_label}）"
            self.ui.set_pane_status(pid, pane.status_message)
        else:
            pane.status_message = result.failure_reason_jp or "送信に失敗しました"
            self.ui.set_pane_status(pid, pane.status_message)
        return result

    def set_clipboard_fallback(self, text: Optional[str]) -> None:
        """UI から呼ばれる: 失敗時のフォールバック用テキストを受け取る。"""
        self._clipboard_fallback_text = text

    @property
    def has_clipboard_fallback(self) -> bool:
        return bool(getattr(self, "_clipboard_fallback_text", None))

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
        source = self.panes[frm.index]
        destination = self.panes[to.index]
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
            self._defer_relay(frm, to, source, destination, blocked, auto, generating)
            return

        quoted = quoted_relay(extraction.text, source.config.label, now)
        result = await destination.inject_text(quoted, require_empty_input=True)
        if result.ok:
            self.relay_guard.record_attempt(frm, datetime.now())
            destination.status_message = f"{source.config.label} から転送しました"
            source.status_message = f"{destination.config.label} へ転送しました"
            self.ui.set_pane_status(to, destination.status_message)
            self.ui.set_pane_status(frm, source.status_message)
        elif (result.reason or "") in RETRIABLE_RELAY_REASONS:
            reason = result.failure_reason_jp or result.reason or "unknown"
            self._defer_relay(frm, to, source, destination, reason, auto, generating)
            return
        else:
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
                     destination: PaneController, reason: str, auto: bool,
                     generating: Optional[datetime]) -> None:
        gave_up = self.relay_guard.defer(frm, to, reason, auto, generating,
                                         datetime.now())
        if gave_up:
            destination.status_message = f"転送を断念: {reason}"
            source.status_message = f"{destination.config.label} への転送を断念（{reason}）"
            self.stores.history_append(HistoryRecord.make_relay(
                frm, to, 0, auto, note=f"断念: {reason}"))
        else:
            destination.status_message = f"転送を見送り: {reason}"
            source.status_message = f"{destination.config.label} への転送を見送り（{reason}）"
            self.stores.history_append(HistoryRecord.make_relay(
                frm, to, 0, auto, note=f"見送り: {reason}"))
        self.ui.set_pane_status(to, destination.status_message)
        self.ui.set_pane_status(frm, source.status_message)

    async def _relay_block_reason(self, destination: PaneController) -> Optional[str]:
        """転送先がすぐ受け取れる状態か。None なら転送可（最大 4 回 × 2 秒）。"""
        last_block = "転送先の入力欄が使用中"
        for attempt in range(RELAY_BLOCK_ATTEMPTS):
            if attempt > 0:
                await asyncio.sleep(RELAY_BLOCK_RETRY_SECONDS)
            signals = await destination.probe_signals()
            if signals is None:
                return "転送先の状態を確認できません"
            if map_signals(signals) == PaneState.GENERATING:
                last_block = "転送先が生成中"
                continue
            if signals.chat_input_present and not signals.chat_input_empty:
                last_block = "転送先の入力欄に下書きがあります"
                continue
            return None
        return last_block

    # ---- タスク回収 ----

    async def _complete_task_entry(self, pane: PaneController) -> None:
        record = self.tasks.first_pending_for(pane.config.id)
        if record is None:
            return
        extraction = await pane.extract_latest_response()
        # 抽出の一時的失敗は failed に確定しない（pending のままポーリングに委ねる）
        if not extraction.ok or not extraction.text:
            return
        entry = next((e for e in record.entries if e.pane == pane.config.id), None)
        if entry is not None and entry.baseline == extraction.text:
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
                pane = self.panes[entry.pane.index]
                if core_tasks.polling_can_complete(
                        pane.state, pane.last_generating_at, pane.idle_since,
                        record.sent_at, now):
                    extraction = await pane.extract_latest_response()
                    if (extraction.ok and extraction.text
                            and extraction.text != entry.baseline):
                        self._mark_task_answer(record, pane, extraction.text)
                elif core_tasks.fallback_timing_satisfied(
                        pane.state, pane.idle_since, record.sent_at, now):
                    extraction = await pane.extract_latest_response()
                    if (extraction.ok and extraction.text
                            and core_tasks.fallback_answer_acceptable(
                                extraction.text, entry.baseline, record.text)):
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
