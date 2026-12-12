"""NudgeSchedulerTests.swift の全件移植。"""

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core.nudge import (NudgeConfig, NudgeScheduler, NudgeTickOutcome)
from multimuse.core.state import PaneState


class NudgeSchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.t0 = datetime(2026, 1, 1, 12, 0, 0)

    def test_first_tick_sends_immediately(self) -> None:
        s = NudgeScheduler(config=NudgeConfig(5, 3, 0))
        self.assertEqual(s.tick(self.t0, PaneState.IDLE), NudgeTickOutcome.SENT)
        self.assertEqual(s.sent_count, 1)
        self.assertEqual(s.remaining, 2)

    def test_interval_spacing(self) -> None:
        s = NudgeScheduler(config=NudgeConfig(5, 3, 0))
        self.assertEqual(s.tick(self.t0, PaneState.IDLE), NudgeTickOutcome.SENT)
        self.assertEqual(s.tick(self.t0 + timedelta(seconds=60), PaneState.IDLE),
                         NudgeTickOutcome.NO_ACTION)
        self.assertEqual(s.tick(self.t0 + timedelta(seconds=299), PaneState.IDLE),
                         NudgeTickOutcome.NO_ACTION)
        self.assertEqual(s.tick(self.t0 + timedelta(seconds=300), PaneState.IDLE),
                         NudgeTickOutcome.SENT)
        self.assertEqual(s.sent_count, 2)

    def test_cap_stops(self) -> None:
        s = NudgeScheduler(config=NudgeConfig(1, 2, 0))
        self.assertEqual(s.tick(self.t0, PaneState.IDLE), NudgeTickOutcome.SENT)
        outcome = s.tick(self.t0 + timedelta(seconds=61), PaneState.IDLE)
        self.assertTrue(outcome == NudgeTickOutcome.SENT or s.stopped)
        # 上限到達後は送らない
        outcome = s.tick(self.t0 + timedelta(seconds=200), PaneState.IDLE)
        self.assertIn(outcome, (NudgeTickOutcome.NO_ACTION, NudgeTickOutcome.STOPPED),
                      "上限後は送信しない")
        self.assertTrue(s.finished)
        self.assertEqual(s.sent_count, 2)

    def test_stops_on_generating(self) -> None:
        s = NudgeScheduler(config=NudgeConfig(5, 5, 0))
        self.assertEqual(s.tick(self.t0, PaneState.IDLE), NudgeTickOutcome.SENT)
        outcome = s.tick(self.t0 + timedelta(seconds=10), PaneState.GENERATING)
        self.assertEqual(outcome, NudgeTickOutcome.STOPPED)
        self.assertIn("生成", s.stop_reason or "")
        self.assertTrue(s.finished)
        # 停止後は再開しない
        self.assertEqual(s.tick(self.t0 + timedelta(seconds=600), PaneState.IDLE),
                         NudgeTickOutcome.NO_ACTION)

    def test_stops_on_approval_and_logout(self) -> None:
        s = NudgeScheduler(config=NudgeConfig(5, 5, 0))
        self.assertEqual(s.tick(self.t0, PaneState.APPROVAL_WAITING),
                         NudgeTickOutcome.STOPPED)
        s2 = NudgeScheduler(config=NudgeConfig(5, 5, 0))
        self.assertEqual(s2.tick(self.t0, PaneState.LOGGED_OUT),
                         NudgeTickOutcome.STOPPED)

    def test_unknown_state_does_not_send_until_probed(self) -> None:
        s = NudgeScheduler(config=NudgeConfig(1, 3, 0))
        self.assertEqual(s.tick(self.t0, PaneState.UNKNOWN), NudgeTickOutcome.NO_ACTION,
                         "未プローブ（unknown）のうちには送らない")
        self.assertEqual(s.sent_count, 0)
        # 実状態（idle）が観測されてから送る
        self.assertEqual(s.tick(self.t0 + timedelta(seconds=100), PaneState.IDLE),
                         NudgeTickOutcome.SENT)
        self.assertEqual(s.sent_count, 1)

    def test_unknown_grace_period_stops(self) -> None:
        s = NudgeScheduler(config=NudgeConfig(1, 3, 0))
        self.assertEqual(s.tick(self.t0, PaneState.UNKNOWN), NudgeTickOutcome.NO_ACTION)
        self.assertEqual(s.tick(self.t0 + timedelta(seconds=59), PaneState.UNKNOWN),
                         NudgeTickOutcome.NO_ACTION)
        outcome = s.tick(self.t0 + timedelta(seconds=60), PaneState.UNKNOWN)
        self.assertEqual(outcome, NudgeTickOutcome.STOPPED)
        self.assertIn("判定できない", s.stop_reason or "")
        self.assertTrue(s.finished)

    def test_remaining_never_negative(self) -> None:
        s = NudgeScheduler(config=NudgeConfig(1, 1, 0))
        s.tick(self.t0, PaneState.IDLE)
        self.assertEqual(s.remaining, 0)

    def test_config_clamping(self) -> None:
        c = NudgeConfig(0, 0, 0)
        self.assertEqual(c.effective_interval, 60)
        self.assertEqual(c.effective_max_count, 1)


if __name__ == "__main__":
    unittest.main()
