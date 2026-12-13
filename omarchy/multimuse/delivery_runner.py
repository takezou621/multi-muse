"""ペインごとの到達確認ループの統括（DeliveryCoordinator.swift の移植、設計 §6.5）。

- 1 ペインで同時に走る delivery は 1 件（反応の帰属を一意にするため）。追加は FIFO。
- delivery probe と既存の状態プローブ（Coordinator._probe）を交互に呼び、
  Delivery.next() のアクションを実行する。
- deadline は 1 秒 tick からの watchdog でも強制する（評価が戻らないケースでも
  未達通知を出せるようにする二重化）。
- 終端時の副作用（履歴・通知・タスク連携・バッチ集計）は Coordinator 側の
  on_first_injection / on_finish で行う。
"""

from __future__ import annotations

import asyncio
import sys
import time
import traceback
from typing import TYPE_CHECKING, Callable, Optional

from .core.delivery import (Delivery, DeliveryAction, DeliveryBaseline, DeliveryIssue,
                            DeliveryObservation, DeliveryOrigin, DeliveryPhase,
                            DeliveryProbeResult, DeliverySnapshot, DeliveryTiming,
                            STANDARD_TIMING, cancellable_first_injection, deferral_reason)
from .core.send_result import SendResult
from .panes import PaneID

if TYPE_CHECKING:
    from .web.pane import PaneController


class DeliveryRunner:
    def __init__(self, panes: list[PaneController], loop: asyncio.AbstractEventLoop,
                 probe: Callable[[PaneController], object],
                 timing: DeliveryTiming = STANDARD_TIMING):
        self.loop = loop
        self._probe = probe
        self._timing = timing
        self.deliveries: dict[PaneID, DeliverySnapshot] = {}
        self.on_first_injection: Optional[Callable[[PaneID, SendResult], None]] = None
        self.on_finish: Optional[Callable[[PaneID, DeliverySnapshot], None]] = None
        # スナップショットの更新を UI に届ける（window._set_delivery につなぐ）
        self.on_publish: Optional[Callable[[PaneID, DeliverySnapshot], None]] = None
        self._active: dict[str, Delivery] = {}
        self._running_pane: dict[PaneID, str] = {}
        self._queued: dict[PaneID, list[Delivery]] = {}
        self._panes: dict[PaneID, PaneController] = {}
        self._tasks: set[asyncio.Task] = set()
        self._reported: set[str] = set()
        self._last_undelivered_text: dict[PaneID, str] = {}
        self._first_injection_waiters: dict[str, list[asyncio.Future]] = {}

    # ---- 起動 ----

    def start(self, pane: PaneController, text: str, origin: DeliveryOrigin,
              require_empty_input: bool, batch_id: Optional[str] = None,
              adopt_stale_input: bool = True) -> str:
        """delivery を登録し、ペインが空いていれば直ちに実行する。空いていなければ FIFO に積む。"""
        self._panes[pane.config.id] = pane
        delivery = Delivery(pane=pane.config.id, origin=origin, text=text,
                            require_empty_input=require_empty_input,
                            started_at=time.monotonic(), timing=self._timing,
                            adopt_stale_input=adopt_stale_input)
        delivery.batch_id = batch_id
        self._active[delivery.id] = delivery
        if self._running_pane.get(pane.config.id) is None:
            self._running_pane[pane.config.id] = delivery.id
            self._publish(delivery)
            self._spawn(self._run(delivery.id))
        else:
            # キュー待ちの delivery は publish しない（ペインのスナップショットが
            # 実行中の delivery で上書きされるのを防ぐ。集計は on_finish の snapshot）。
            self._queued.setdefault(pane.config.id, []).append(delivery)
        return delivery.id

    def _spawn(self, coro) -> asyncio.Task:
        """create_task の結果を保持し、例外を握りつぶさずログに出す。"""
        task = self.loop.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._on_done)
        return task

    def _on_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            print("delivery_runner: ループで例外: "
                  + "".join(traceback.format_exception(type(error), error,
                                                       error.__traceback__)),
                  file=sys.stderr)

    async def start_awaiting_first_injection(self, pane: PaneController, text: str,
                                             origin: DeliveryOrigin) -> tuple[str, SendResult]:
        """最初の注入結果だけを待つ（relay 用）。その後の確認はバックグラウンドで続く。
        ペインの前の delivery が実行中でキューに積まれるときは待たせず、
        見送り（pane-queued、再試行対象・上限カウント対象外）として即時に返す。"""
        delivery_id = self.start(pane, text, origin, require_empty_input=True)
        delivery = self._active.get(delivery_id)
        if delivery is None:
            return delivery_id, SendResult(ok=False, reason="delivery-not-injected")
        if self._running_pane.get(delivery.pane) != delivery_id:
            # キュー待ちは relay の await を止めない（deadline は消費しない）。relay は
            # 従来どおり見送り（クールダウン後の再試行）として扱える reason で即解放する。
            # キューは前の delivery が終端すれば進むので必ず解消する待ち = 上限カウント
            # の対象外（core.relay.DEFERRAL_LIMIT_EXEMPT_REASONS）。
            queue = self._queued.get(delivery.pane)
            if queue:
                self._queued[delivery.pane] = [d for d in queue if d.id != delivery_id]
            self._active.pop(delivery_id, None)
            return delivery_id, SendResult(ok=False, reason="pane-queued")
        if delivery.first_injection_result is not None:
            return delivery_id, delivery.first_injection_result
        future: asyncio.Future = self.loop.create_future()
        self._first_injection_waiters.setdefault(delivery_id, []).append(future)
        return delivery_id, await future

    def cancel(self, delivery_id: str) -> None:
        """注入を試みていない delivery を静かに止める（relay の見送り・確定失敗時）。
        書き込みまで至った（または evaluate-failed で書き込みまで至ったか不明な）
        ときは止めない（cancellable_first_injection 参照）。"""
        delivery = self._active.get(delivery_id)
        if delivery is None or delivery.is_terminal() or delivery.cancelled:
            return
        if not cancellable_first_injection(delivery.first_injection_result):
            return
        delivery.cancel()
        snap = self.deliveries.get(delivery.pane)
        if (delivery.phase == DeliveryPhase.WAITING_READY
                and delivery.first_injection_result is None
                and snap is not None and snap.id == delivery_id):
            self.deliveries.pop(delivery.pane, None)
            self._publish_cleared(delivery.pane)

    def resend(self, pane: PaneController) -> Optional[str]:
        """未達だったペインへ同じテキストを手動再送する。"""
        text = self._last_undelivered_text.get(pane.config.id)
        if text is None:
            return None
        return self.start(pane, text, DeliveryOrigin.MANUAL_RESEND, require_empty_input=True)

    def undelivered_text(self, pane_id: PaneID) -> Optional[str]:
        return self._last_undelivered_text.get(pane_id)

    def has_delivery(self, pane_id: PaneID) -> bool:
        """実行中・キュー待ちの delivery がそのペインにあるか。
        タスク完了判定の「送信していないエントリは判定から外す」に使う。"""
        if self._running_pane.get(pane_id) is not None:
            return True
        return bool(self._queued.get(pane_id))

    def watchdog(self, now: float) -> None:
        """tick から呼ぶ deadline の強制。ループが評価で止まっていても終端させる。
        キュー待ちの delivery は対象外（deadline は実行開始から数える）。"""
        running = set(self._running_pane.values())
        for delivery in list(self._active.values()):
            if (delivery.id not in running or delivery.is_terminal()
                    or delivery.cancelled):
                continue
            if now - delivery.started_at >= self._timing.deadline:
                delivery.finish_undelivered(delivery.issue or self._default_issue(delivery), now)
                self._finish(delivery)

    # ---- ループ ----

    async def _run(self, delivery_id: str) -> None:
        delivery = self._active.get(delivery_id)
        if delivery is None:
            return
        pane = self._panes.get(delivery.pane)
        if pane is None:
            self._active.pop(delivery_id, None)
            self._running_pane.pop(delivery.pane, None)
            return
        delivery.begin(time.monotonic())
        self._publish(delivery)
        try:
            try:
                while not delivery.is_terminal() and not delivery.cancelled:
                    now = time.monotonic()
                    if now - delivery.started_at >= self._timing.deadline:
                        delivery.finish_undelivered(delivery.issue or self._default_issue(delivery), now)
                        break
                    await self._probe(pane)
                    probe = await pane.probe_delivery(delivery.text)
                    obs = DeliveryObservation(now=time.monotonic(), pane_state=pane.state,
                                              probe=probe, is_loading=bool(pane.is_loading))
                    action = delivery.next(obs)
                    # deadline までの残り時間が注入 1 回分（クリア待ち込み）に足りない
                    # ときは注入・再送を始めない。半端な注入のまま deadline を迎えると
                    # 未達通知に到達確認が乗らない。終端はループ冒頭と watchdog の
                    # deadline 判定に任せる。
                    too_late = (action.kind in ("inject", "resubmit")
                                and obs.now - delivery.started_at
                                >= self._timing.deadline - self._timing.injection_reserve_seconds)
                    if not too_late:
                        if action.kind == "inject":
                            # baseline は最初の注入直前のこの観測から 1 回だけ採る（next() が
                            # inject を返すのは probe が有効なときなので、ここでは必ず採れる）。
                            if delivery.baseline is None and probe is not None:
                                delivery.set_baseline(DeliveryBaseline.from_probe(probe))
                            result = await pane.inject_text(delivery.text,
                                                            require_empty_input=bool(action.require_empty_input))
                            delivery.record_injection(result, time.monotonic())
                            self._resume_waiters(delivery_id)
                            # 最初の注入だけを上位に知らせる。再注入（attempts > 1）で
                            # 送信結果と statusMessage を書き戻さない（N7）。
                            if delivery.attempts == 1 and self.on_first_injection is not None:
                                self.on_first_injection(delivery.pane, result)
                        elif action.kind == "resubmit":
                            outcome = await pane.resubmit(delivery.text)
                            delivery.record_resubmit(outcome.ok, time.monotonic())
                    self._publish(delivery)
                    if delivery.is_terminal() or delivery.cancelled:
                        break
                    # 待機理由が立った時点で、最初の注入を待つ呼び出し（relay）に
                    # 見送りを返す。注入が完了している（first_injection_result あり）
                    # 場合は record_injection で解放済み。55 秒の deadline を待たせない。
                    if (not delivery.is_terminal() and not delivery.cancelled
                            and delivery.first_injection_result is None
                            and delivery.issue is not None
                            and deferral_reason(delivery.issue) is not None):
                        self._resume_waiters(delivery_id)
                    interval = self._poll_interval(delivery, time.monotonic())
                    await asyncio.sleep(interval)
            except Exception:
                # ループ内の例外（評価の不具合等）で relay の await が永久に止まらない
                # よう、理由付きで終端して終端処理（waiter 解放・履歴・通知）まで行う。
                print("delivery_runner: ループで例外:\n" + traceback.format_exc(),
                      file=sys.stderr)
                if not delivery.is_terminal() and not delivery.cancelled:
                    delivery.finish_undelivered(DeliveryIssue.PROBE_FAILED, time.monotonic())
                if delivery.is_terminal():
                    self._finish(delivery)
            if delivery.cancelled:
                snap = self.deliveries.get(delivery.pane)
                if snap is not None and snap.id == delivery.id:
                    self.deliveries.pop(delivery.pane, None)
                    self._publish_cleared(delivery.pane)
                self._resume_waiters(delivery_id)
            elif delivery.is_terminal():
                self._finish(delivery)
        finally:
            # 終端・停止済みの delivery は以後誰からも参照されないので
            # 二重報告ガードの _reported も掃除する（N8）
            self._active.pop(delivery_id, None)
            self._reported.discard(delivery_id)
            self._running_pane.pop(delivery.pane, None)
            queued = self._queued.get(delivery.pane)
            if queued:
                next_delivery = queued.pop(0)
                self._running_pane[delivery.pane] = next_delivery.id
                self._spawn(self._run(next_delivery.id))

    def _poll_interval(self, delivery: Delivery, now: float) -> float:
        if delivery.last_sent_at is not None and now - delivery.last_sent_at < self._timing.fast_window_seconds:
            return self._timing.fast_poll_interval
        return self._timing.poll_interval

    def _default_issue(self, delivery: Delivery) -> DeliveryIssue:
        if delivery.issue is not None:
            return delivery.issue
        if delivery.phase == DeliveryPhase.AWAITING_REACTION:
            return DeliveryIssue.NO_REACTION
        if delivery.phase == DeliveryPhase.AWAITING_APPEARANCE:
            return DeliveryIssue.NOT_APPEARED
        return DeliveryIssue.PROBE_FAILED

    def _finish(self, delivery: Delivery) -> None:
        if delivery.id in self._reported:
            return
        self._reported.add(delivery.id)
        self._resume_waiters(delivery.id)
        self._publish(delivery)
        if delivery.phase == DeliveryPhase.UNDELIVERED:
            self._last_undelivered_text[delivery.pane] = delivery.text
        elif delivery.phase == DeliveryPhase.DELIVERED:
            # 前の未達文は解消されたので掃除する（再送メニューと退避が古い文を
            # 参照し続けないようにする）
            self._last_undelivered_text.pop(delivery.pane, None)
        if self.on_finish is not None:
            self.on_finish(delivery.pane, delivery.snapshot(time.monotonic()))

    def _publish_cleared(self, pane_id: PaneID) -> None:
        """キャンセル済み delivery がペインのスナップショットを占めていたとき、
        UI 側の表示もクリアする（Swift 版の panes[..].delivery = nil と同じ）。"""
        if self.on_publish is not None:
            self.on_publish(pane_id, None)

    def _resume_waiters(self, delivery_id: str) -> None:
        waiters = self._first_injection_waiters.pop(delivery_id, None)
        if not waiters:
            return
        delivery = self._active.get(delivery_id)
        result: Optional[SendResult] = None
        if delivery is not None and delivery.first_injection_result is not None:
            result = delivery.first_injection_result
        elif delivery is not None and delivery.issue is not None:
            reason = deferral_reason(delivery.issue)
            if reason is not None:
                result = SendResult(ok=False, reason=reason)
        if result is None:
            result = SendResult(ok=False, reason="delivery-not-injected")
        for future in waiters:
            if not future.done():
                future.set_result(result)

    def _publish(self, delivery: Delivery) -> None:
        snapshot = delivery.snapshot(time.monotonic())
        self.deliveries[delivery.pane] = snapshot
        if self.on_publish is not None:
            self.on_publish(delivery.pane, snapshot)
