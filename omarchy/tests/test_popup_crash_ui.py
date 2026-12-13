"""window.py / popups.py のクラッシュ停止状態機械の統合テスト（gi 依存）。

gi / WebKitGTK の無い環境（macOS など）では丸ごとスキップになる。
Gtk の表示オブジェクトを作らずに検証できる範囲（ポップアップの STOP 継続・
複数ポップアップの非干渉・待機タイマー取消・STOP 時のデスクトップ通知・
OAuth 完了後の reload フォールバック）をカバーする。ペイン本体
（window.py の MainWindow）は GTK ウィンドウ全体の生成が必要なため対象外
（再読込ポリシーの純粋ロジックは test_crash_policy.py で検証済み）。
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

OMARCHY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(OMARCHY))

try:
    import gi
    gi.require_version("WebKit2", "4.1")
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, WebKit2  # noqa: F401
    from multimuse.core import crash_policy
    from multimuse.web import popups
    HAS_GI = True
except Exception:
    HAS_GI = False

SKIP_REASON = "gi / WebKitGTK が無い環境（macOS ではスキップ）"


class _FakeView:
    def __init__(self) -> None:
        self.reloads = 0
        self.uri = "https://muse.ai/chat"

    def reload(self) -> None:
        self.reloads += 1

    def get_uri(self) -> str:
        return self.uri

    def stop_loading(self) -> None:
        pass


class _FakeReporter:
    def __init__(self) -> None:
        self.terminated: list[tuple[int, str, int]] = []
        self.crash_loop_stopped: list[tuple[int, int]] = []

    def report_web_process_terminated(self, pane, reason, url, restarts,
                                      media_disabled_reason=None) -> None:
        self.terminated.append((pane, reason, restarts))

    def report_crash_loop_stopped(self, pane, url, restarts,
                                  media_disabled_reason=None) -> None:
        self.crash_loop_stopped.append((pane, restarts))


class _FakePane:
    media_disabled_reason = None

    def __init__(self) -> None:
        self.reloads = 0
        self.session = self

    @property
    def config(self) -> "_FakePane":
        return self

    @property
    def id(self) -> "_FakePaneID":
        return _FakePaneID()

    label = "ペイン1"

    def reload(self) -> None:
        self.reloads += 1


class _FakePaneID:
    value = 1


@unittest.skipUnless(HAS_GI, SKIP_REASON)
class PopupCrashStopTests(unittest.TestCase):
    """ポップアップのクラッシュ状態機械（STOP 継続・分離・タイマー取消・通知）。"""

    def setUp(self) -> None:
        self._popups: list = []
        self.pane = _FakePane()
        self.status: list[str] = []
        self.notified: list[str] = []
        self.reporter = _FakeReporter()
        self.manager = popups.PopupManager(
            self.pane, popups.xdg_open,
            on_crash_status=lambda message: self.status.append(message),
            on_manual_reload=lambda: None,
            reporter=self.reporter,
            on_crash_notify=lambda message: self.notified.append(message))

    def _make_popup(self) -> popups.PopupController:
        # Gtk.Window を作らないため __new__ で生成し、必要な属性だけ揃える
        popup = popups.PopupController.__new__(popups.PopupController)
        popup.pane = self.pane
        popup.view = _FakeView()
        popup.external_opener = popups.xdg_open
        popup.saw_auth_host = False
        popup.window = None
        popup._oauth_close_scheduled = False
        popup._manager = self.manager
        popup.crash_policy = crash_policy.CrashPolicy()
        popup.crash_loop_stopped = False
        popup.pending_reload_source = None
        self._popups.append(popup)
        return popup

    def tearDown(self) -> None:
        for popup in self._popups:
            popup.cancel_pending_reload()

    def test_stop_persists_and_later_events_do_nothing(self) -> None:
        popup = self._make_popup()
        # 60 秒窓内 6 回目で STOP（窓内 5 回まで再読込、6 回目で停止）
        for _ in range(6):
            self.manager.on_web_process_terminated(popup, "crashed")
        self.assertTrue(popup.crash_loop_stopped)
        self.assertIsNone(popup.pending_reload_source)
        self.assertEqual(len(self.reporter.crash_loop_stopped), 1)
        self.assertEqual(len(self.notified), 1, "STOP 時にデスクトップ通知を出す")
        reloads_at_stop = popup.view.reloads
        # 記録済みイベントを 60 秒窓の外へ進める（窓が空いても STOP は解除されない）
        popup.crash_policy._events = [t - 120.0 for t in popup.crash_policy._events]
        # 60 秒経過後の追加の終了イベントでも再開・二重報告・再読込しない（STOP 継続）
        self.manager.on_web_process_terminated(popup, "crashed")
        self.manager.on_web_process_terminated(popup, "crashed")
        self.assertTrue(popup.crash_loop_stopped)
        self.assertEqual(len(self.reporter.terminated), 6,
                         "停止済みポップアップでは追加報告しない")
        self.assertEqual(len(self.reporter.crash_loop_stopped), 1)
        self.assertEqual(len(self.notified), 1)
        self.assertEqual(popup.view.reloads, reloads_at_stop)

    def test_popups_do_not_share_crash_state(self) -> None:
        a = self._make_popup()
        b = self._make_popup()
        for _ in range(6):
            self.manager.on_web_process_terminated(a, "crashed")
        self.assertTrue(a.crash_loop_stopped)
        self.assertFalse(b.crash_loop_stopped, "他ポップアップの停止状態は共有しない")
        self.assertEqual(len(self.reporter.crash_loop_stopped), 1)
        # b はまだ自動再読込できる（待機タイマーが設定される）
        self.manager.on_web_process_terminated(b, "crashed")
        self.assertIsNotNone(b.pending_reload_source)

    def test_close_cancels_pending_reload_source(self) -> None:
        popup = self._make_popup()
        self.manager.on_web_process_terminated(popup, "crashed")   # RELOAD → タイマー
        source = popup.pending_reload_source
        self.assertIsNotNone(source)
        context = GLib.MainContext.default()
        self.assertIsNotNone(context.find_source_by_id(source))
        # 実際の × 閉じ経路（タイマー取消＋manager から除去）を検証する
        self.manager.popups.append(popup)
        popup._on_destroy()
        self.assertNotIn(popup, self.manager.popups)
        self.assertIsNone(popup.pending_reload_source)
        self.assertIsNone(context.find_source_by_id(source),
                          "待機タイマーがメインコンテキストから取り除かれる")

    def test_manual_reload_falls_back_to_pane_reload(self) -> None:
        # on_manual_reload コールバック無しでも pane.reload() する（OAuth フォールバック）
        manager = popups.PopupManager(self.pane, popups.xdg_open)
        manager.manual_reload_pane()
        self.assertEqual(self.pane.reloads, 1)

    def test_oauth_finish_without_manager_reloads_pane(self) -> None:
        popup = self._make_popup()
        popup._manager = None
        popup.saw_auth_host = True
        popup.view.uri = "https://muse.ai/chat"   # 認証ホスト → muse ホストへ戻る
        popup.handle_load_event(popup.view, WebKit2.LoadEvent.FINISHED)
        self.assertTrue(popup._oauth_close_scheduled)
        # 0.5 秒後の finish() をデフォルトコンテキストで実際に回す
        # （メインループは無いので非ブロッキングで回す）
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 3.0
        while self.pane.reloads == 0 and time.monotonic() < deadline:
            context.iteration(False)
            time.sleep(0.01)
        self.assertGreaterEqual(self.pane.reloads, 1,
                                "manager 無しでは pane.reload() にフォールバックする")


if __name__ == "__main__":
    unittest.main()
