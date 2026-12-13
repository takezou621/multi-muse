"""到達確認状態機械のテスト（設計 §7.1）。

Swift の DeliveryTrackerTests と同じシナリオ表
（Tests/Fixtures/delivery_scenarios.json）を実行し、macOS 版 / Omarchy 版の
同等性を機械的に保証する。
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import unittest
from pathlib import Path

OMARCHY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(OMARCHY))


def _gi_webkit_available() -> bool:
    try:
        import gi
        gi.require_version("WebKit2", "4.1")
        gi.require_version("Gtk", "3.0")
        from gi.repository import WebKit2  # noqa: F401
        return True
    except Exception:
        return False


GI = _gi_webkit_available()

from multimuse.core.delivery import (Delivery, DeliveryAction, DeliveryBaseline,
                                     DeliveryIssue, DeliveryObservation, DeliveryOrigin,
                                     DeliveryPhase, DeliveryProbeResult, DeliveryTiming,
                                     cancellable_first_injection, deferral_reason,
                                     wrote_or_possibly_sent, STANDARD_TIMING)
from multimuse.core.send_result import ResubmitOutcome, SendResult
from multimuse.delivery_runner import DeliveryRunner
from multimuse.panes import PaneID

SCENARIO_FIXTURE = OMARCHY.parent / "Tests" / "Fixtures" / "delivery_scenarios.json"


class DeliveryScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fixture = json.loads(SCENARIO_FIXTURE.read_text(encoding="utf-8"))

    def _probe_from_step(self, step):
        raw = step.get("probe")
        if raw is None:
            return None
        return DeliveryProbeResult.parse(json.dumps(raw, ensure_ascii=False))

    def _run(self, name: str) -> None:
        scenario = next(s for s in self.fixture["scenarios"] if s["name"] == name)
        started_at = 0.0
        delivery = Delivery(pane=PaneID(1), origin=DeliveryOrigin.BROADCAST,
                            text="到達確認テストの送信文",
                            require_empty_input=bool(scenario.get("requireEmptyInput", False)),
                            started_at=started_at)
        if scenario.get("baseline"):
            base = scenario["baseline"]
            delivery.set_baseline(DeliveryBaseline(
                user_matches=base.get("userMatches", 0),
                loose_matches=base.get("looseMatches", 0),
                assistant_count=base.get("assistantCount", 0),
                last_assistant_sig=base.get("lastAssistantSig"),
                last_block_matches=bool(base.get("lastBlockMatches", False))))
        for step in scenario["steps"]:
            when = step["t"]
            obs = DeliveryObservation(now=when, pane_state=step.get("paneState"),
                                      probe=self._probe_from_step(step),
                                      is_loading=bool(step.get("isLoading", False)))
            action = delivery.next(obs)
            context = f"[{name}] t={when}"
            expected_action = step["expectAction"]
            if expected_action == "wait":
                self.assertEqual(action.kind, "wait", context)
            elif expected_action == "inject":
                self.assertEqual(action.kind, "inject", f"{context}: {action}")
                if step.get("expectRequireEmpty") is not None:
                    self.assertEqual(action.require_empty_input,
                                     bool(step["expectRequireEmpty"]),
                                     f"{context} requireEmptyInput")
            elif expected_action == "resubmit":
                self.assertEqual(action.kind, "resubmit", f"{context}: {action}")
            elif expected_action == "finishDelivered":
                self.assertEqual(action.kind, "finishDelivered", f"{context}: {action}")
            elif expected_action == "finishUndelivered":
                self.assertEqual(action.kind, "finishUndelivered", f"{context}: {action}")
                if step.get("expectIssue"):
                    self.assertEqual(action.issue, DeliveryIssue(step["expectIssue"]),
                                     f"{context} issue")
            else:
                self.fail(f"{context}: 未知の期待アクション {expected_action}")
            if action.kind == "wait":
                if step.get("expectPhase"):
                    self.assertEqual(delivery.phase, DeliveryPhase(step["expectPhase"]),
                                     f"{context} phase")
                if step.get("expectIssue"):
                    self.assertEqual(delivery.issue, DeliveryIssue(step["expectIssue"]),
                                     f"{context} issue")
            # アクションの効果を適用する
            if action.kind == "inject" and step.get("injectResult") is not None:
                raw = step["injectResult"]
                delivery.record_injection(
                    SendResult(ok=bool(raw["ok"]), reason=raw.get("reason"),
                               send_method=raw.get("sendMethod")), when)
            if action.kind == "resubmit":
                delivery.record_resubmit(ok=bool(step.get("resubmitOk", True)), at=when)
        # 最終状態
        expect = scenario["expect"]
        now = max((step["t"] for step in scenario["steps"]), default=0.0)
        snapshot = delivery.snapshot(now)
        self.assertEqual(delivery.phase, DeliveryPhase(expect["phase"]), f"[{name}] phase")
        if expect.get("attempts") is not None:
            self.assertEqual(delivery.attempts, expect["attempts"], f"[{name}] attempts")
        if expect.get("resubmits") is not None:
            self.assertEqual(delivery.resubmits, expect["resubmits"], f"[{name}] resubmits")
        if expect.get("appearanceVerified") is not None:
            self.assertEqual(delivery.appearance_verified, bool(expect["appearanceVerified"]),
                             f"[{name}] appearanceVerified")
        if expect.get("duplicateSuspected") is not None:
            self.assertEqual(delivery.duplicate_suspected, bool(expect["duplicateSuspected"]),
                             f"[{name}] duplicateSuspected")
        if expect.get("issue"):
            self.assertEqual(delivery.issue, DeliveryIssue(expect["issue"]), f"[{name}] issue")
        else:
            self.assertIsNone(delivery.issue, f"[{name}] issue は None")
        if expect.get("elapsed") is not None:
            self.assertAlmostEqual(snapshot.elapsed, expect["elapsed"], delta=0.001,
                                   msg=f"[{name}] elapsed")
        if expect.get("tAppear") is not None:
            self.assertAlmostEqual(snapshot.t_appear or -1.0, expect["tAppear"], delta=0.001,
                                   msg=f"[{name}] tAppear")
        if expect.get("tReact") is not None:
            self.assertAlmostEqual(snapshot.t_react or -1.0, expect["tReact"], delta=0.001,
                                   msg=f"[{name}] tReact")
        if expect.get("expectNoAppear"):
            self.assertIsNone(delivery.appeared_at, f"[{name}] 出現を検知していないこと")
        if expect.get("baseline") is not None:
            base = expect["baseline"]
            self.assertEqual(
                delivery.baseline,
                DeliveryBaseline(
                    user_matches=base.get("userMatches", 0),
                    loose_matches=base.get("looseMatches", 0),
                    assistant_count=base.get("assistantCount", 0),
                    last_assistant_sig=base.get("lastAssistantSig"),
                    last_block_matches=bool(base.get("lastBlockMatches", False))),
                f"[{name}] baseline")
        # 未達の通知は 55 秒 deadline + ループ遅延を含めて 60 秒以内
        if delivery.phase == DeliveryPhase.UNDELIVERED:
            self.assertLessEqual(snapshot.elapsed, 56.0, f"[{name}] 未達通知までの秒数")

    def test_normal_delivered(self) -> None:
        self._run("normal-delivered")

    def test_late_appearance_6s(self) -> None:
        self._run("late-appearance-6s")

    def test_disappear_reinject_then_not_appeared(self) -> None:
        self._run("disappear-reinject-then-not-appeared")

    def test_send_not_executed_resubmits(self) -> None:
        self._run("send-not-executed-resubmits")

    def test_send_not_confirmed_then_appears(self) -> None:
        self._run("send-not-confirmed-then-appears")

    def test_appearance_no_reaction(self) -> None:
        self._run("appearance-no-reaction")

    def test_reaction_without_appearance(self) -> None:
        self._run("reaction-without-appearance")

    def test_wait_approval(self) -> None:
        self._run("wait-approval")

    def test_wait_logged_out(self) -> None:
        self._run("wait-logged-out")

    def test_generating_then_idle_injects(self) -> None:
        self._run("generating-then-idle-injects")

    def test_wait_off_chat(self) -> None:
        self._run("wait-off-chat")

    def test_wait_loading(self) -> None:
        self._run("wait-loading")

    def test_wait_draft(self) -> None:
        self._run("wait-draft")

    def test_duplicate_suspected(self) -> None:
        self._run("duplicate-suspected")

    def test_last_block_fallback(self) -> None:
        self._run("last-block-fallback")

    def test_js_mismatch_immediate(self) -> None:
        self._run("js-mismatch-immediate")

    def test_resubmit_from_stale_input(self) -> None:
        self._run("resubmit-from-stale-input")

    def test_detector_blind_no_reinject(self) -> None:
        self._run("detector-blind-no-reinject")

    def test_existing_conversation_reinjects(self) -> None:
        self._run("existing-conversation-reinjects")

    def test_resubmit_failed_waits_interval(self) -> None:
        self._run("resubmit-failed-waits-interval")

    def test_probe_js_mismatch_immediate(self) -> None:
        self._run("probe-js-mismatch-immediate")

    def test_evaluate_failed_waits_appear_timeout(self) -> None:
        self._run("evaluate-failed-waits-appear-timeout")


class DeliveryUnitTest(unittest.TestCase):
    """シナリオ表以外の直接テスト。"""

    def test_probe_result_tolerates_missing_keys(self) -> None:
        result = DeliveryProbeResult.parse('{"ok": true}')
        self.assertIsNotNone(result)
        self.assertTrue(result.ok)
        self.assertFalse(result.input_present)
        self.assertTrue(result.input_empty)
        self.assertEqual(result.user_matches, 0)
        self.assertEqual(result.user_total, 0)
        self.assertIsNone(result.last_assistant_sig)
        self.assertEqual(result.samples, [])
        failure = DeliveryProbeResult.parse('{"ok": false, "reason": "not-muse-host"}')
        self.assertEqual(failure.reason, "not-muse-host")
        self.assertIsNone(DeliveryProbeResult.parse("not-json"))
        self.assertIsNone(DeliveryProbeResult.parse(None))

    def test_snapshot_records_last_sent_at(self) -> None:
        """スナップショットが実際に送信した時刻（last_sent_at）を持つこと（N1 回帰）。
        タスクの完了判定はこの時刻を「送信以降」の基準にする。"""
        delivery = Delivery(pane=PaneID(1), origin=DeliveryOrigin.BROADCAST, text="テスト",
                            require_empty_input=False, started_at=0.0)
        self.assertIsNone(delivery.snapshot(0.0).last_sent_at, "送信前は None")
        delivery.record_injection(SendResult(ok=True), at=1.2)
        self.assertEqual(delivery.snapshot(1.2).last_sent_at, 1.2, "注入 ok の時刻が入る")
        before_inject = Delivery(pane=PaneID(2), origin=DeliveryOrigin.BROADCAST, text="テスト",
                                 require_empty_input=False, started_at=0.0)
        before_inject.record_injection(SendResult(ok=False, reason="no-input"), at=1.0)
        self.assertIsNone(before_inject.snapshot(1.0).last_sent_at,
                          "注入前の失敗では記録されない")

    def test_cancellable_first_injection(self) -> None:
        """relay の見送りで delivery を止めてよいかの判定（N3 回帰）。
        evaluate-failed（タイムアウトを含む評価失敗）は書き込みまで至ったか不明なので
        「結果不明」として扱い、delivery を止めない。"""
        self.assertTrue(cancellable_first_injection(None), "注入結果がなければ止めてよい")
        self.assertFalse(cancellable_first_injection(SendResult(ok=True)))
        self.assertFalse(cancellable_first_injection(
            SendResult(ok=False, reason="send-not-executed")))
        self.assertFalse(cancellable_first_injection(
            SendResult(ok=False, reason="send-not-confirmed")))
        self.assertFalse(cancellable_first_injection(
            SendResult(ok=False, reason="evaluate-failed")), "結果不明（タイムアウト含む）は止めない")
        self.assertTrue(cancellable_first_injection(
            SendResult(ok=False, reason="no-input")), "注入前に確定した失敗は止めてよい")
        self.assertTrue(cancellable_first_injection(
            SendResult(ok=False, reason="not-muse-host")))

    def test_wrote_or_possibly_sent(self) -> None:
        """relay から見て「書き込み済みの可能性がある」注入結果（M-1 回帰）。
        evaluate-failed は書き込みの成否が不明だが実際には送信されている可能性が
        あるので relay を再試行（defer）せず delivery に任せる。cancellable は
        この否定と一致する。"""
        self.assertFalse(wrote_or_possibly_sent(None))
        self.assertTrue(wrote_or_possibly_sent(SendResult(ok=True)))
        self.assertTrue(wrote_or_possibly_sent(
            SendResult(ok=False, reason="send-not-executed")))
        self.assertTrue(wrote_or_possibly_sent(
            SendResult(ok=False, reason="send-not-confirmed")))
        self.assertTrue(wrote_or_possibly_sent(
            SendResult(ok=False, reason="evaluate-failed")),
            "書き込み済みの可能性があるため relay を再試行しない")
        self.assertFalse(wrote_or_possibly_sent(
            SendResult(ok=False, reason="no-input")))
        self.assertFalse(wrote_or_possibly_sent(
            SendResult(ok=False, reason="not-muse-host")))
        results = [None, SendResult(ok=True), SendResult(ok=False, reason="evaluate-failed"),
                   SendResult(ok=False, reason="no-input"),
                   SendResult(ok=False, reason="send-not-confirmed")]
        for result in results:
            self.assertEqual(cancellable_first_injection(result),
                             not wrote_or_possibly_sent(result),
                             "cancellable は wrote_or_possibly_sent の否定と一致する")

    def test_resubmit_budget_exhausted(self) -> None:
        delivery = Delivery(pane=PaneID(1), origin=DeliveryOrigin.BROADCAST, text="テスト",
                            require_empty_input=False, started_at=0.0)
        delivery.set_baseline(DeliveryBaseline())
        needle_probe = DeliveryProbeResult(ok=True, input_present=True, input_empty=False,
                                           input_has_needle=True)
        delivery.record_injection(SendResult(ok=True), at=0.5)
        self.assertEqual(
            delivery.next(DeliveryObservation(now=3.0, pane_state="idle",
                                              probe=needle_probe)).kind, "resubmit")
        delivery.record_resubmit(ok=True, at=3.0)
        self.assertEqual(
            delivery.next(DeliveryObservation(now=5.0, pane_state="idle",
                                              probe=needle_probe)).kind, "resubmit")
        delivery.record_resubmit(ok=True, at=5.0)
        # 予算を使い切った後は resubmit しない。出現タイムアウト後は
        # 送信文が入力欄に残っているので「送信未確認」の issue が立つ
        self.assertEqual(
            delivery.next(DeliveryObservation(now=13.5, pane_state="idle",
                                              probe=needle_probe)).kind, "wait")
        self.assertEqual(delivery.resubmits, 2)
        self.assertEqual(delivery.attempts, 1)
        self.assertEqual(delivery.issue, DeliveryIssue.SEND_NOT_CONFIRMED)

    def test_standard_injection_reserve_covers_polling_and_clear_wait(self) -> None:
        """P2 回帰: ボタン出現待ちポーリング（1.5s）+ クリア待ち（0.7s）= 2.2s を超える
        余裕を injection_reserve_seconds（3.0s）として確保すること。"""
        self.assertEqual(STANDARD_TIMING.injection_reserve_seconds, 3.0)
        self.assertGreater(STANDARD_TIMING.injection_reserve_seconds, 2.2)

    def test_pre_send_generating_is_not_reaction(self) -> None:
        """待機中に観測した generating は反応と数えない（送信後のみ反応とみなす）。"""
        delivery = Delivery(pane=PaneID(1), origin=DeliveryOrigin.BROADCAST, text="テスト",
                            require_empty_input=False, started_at=0.0)
        delivery.set_baseline(DeliveryBaseline())
        action = delivery.next(DeliveryObservation(
            now=1.0, pane_state="generating",
            probe=DeliveryProbeResult(ok=True, input_present=True)))
        self.assertEqual(action.kind, "wait")
        self.assertIsNone(delivery.reaction)
        self.assertFalse(delivery.is_terminal())

    def test_terminal_ignores_records(self) -> None:
        """終端後の record_injection / record_resubmit は何も変えない（M1）。"""
        delivery = Delivery(pane=PaneID(1), origin=DeliveryOrigin.BROADCAST, text="テスト",
                            require_empty_input=False, started_at=0.0)
        delivery.set_baseline(DeliveryBaseline())
        self.assertEqual(delivery.next(DeliveryObservation(
            now=0.5, pane_state="idle",
            probe=DeliveryProbeResult(ok=True, input_present=True))).kind, "inject")
        delivery.record_injection(SendResult(ok=True), at=1.0)
        self.assertEqual(delivery.phase, DeliveryPhase.AWAITING_APPEARANCE)
        self.assertEqual(delivery.next(DeliveryObservation(
            now=1.5, pane_state="generating",
            probe=DeliveryProbeResult(ok=True, input_present=True))).kind, "finishDelivered")
        attempts_before = delivery.attempts
        resubmits_before = delivery.resubmits

        # 終端後に遅着きの注入結果と resubmit 結果が届いても無視される
        delivery.record_injection(SendResult(ok=True), at=10.0)
        delivery.record_injection(SendResult(ok=False, reason="js-mismatch"), at=10.5)
        delivery.record_resubmit(ok=True, at=11.0)
        self.assertEqual(delivery.phase, DeliveryPhase.DELIVERED)
        self.assertEqual(delivery.attempts, attempts_before,
                         "終端後の record_injection で attempts が増えない")
        self.assertEqual(delivery.resubmits, resubmits_before,
                         "終端後の record_resubmit で resubmits が増えない")
        self.assertIsNone(delivery.issue, "終端後の遅着きの失敗で issue が書き換わらない")

    def test_deferral_reason_mapping(self) -> None:
        """待機理由が relay の見送り（再試行対象）reason コードに写像されること（M5）。
        probe_failed は「注入前の probe 失敗」で書き込みを試みていないため、
        書き込みの成否不明の注入時 evaluate-failed とは別コードにする（N-3 回帰）。
        承認待ちは実行待ち（pane-queued、旧 pane-busy）と別コードにして上限カウント
        の対象にする（N-1b 回帰）。"""
        self.assertEqual(deferral_reason(DeliveryIssue.DRAFT_PRESENT), "input-not-empty")
        self.assertEqual(deferral_reason(DeliveryIssue.GENERATING), "pane-generating")
        self.assertEqual(deferral_reason(DeliveryIssue.APPROVAL_WAITING),
                         "pane-approval-waiting")
        self.assertEqual(deferral_reason(DeliveryIssue.LOGGED_OUT), "pane-logged-out")
        self.assertEqual(deferral_reason(DeliveryIssue.PROBE_FAILED), "probe-failed")
        self.assertIsNone(deferral_reason(DeliveryIssue.INJECT_FAILED))
        self.assertIsNone(deferral_reason(DeliveryIssue.NO_REACTION))

    def test_scenario_fixture_exists_and_names_match(self) -> None:
        scenario_names = {s["name"] for s in self.fixture_scenarios()}
        expected = {"normal-delivered", "late-appearance-6s",
                    "disappear-reinject-then-not-appeared", "send-not-executed-resubmits",
                    "send-not-confirmed-then-appears", "appearance-no-reaction",
                    "reaction-without-appearance", "wait-approval", "wait-logged-out",
                    "generating-then-idle-injects", "wait-off-chat", "wait-loading",
                    "wait-draft", "duplicate-suspected", "last-block-fallback",
                    "js-mismatch-immediate", "resubmit-from-stale-input",
                    "detector-blind-no-reinject", "existing-conversation-reinjects",
                    "resubmit-failed-waits-interval", "probe-js-mismatch-immediate",
                    "evaluate-failed-waits-appear-timeout"}
        self.assertEqual(scenario_names, expected)

    @classmethod
    def fixture_scenarios(cls) -> list:
        return json.loads(SCENARIO_FIXTURE.read_text(encoding="utf-8"))["scenarios"]


class _RunnerPane:
    """DeliveryRunner が触る属性だけを持つ PaneController の代役。
    probe_results / inject_results を与えると列の順に返し、尽きたら最後の要素を
    返し続ける。inject_calls は注入の呼び出し記録（N5/N7/N8 の検査に使う）。"""

    def __init__(self, pane_id=PaneID(1), probe_result=None, raise_on_probe=False,
                 inject_result=None, probe_results=None, inject_results=None):
        from types import SimpleNamespace
        self.config = SimpleNamespace(id=pane_id)
        self.state = None
        self.is_loading = False
        self._probe_result = probe_result
        self._probe_results = list(probe_results) if probe_results else None
        self._raise_on_probe = raise_on_probe
        self._inject_result = inject_result or SendResult(ok=True, send_method="button")
        self._inject_results = list(inject_results) if inject_results else None
        self.inject_calls: list[tuple[str, bool]] = []

    async def probe_delivery(self, needle):
        await asyncio.sleep(0)
        if self._raise_on_probe:
            raise RuntimeError("boom")
        if self._probe_results is not None:
            return self._probe_results.pop(0) if len(self._probe_results) > 1 \
                else self._probe_results[0]
        return self._probe_result

    async def inject_text(self, text, require_empty_input=False):
        await asyncio.sleep(0)
        self.inject_calls.append((text, require_empty_input))
        if self._inject_results is not None:
            return self._inject_results.pop(0) if len(self._inject_results) > 1 \
                else self._inject_results[0]
        return self._inject_result

    async def resubmit(self, needle):
        await asyncio.sleep(0)
        return ResubmitOutcome(ok=True, send_method="button")


async def _noop_probe(pane) -> None:
    await asyncio.sleep(0)


class _StalledPane(_RunnerPane):
    """probe_delivery が戻らない（評価が止まった状態の模倣）。"""

    async def probe_delivery(self, needle):
        await asyncio.sleep(30)
        return None


class DeliveryRunnerTests(unittest.IsolatedAsyncioTestCase):
    """DeliveryRunner の配線と例外・watchdog・待機理由のテスト。
    runner は gi に依存しない（PaneController は型ヒントのみ）。"""

    def _runner(self, loop, pane, timing=None):
        return DeliveryRunner([pane], loop, probe=_noop_probe,
                              timing=timing or STANDARD_TIMING)

    async def _stop_runner(self, runner) -> None:
        for task in list(runner._tasks):
            task.cancel()
        if runner._tasks:
            await asyncio.gather(*runner._tasks, return_exceptions=True)

    async def test_loop_exception_finishes_and_releases_waiter(self) -> None:
        """H5 回帰: ループ内の例外で delivery が沈黙せず、理由付きで終端して
        relay の await（first injection waiter）が解放されること。"""
        loop = asyncio.get_running_loop()
        pane = _RunnerPane(raise_on_probe=True)
        runner = self._runner(loop, pane)
        try:
            waiter = asyncio.ensure_future(
                runner.start_awaiting_first_injection(pane, "x", DeliveryOrigin.RELAY))
            delivery_id, result = await asyncio.wait_for(waiter, timeout=5)
            self.assertFalse(result.ok)
            self.assertEqual(result.reason, "probe-failed",
                             "probeFailed の写像（再試行対象の見送り）で解放される"
                             "（N-3: 注入時の evaluate-failed とは別コード）")
            snap = runner.deliveries[PaneID(1)]
            self.assertEqual(snap.phase, DeliveryPhase.UNDELIVERED)
            self.assertEqual(snap.issue, DeliveryIssue.PROBE_FAILED)
        finally:
            await self._stop_runner(runner)

    async def test_wait_reason_releases_first_injection_waiter(self) -> None:
        """M5(b) 回帰: 待機理由（下書きあり）が出た時点で最初の注入結果として
        見送りを返し、55 秒の deadline を待たせないこと。"""
        loop = asyncio.get_running_loop()
        draft_probe = DeliveryProbeResult(ok=True, input_present=True, input_empty=False,
                                          input_has_needle=False)
        pane = _RunnerPane(probe_result=draft_probe)
        runner = self._runner(loop, pane)
        try:
            waiter = asyncio.ensure_future(
                runner.start_awaiting_first_injection(pane, "x", DeliveryOrigin.RELAY))
            delivery_id, result = await asyncio.wait_for(waiter, timeout=5)
            self.assertFalse(result.ok)
            self.assertEqual(result.reason, "input-not-empty")
            # delivery 自体は待機を続ける（relay の再試行に委ねる）
            self.assertFalse(runner._active[delivery_id].is_terminal())
        finally:
            await self._stop_runner(runner)

    async def test_watchdog_skips_queued(self) -> None:
        """M3 回帰: キュー待ちの delivery は watchdog の対象外（deadline は
        実行開始から数える）。実行中だけが終端する。"""
        loop = asyncio.get_running_loop()
        pane = _StalledPane(probe_result=None)
        runner = self._runner(loop, pane)
        try:
            runner.start(pane, "1通目", DeliveryOrigin.BROADCAST, require_empty_input=False)
            await asyncio.sleep(0.1)   # 1 通目のループが評価で止まる
            runner.start(pane, "2通目", DeliveryOrigin.BROADCAST, require_empty_input=False)
            await asyncio.sleep(0.1)
            runner.watchdog(time.monotonic() + 60.0)
            running_snap = runner.deliveries.get(PaneID(1))
            self.assertIsNotNone(running_snap)
            self.assertEqual(running_snap.phase, DeliveryPhase.UNDELIVERED,
                             "実行中の delivery は watchdog で終端する")
            queued = [d for d in runner._active.values() if d.text == "2通目"]
            self.assertEqual(len(queued), 1)
            self.assertFalse(queued[0].is_terminal(),
                             "キュー待ちの delivery は watchdog で落とされない")
        finally:
            await self._stop_runner(runner)

    async def test_queued_delivery_does_not_publish(self) -> None:
        """M2 回帰: キュー待ちの delivery はペインのスナップショットを上書きしない。"""
        loop = asyncio.get_running_loop()
        pane = _StalledPane(probe_result=None)
        runner = self._runner(loop, pane)
        try:
            runner.start(pane, "1通目", DeliveryOrigin.BROADCAST, require_empty_input=False)
            await asyncio.sleep(0.1)
            runner.start(pane, "2通目", DeliveryOrigin.BROADCAST, require_empty_input=False)
            await asyncio.sleep(0.1)
            snap = runner.deliveries.get(PaneID(1))
            self.assertIsNotNone(snap)
            self.assertNotEqual(snap.id, [d.id for d in runner._active.values()
                                          if d.text == "2通目"][0],
                                "キュー待ちの delivery は publish しない")
        finally:
            await self._stop_runner(runner)

    async def test_run_loop_sets_baseline_before_first_injection(self) -> None:
        """runner が最初の注入直前の観測から baseline を採ること（出現検知の前提）。
        baseline がないと出現を検知できず、再注入を繰り返す。"""
        loop = asyncio.get_running_loop()
        probes = [
            DeliveryProbeResult(ok=True, input_present=True, input_empty=True,
                                input_has_needle=False, user_matches=0),
            DeliveryProbeResult(ok=True, input_present=True, input_empty=True,
                                input_has_needle=False, user_matches=1),
        ]
        pane = _RunnerPane(probe_results=probes)
        runner = self._runner(loop, pane)
        try:
            runner.start(pane, "x", DeliveryOrigin.BROADCAST, require_empty_input=False)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                snap = runner.deliveries.get(PaneID(1))
                if snap is not None and snap.phase == DeliveryPhase.AWAITING_REACTION:
                    break
                await asyncio.sleep(0.05)
            snap = runner.deliveries.get(PaneID(1))
            self.assertIsNotNone(snap)
            self.assertEqual(snap.phase, DeliveryPhase.AWAITING_REACTION,
                             "出現を検知して反応待ちに移る")
            self.assertEqual(snap.attempts, 1, "出現後は再注入しない")
        finally:
            await self._stop_runner(runner)

    async def test_cancel_does_not_stop_injected_delivery(self) -> None:
        """M5(a) 回帰: 書き込み済み（send-not-executed）の delivery は cancel しても
        止まらず、resubmit と未達通知に任せる。"""
        loop = asyncio.get_running_loop()
        ready_probe = DeliveryProbeResult(ok=True, input_present=True, input_empty=True,
                                          input_has_needle=False)
        pane = _RunnerPane(
            probe_result=ready_probe,
            inject_result=SendResult(ok=False, reason="send-not-executed"))
        runner = self._runner(loop, pane)
        try:
            delivery_id = runner.start(pane, "x", DeliveryOrigin.RELAY,
                                       require_empty_input=True)
            await asyncio.sleep(0.3)
            delivery = runner._active[delivery_id]
            self.assertIsNotNone(delivery.first_injection_result)
            runner.cancel(delivery_id)
            self.assertFalse(delivery.cancelled,
                             "書き込み済みの delivery は cancel で止まらない")
            self.assertFalse(delivery.is_terminal())
        finally:
            await self._stop_runner(runner)

    async def test_cancel_does_not_stop_unknown_result_delivery(self) -> None:
        """N3 回帰: evaluate-failed（タイムアウトを含む評価失敗）は書き込みまで至ったか
        不明 = 「結果不明」。cancel しても delivery を止めず、baseline で出現・反応を
        追跡し続ける（書き込まれていなければ出現タイムアウト後の再注入で救われる）。"""
        loop = asyncio.get_running_loop()
        ready_probe = DeliveryProbeResult(ok=True, input_present=True, input_empty=True)
        pane = _RunnerPane(
            probe_result=ready_probe,
            inject_result=SendResult(ok=False, reason="evaluate-failed"))
        runner = self._runner(loop, pane)
        try:
            delivery_id = runner.start(pane, "x", DeliveryOrigin.RELAY,
                                       require_empty_input=True)
            await asyncio.sleep(0.3)
            delivery = runner._active[delivery_id]
            self.assertIsNotNone(delivery.first_injection_result)
            runner.cancel(delivery_id)
            self.assertFalse(delivery.cancelled,
                             "結果不明（evaluate-failed）の delivery は cancel で止まらない")
            self.assertFalse(delivery.is_terminal())
        finally:
            await self._stop_runner(runner)

    async def test_probe_js_mismatch_ends_delivery_immediately(self) -> None:
        """M9 回帰: probe_delivery が JS 不整合（JSBundleError）を js-mismatch として
        返すとき、ランナー経由でも注入せず即時に jsMismatch 未達になること。"""
        loop = asyncio.get_running_loop()
        pane = _RunnerPane(probe_result=DeliveryProbeResult(ok=False, reason="js-mismatch"))
        runner = self._runner(loop, pane)
        try:
            runner.start(pane, "x", DeliveryOrigin.BROADCAST, require_empty_input=False)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                snap = runner.deliveries.get(PaneID(1))
                if snap is not None and not snap.phase.is_running:
                    break
                await asyncio.sleep(0.05)
            snap = runner.deliveries.get(PaneID(1))
            self.assertIsNotNone(snap)
            self.assertEqual(snap.phase, DeliveryPhase.UNDELIVERED)
            self.assertEqual(snap.issue, DeliveryIssue.JS_MISMATCH)
            self.assertEqual(snap.attempts, 0, "注入はしていない")
            self.assertEqual(pane.inject_calls, [])
        finally:
            await self._stop_runner(runner)

    async def test_cancel_publishes_clear(self) -> None:
        """N4 回帰: cancel() とキャンセル分岐で on_publish(pid, None) を呼び、UI 側の
        スナップショット表示がクリアされること（Swift 版と同じ挙動）。"""
        loop = asyncio.get_running_loop()
        draft_probe = DeliveryProbeResult(ok=True, input_present=True, input_empty=False)
        pane = _RunnerPane(probe_result=draft_probe)
        runner = self._runner(loop, pane)
        try:
            published: list[tuple] = []
            runner.on_publish = lambda pid, snap: published.append((pid, snap))
            delivery_id = runner.start(pane, "x", DeliveryOrigin.RELAY,
                                       require_empty_input=True)
            await asyncio.sleep(0.2)   # 下書き検知の観測を回す
            self.assertTrue(any(snap is not None for _, snap in published),
                            "実行中の delivery が publish されている")
            runner.cancel(delivery_id)
            await asyncio.sleep(0.2)   # キャンセル分岐（_run の cancelled 処理）を回す
            self.assertTrue(any(snap is None for _, snap in published),
                            "キャンセルで on_publish(pid, None) が呼ばれる")
            self.assertNotIn(PaneID(1), runner.deliveries)
        finally:
            await self._stop_runner(runner)

    async def test_no_injection_when_time_reserve_insufficient(self) -> None:
        """N5 回帰: deadline までの残り時間が注入 1 回分（injection_reserve_seconds）に
        足りないときは注入・再送を始めない（半端な注入のまま deadline を迎えない）。
        deadline で理由付き未達に終端する。"""
        loop = asyncio.get_running_loop()
        ready_probe = DeliveryProbeResult(ok=True, input_present=True, input_empty=True)

        async def slow_probe(_pane) -> None:
            await asyncio.sleep(0.55)   # 観測 1 回あたり 0.55 秒（deadline に食い込ませる）

        pane = _RunnerPane(probe_result=ready_probe)
        timing = DeliveryTiming(deadline=2.0, injection_reserve_seconds=1.5,
                                poll_interval=0.05, fast_poll_interval=0.05)
        runner = DeliveryRunner([pane], loop, probe=slow_probe, timing=timing)
        try:
            runner.start(pane, "x", DeliveryOrigin.BROADCAST, require_empty_input=False)
            await asyncio.sleep(2.9)   # deadline（2.0）+ probe 1 回分 + 終端処理
            self.assertEqual(pane.inject_calls, [],
                             "残り時間が注入に足りない間は注入しない")
            snap = runner.deliveries.get(PaneID(1))
            self.assertIsNotNone(snap)
            self.assertEqual(snap.phase, DeliveryPhase.UNDELIVERED, "deadline で理由付き未達")
            self.assertEqual(snap.attempts, 0)
        finally:
            await self._stop_runner(runner)

    async def test_on_first_injection_called_once(self) -> None:
        """N7 回帰: on_first_injection は最初の注入のときだけ呼ばれる（再注入で
        送信結果と statusMessage を書き戻さない）。"""
        loop = asyncio.get_running_loop()
        ready_probe = DeliveryProbeResult(ok=True, input_present=True, input_empty=True)
        pane = _RunnerPane(probe_result=ready_probe)   # 注入した文は会話に出ない
        timing = DeliveryTiming(appear_timeout=0.4, resubmit_after=10.0,
                                poll_interval=0.05, fast_poll_interval=0.05, deadline=10.0)
        runner = DeliveryRunner([pane], loop, probe=_noop_probe, timing=timing)
        calls: list[SendResult] = []
        runner.on_first_injection = lambda pid, result: calls.append(result)
        try:
            runner.start(pane, "x", DeliveryOrigin.BROADCAST, require_empty_input=False)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and len(pane.inject_calls) < 2:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.1)
            self.assertEqual(len(pane.inject_calls), 2,
                             "1 通目が出現しないので再注入される")
            self.assertEqual(len(calls), 1,
                             "on_first_injection は最初の注入のときだけ呼ばれる")
        finally:
            await self._stop_runner(runner)

    async def test_undelivered_text_cleared_on_success(self) -> None:
        """N8 回帰: 未達で記録した送信文は delivered 終端で消える（再送メニューと
        クリップボード退避が古い文を参照し続けない）。reported も run 終了時に掃除する。"""
        loop = asyncio.get_running_loop()
        pane = _RunnerPane(probe_result=None)   # probe 不調で待機 → watchdog で未達
        runner = self._runner(loop, pane)
        try:
            runner.start(pane, "届かない文", DeliveryOrigin.BROADCAST, require_empty_input=False)
            await asyncio.sleep(0.2)
            runner.watchdog(time.monotonic() + 60)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                snap = runner.deliveries.get(PaneID(1))
                if snap is not None and not snap.phase.is_running:
                    break
                await asyncio.sleep(0.05)
            snap = runner.deliveries.get(PaneID(1))
            self.assertEqual(snap.phase, DeliveryPhase.UNDELIVERED)
            self.assertEqual(runner._last_undelivered_text.get(PaneID(1)), "届かない文")
            self.assertIn(snap.id, runner._reported, "終端処理済み")
            # run の終了（finally の掃除）を待つ
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and runner._tasks:
                await asyncio.sleep(0.05)
            self.assertNotIn(snap.id, runner._reported,
                             "run 終了時に reported から掃除される")
            # 2 つ目: 同じ文を再送し、今度は出現・反応で delivered にする
            pane._probe_results = [
                DeliveryProbeResult(ok=True, input_present=True, input_empty=True),
                DeliveryProbeResult(ok=True, input_present=True, input_empty=True,
                                    assistant_count=1),
            ]
            pane._probe_result = None
            runner.resend(pane)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                snap = runner.deliveries.get(PaneID(1))
                if snap is not None and snap.phase == DeliveryPhase.DELIVERED:
                    break
                await asyncio.sleep(0.05)
            snap = runner.deliveries.get(PaneID(1))
            self.assertEqual(snap.phase, DeliveryPhase.DELIVERED)
            self.assertNotIn(PaneID(1), runner._last_undelivered_text,
                             "delivered 終端で前の未達文を掃除する")
        finally:
            await self._stop_runner(runner)

    async def test_awaiting_first_injection_returns_busy_when_queued(self) -> None:
        """M5 回帰: ペインの前の delivery が実行中のとき、relay の waiter はキュー待ちで
        最大 deadline 強止まらず、見送り（pane-queued、再試行対象・上限カウント対象外）
        として即解放される。N-1b: 実行待ちを「承認待ち」の文言と共用しない。"""
        loop = asyncio.get_running_loop()
        pane = _StalledPane(probe_result=None)
        runner = self._runner(loop, pane)
        try:
            runner.start(pane, "1通目", DeliveryOrigin.BROADCAST, require_empty_input=False)
            await asyncio.sleep(0.1)   # 1 通目のループが評価で止まる
            delivery_id, result = await asyncio.wait_for(
                runner.start_awaiting_first_injection(pane, "2通目", DeliveryOrigin.RELAY),
                timeout=5)
            self.assertFalse(result.ok)
            self.assertEqual(result.reason, "pane-queued",
                             "キュー待ちは見送り（再試行対象）として即解放される")
            self.assertEqual(result.failure_reason_jp, "他の送信の完了を待っています")
            self.assertNotIn(delivery_id, runner._active,
                             "見送った delivery は active にもキューにも残らない")
            queued = [d for d in runner._queued.get(PaneID(1), []) if d.id == delivery_id]
            self.assertEqual(queued, [])
        finally:
            await self._stop_runner(runner)


if __name__ == "__main__":
    unittest.main()
