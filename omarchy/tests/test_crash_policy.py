"""crash_policy（Web プロセス異常終了の再読込ポリシー）の単体テスト。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core.crash_policy import (CrashAction, CrashPolicy,
                                         MAX_DELAY_SECONDS, WINDOW_SECONDS)


class CrashPolicyTests(unittest.TestCase):
    def test_backoff_sequence(self) -> None:
        p = CrashPolicy()
        t0 = 1000.0
        delays = [p.record(t0 + i * 2).delay for i in range(5)]
        self.assertEqual(delays, [1.0, 2.0, 4.0, 8.0, 16.0])

    def test_delay_cap(self) -> None:
        p = CrashPolicy()
        t0 = 0.0
        # 窓外に離しながら 12 回クラッシュさせる（待ちの間は再読込が起きる想定）
        t = t0
        last = None
        for _ in range(12):
            d = p.record(t)
            if d.action is CrashAction.STOP:
                break
            last = d.delay
            t += WINDOW_SECONDS + 1   # 窓をまたぐ（窓内カウントは 1 に戻る）
        self.assertIsNotNone(last)
        self.assertLessEqual(last, MAX_DELAY_SECONDS)
        # 2^(n-1) が上限を超えた後は上限に張り付く
        self.assertEqual(last, MAX_DELAY_SECONDS)

    def test_sixth_crash_in_window_stops(self) -> None:
        p = CrashPolicy()
        t0 = 500.0
        actions = [p.record(t0 + i * 3).action for i in range(6)]
        self.assertEqual(actions[:5], [CrashAction.RELOAD] * 5)
        self.assertEqual(actions[5], CrashAction.STOP)

    def test_stop_decision_reports_window_and_total(self) -> None:
        p = CrashPolicy()
        t0 = 0.0
        for i in range(5):
            d = p.record(t0 + i)
            self.assertEqual(d.window_count, i + 1)
            self.assertEqual(d.total, i + 1)
        d = p.record(t0 + 5)
        self.assertEqual(d.action, CrashAction.STOP)
        self.assertEqual(d.window_count, 6)
        self.assertEqual(d.total, 6)
        self.assertEqual(d.delay, 0.0, "stop 時に delay は使わない")

    def test_window_reset_allows_reload_again(self) -> None:
        p = CrashPolicy()
        t0 = 0.0
        for i in range(5):
            self.assertEqual(p.record(t0 + i).action, CrashAction.RELOAD)
        # 60 秒より前の記録はすべて窓の外（スライディング窓）。
        # 十分離れれば窓内カウントは 1 に戻り、再読込が許される
        d = p.record(t0 + WINDOW_SECONDS * 3)
        self.assertEqual(d.action, CrashAction.RELOAD)
        self.assertEqual(d.window_count, 1)
        self.assertEqual(d.total, 6)

    def test_boundary_exactly_window_is_outside(self) -> None:
        p = CrashPolicy()
        p.record(0.0)
        # now - t == window_seconds は窓の外（< window_seconds だけを窓内とする）
        d = p.record(WINDOW_SECONDS)
        self.assertEqual(d.window_count, 1)

    def test_reset_clears_everything(self) -> None:
        p = CrashPolicy()
        for i in range(4):
            p.record(float(i))
        p.reset()
        d = p.record(100.0)
        self.assertEqual(d.action, CrashAction.RELOAD)
        self.assertEqual(d.delay, 1.0, "reset 後は最初の待ちに戻る")
        self.assertEqual(d.total, 1)
        self.assertEqual(d.window_count, 1)

    def test_manual_reload_semantics(self) -> None:
        # stop 後に手動再読込で reset → また通常運用に戻る
        p = CrashPolicy()
        for i in range(6):
            p.record(float(i))
        self.assertEqual(p.record(6.0).action, CrashAction.STOP)
        p.reset()
        self.assertEqual(p.record(100.0).action, CrashAction.RELOAD)

    def test_slow_crashes_keep_backoff_growing(self) -> None:
        # 窓が切れても累計でバックオフは進む（安定しない限り待ちが短く戻らない）
        p = CrashPolicy()
        t = 0.0
        delays = []
        for _ in range(3):
            d = p.record(t)
            delays.append(d.delay)
            t += WINDOW_SECONDS + 1
        self.assertEqual(delays, [1.0, 2.0, 4.0])

    def test_custom_limits(self) -> None:
        p = CrashPolicy(window_seconds=10.0, max_reloads_per_window=1,
                        base_delay=0.5, max_delay=2.0)
        self.assertEqual(p.record(0.0).delay, 0.5)
        self.assertEqual(p.record(1.0).action, CrashAction.STOP)
        # 窓外で再開後、累計 3 回目のバックオフは 0.5 * 2^2（上限 2.0）
        self.assertEqual(p.record(11.0).delay, 2.0)

    def test_huge_total_does_not_overflow(self) -> None:
        # 累計が巨大になっても指数をクランプするので OverflowError にならない
        p = CrashPolicy()
        t = 0.0
        d = None
        for _ in range(1500):
            d = p.record(t)
            t += WINDOW_SECONDS + 1
        self.assertIsNotNone(d)
        self.assertEqual(d.delay, MAX_DELAY_SECONDS)
        self.assertEqual(d.total, 1500)


if __name__ == "__main__":
    unittest.main()
