"""RelayGuard（転送の帳簿）のテスト。CoordinationController.swift の挙動を固定する。"""

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core.relay import (RELAY_MAX_DEFERRALS, RETRIABLE_RELAY_REASONS,
                                  RelayGuard)
from multimuse.panes import PaneID

P1, P2 = PaneID(1), PaneID(2)


class RelayGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.t0 = datetime(2026, 1, 1, 12, 0, 0)

    def test_spawn_allowed_once_per_generation(self) -> None:
        guard = RelayGuard()
        gen = self.t0
        self.assertTrue(guard.spawn_allowed(P2, gen, self.t0))
        self.assertFalse(guard.spawn_allowed(P2, gen, self.t0 + timedelta(seconds=1)),
                         "同一生成への二重 spawn を防ぐ")
        self.assertTrue(guard.spawn_allowed(P2, gen + timedelta(seconds=30),
                                            self.t0 + timedelta(seconds=31)),
                        "新しい生成では再度 spawn できる")

    def test_record_attempt_clears_started(self) -> None:
        guard = RelayGuard()
        guard.spawn_allowed(P2, self.t0, self.t0)
        guard.record_attempt(P2, self.t0 + timedelta(seconds=2))
        self.assertIn(P2, guard.last_relay_at)
        self.assertNotIn(P2, guard.started_at)

    def test_defer_sets_cooldown(self) -> None:
        guard = RelayGuard()
        gave_up = guard.defer(P2, P1, "下書き", False, None, self.t0)
        self.assertFalse(gave_up)
        self.assertTrue(guard.cooldown_active(P1, self.t0 + timedelta(seconds=7)))
        self.assertFalse(guard.cooldown_active(P1, self.t0 + timedelta(seconds=9)))

    def test_defer_gives_up_after_max_deferrals(self) -> None:
        guard = RelayGuard()
        generating = self.t0
        gave_up = False
        for _ in range(RELAY_MAX_DEFERRALS + 1):
            gave_up = guard.defer(P2, P1, "下書き", True, generating, self.t0)
        self.assertTrue(gave_up, "上限を超えたら断念")
        self.assertIn(P2, guard.last_relay_at)

    def test_defer_resets_count_on_new_generation(self) -> None:
        guard = RelayGuard()
        gen1 = self.t0
        gen2 = self.t0 + timedelta(minutes=5)
        for _ in range(RELAY_MAX_DEFERRALS):
            guard.defer(P2, P1, "下書き", True, gen1, self.t0)
        gave_up = guard.defer(P2, P1, "下書き", True, gen2, self.t0)
        self.assertFalse(gave_up, "新しい生成では回数をリセット")

    def test_backstop_due(self) -> None:
        guard = RelayGuard()
        generating = self.t0
        self.assertTrue(guard.backstop_due(P2, generating,
                                           self.t0 + timedelta(seconds=30)))
        self.assertFalse(guard.backstop_due(P2, generating,
                                            self.t0 + timedelta(seconds=90)),
                         "ウィンドウ（60 秒）を過ぎたら対象外")
        guard.record_attempt(P2, self.t0 + timedelta(seconds=10))
        self.assertFalse(guard.backstop_due(P2, generating,
                                            self.t0 + timedelta(seconds=20)),
                         "その生成以降に転送済みなら対象外")

    def test_retriable_reasons(self) -> None:
        self.assertIn("input-not-empty", RETRIABLE_RELAY_REASONS)
        self.assertIn("input-unknown", RETRIABLE_RELAY_REASONS)
        self.assertIn("host-unknown", RETRIABLE_RELAY_REASONS)
        self.assertIn("evaluate-failed", RETRIABLE_RELAY_REASONS)
        self.assertIn("cancelled", RETRIABLE_RELAY_REASONS)
        self.assertNotIn("not-muse-host", RETRIABLE_RELAY_REASONS,
                         "恒久的な拒否は再試行しない")
        self.assertNotIn("no-input", RETRIABLE_RELAY_REASONS)


if __name__ == "__main__":
    unittest.main()
