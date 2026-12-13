"""crash_reports（異常レポートの保存・送信の実処理）の単体テスト。

送信経路はモック gh（引数と stdin を記録するスクリプト）で検証する。
実 Issue は作らない（gh の場所は MULTIMUSE_GH_BIN で差し替え）。
"""

import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

OMARCHY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(OMARCHY))

from multimuse import crash_reports as cmods
from multimuse.crash_reports import CrashReportManager
from multimuse.core import crash_report as cr

# 引数を MOCK_LOG へ、stdin を MOCK_LOG.stdin へ記録するモック gh
MOCK_GH_BODY = ('#!/bin/sh\n'
                'for arg in "$@"; do\n'
                '  printf \'%s\\n\' "$arg" >> "$MOCK_LOG"\n'
                'done\n'
                'cat >> "$MOCK_LOG.stdin"\n'
                'printf \'\\n---\\n\' >> "$MOCK_LOG"\n'
                'printf \'\\n---\\n\' >> "$MOCK_LOG.stdin"\n')
# 引数だけ記録して非 0 で終わるモック gh（送信失敗時の抑制解除を検証する）
MOCK_GH_FAIL_BODY = MOCK_GH_BODY.replace('printf \'\\n---\\n\' >> "$MOCK_LOG.stdin"\n',
                                         '') + 'exit 3\n'
# 引数だけ記録して長時間 sleep するモック gh（タイムアウトを検証する）
MOCK_GH_SLOW_BODY = MOCK_GH_BODY.replace('printf \'\\n---\\n\' >> "$MOCK_LOG.stdin"\n',
                                         '').replace('cat >> "$MOCK_LOG.stdin"\n',
                                                     'sleep 5\ncat >> "$MOCK_LOG.stdin"\n')


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    """送信はデーモンスレッドなので、条件が揃うまで短く待つ。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


class CrashReportsRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        # 送信デーモンスレッドが後始末と競合してもテストを落とさない
        # （ignore_cleanup_errors は Python 3.10+ のため使わない）
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.reports_dir = self.base / "crash-reports"
        self.mock_log = self.base / "gh-args.log"
        self.mock_gh = self.base / "mock-gh.sh"
        self.mock_gh.write_text(MOCK_GH_BODY)
        self.mock_gh.chmod(0o755)
        self._saved_env = {k: os.environ.get(k) for k in
                           ("MULTIMUSE_GH_BIN", "MULTIMUSE_CRASH_REPORT", "MOCK_LOG")}
        os.environ["MULTIMUSE_GH_BIN"] = str(self.mock_gh)
        os.environ["MOCK_LOG"] = str(self.mock_log)
        os.environ.pop("MULTIMUSE_CRASH_REPORT", None)

    def tearDown(self) -> None:
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        try:
            self.tmp.cleanup()
        except OSError:
            pass   # 送信デーモンスレッドとの競合は無視する

    def _manager(self, **kwargs) -> CrashReportManager:
        defaults = dict(reports_dir=self.reports_dir, app_version="test-1.0",
                        os_version="TestOS", engine_version="WebKitGTK 0.0",
                        home="/home/testuser")
        defaults.update(kwargs)
        return CrashReportManager(**defaults)

    def _gh_calls(self) -> list[list[str]]:
        """モック gh への呼び出しごとに引数のリストを返す（引数内の空白を壊さない）。"""
        if not self.mock_log.exists():
            return []
        text = self.mock_log.read_text(encoding="utf-8")
        blocks = text.split("---\n")
        return [block.splitlines() for block in blocks if block.strip()]

    def _gh_stdins(self) -> list[str]:
        """モック gh が受領した stdin 本文を呼び出しごとに返す。"""
        stdin_log = self.base / "gh-args.log.stdin"
        if not stdin_log.exists():
            return []
        blocks = stdin_log.read_text(encoding="utf-8").split("---\n")
        return [block for block in blocks if block.strip()]

    def _swap_gh(self, body: str) -> None:
        self.mock_gh.write_text(body)
        self.mock_gh.chmod(0o755)

    # ---- 保存と送信 ----

    def test_persist_and_send_via_mock_gh(self) -> None:
        manager = self._manager()
        manager.report_web_process_terminated(
            pane=1, reason="crashed",
            url="https://muse.ai/chat?token=SECRET")
        self.assertTrue(_wait_for(lambda: len(self._gh_calls()) == 1),
                        "モック gh が 1 回呼ばれること")
        md_files = sorted(self.reports_dir.glob("*.md"))
        json_files = [p for p in self.reports_dir.glob("*.json")
                      if p.name != cr.STATE_FILENAME]
        self.assertEqual(len(md_files), 1)
        self.assertEqual(len(json_files), 1)
        self.assertEqual(json_files[0].stem, md_files[0].stem, "ペアで保存する")
        mode = stat.S_IMODE(md_files[0].stat().st_mode)
        self.assertEqual(mode, 0o600, f".md は 0600（got {oct(mode)}）")
        dir_mode = stat.S_IMODE(self.reports_dir.stat().st_mode)
        self.assertEqual(dir_mode, 0o700, f"ディレクトリは 0700（got {oct(dir_mode)}）")
        # 本文にトークンは出ない（ホスト名のみ）
        text = md_files[0].read_text(encoding="utf-8")
        self.assertNotIn("SECRET", text)
        self.assertIn("muse.ai", text)
        # gh の引数（本文は stdin で渡す: --body-file -）
        args = self._gh_calls()[0]
        self.assertIn("issue", args)
        self.assertIn("create", args)
        self.assertIn(cr.ISSUE_REPO, args)
        self.assertIn("--body-file", args)
        self.assertEqual(args[args.index("--body-file") + 1], "-")
        stdin_text = self._gh_stdins()
        self.assertEqual(len(stdin_text), 1, "gh への stdin が 1 回渡ること")
        self.assertNotIn("SECRET", stdin_text[0])
        self.assertIn("muse.ai", stdin_text[0])
        title = args[args.index("--title") + 1]
        self.assertEqual(
            title, "[crash-report] Omarchy pane1 web-process-terminated (crashed)")
        # 最終送信時刻が状態ファイルに永続化されている
        state = json.loads((self.reports_dir / cr.STATE_FILENAME).read_text(
            encoding="utf-8"))
        self.assertIn(f"{cr.KIND_WEB_PROCESS}:pane1", state["last_sent"])

    def test_second_send_within_window_suppressed(self) -> None:
        manager = self._manager()
        manager.report_web_process_terminated(pane=1, reason="crashed")
        self.assertTrue(_wait_for(lambda: len(self._gh_calls()) == 1))
        manager.report_web_process_terminated(pane=1, reason="crashed")
        time.sleep(0.3)
        self.assertEqual(len(self._gh_calls()), 1, "10 分以内の同一異常は再送しない")
        # 保存自体は毎回行う（ローカル記録は抑制しない）
        self.assertGreaterEqual(len(list(self.reports_dir.glob("*.md"))), 2)

    def test_suppression_survives_restart(self) -> None:
        manager1 = self._manager()
        manager1.report_web_process_terminated(pane=2, reason="oom")
        self.assertTrue(_wait_for(lambda: len(self._gh_calls()) == 1))
        # 別インスタンス（= 再起動後）でも状態ファイルから抑制を読む
        manager2 = self._manager()
        manager2.report_web_process_terminated(pane=2, reason="oom")
        time.sleep(0.3)
        self.assertEqual(len(self._gh_calls()), 1,
                         "起動直後クラッシュの連投も防ぐ")

    def test_crash_loop_report_respects_suppression(self) -> None:
        # crash-loop-stopped は web-process-terminated と別キーなので初回は送り、
        # 2 回目（10 分以内の同一 kind + ペイン）は通常の抑制判定に従って送らない
        manager = self._manager()
        manager.report_web_process_terminated(pane=3, reason="crashed")
        self.assertTrue(_wait_for(lambda: len(self._gh_calls()) == 1))
        manager.report_crash_loop_stopped(pane=3, restarts=6)
        self.assertTrue(_wait_for(lambda: len(self._gh_calls()) == 2))
        title = self._gh_calls()[1][self._gh_calls()[1].index("--title") + 1]
        self.assertEqual(
            title,
            "[crash-report] Omarchy pane3 crash-loop-stopped (crash-loop-stopped)")
        md = sorted(self.reports_dir.glob("*crash-loop-stopped*.md"))[0]
        self.assertIn("再読込の累計: 6", md.read_text(encoding="utf-8"))
        manager.report_crash_loop_stopped(pane=3, restarts=6)
        time.sleep(0.3)
        self.assertEqual(len(self._gh_calls()), 2,
                         "同一 crash-loop レポートは 10 分抑制される")

    def test_uncaught_exception_saved_and_sent(self) -> None:
        manager = self._manager(home=str(Path.home()))
        # 例外メッセージは文字列連結で作り、format_tb が表示するソース行に
        # リテラルとして現れないようにする
        secret_message = "boom " + "secret-" + "message"
        try:
            raise ValueError(secret_message)
        except ValueError as exc:
            manager.report_uncaught_exception(exc_type=type(exc), exc_value=exc,
                                              exc_tb=exc.__traceback__)
        self.assertTrue(_wait_for(lambda: len(self._gh_calls()) == 1))
        title = self._gh_calls()[0][self._gh_calls()[0].index("--title") + 1]
        self.assertEqual(
            title, "[crash-report] Omarchy uncaught-exception (ValueError)")
        md = sorted(self.reports_dir.glob("*.md"))[0]
        text = md.read_text(encoding="utf-8")
        # 例外メッセージは含めない（会話内容・トークンを含みうるため）。
        # スタックフレーム（テスト関数名）は含める。
        self.assertNotIn(secret_message, text)
        self.assertNotIn(str(Path.home()), text, "ホームの絶対パスは ~ に置換される")
        self.assertIn("test_uncaught_exception_saved_and_sent", text)

    def test_gh_failure_releases_suppression(self) -> None:
        self._swap_gh(MOCK_GH_FAIL_BODY)
        manager = self._manager()
        manager.report_web_process_terminated(pane=5, reason="crashed")
        self.assertTrue(_wait_for(lambda: len(self._gh_calls()) == 1))
        self.assertTrue(_wait_for(lambda: len(self._gh_stdins()) == 1))
        # 非同期送信の完了（抑制のロールバック）を待つ
        time.sleep(0.3)
        state = json.loads((self.reports_dir / cr.STATE_FILENAME).read_text(
            encoding="utf-8"))
        self.assertNotIn(f"{cr.KIND_WEB_PROCESS}:pane5", state["last_sent"],
                         "gh の非 0 終了では抑制の記録を元に戻す")
        # 正常な gh に差し替えて再報告 → 再送できる
        self._swap_gh(MOCK_GH_BODY)
        manager.report_web_process_terminated(pane=5, reason="crashed")
        self.assertTrue(_wait_for(lambda: len(self._gh_calls()) == 2),
                        "送信失敗後に同じ異常を再送できること")

    def test_gh_timeout_releases_suppression(self) -> None:
        self._swap_gh(MOCK_GH_SLOW_BODY)
        manager = self._manager(send_timeout_seconds=0.2)
        manager.report_web_process_terminated(pane=6, reason="crashed")
        self.assertTrue(_wait_for(lambda: len(list(self.reports_dir.glob("*.md"))) == 1))
        # タイムアウト（0.2 秒）と送信スレッドの後始末を待つ
        time.sleep(1.0)
        state = json.loads((self.reports_dir / cr.STATE_FILENAME).read_text(
            encoding="utf-8"))
        self.assertNotIn(f"{cr.KIND_WEB_PROCESS}:pane6", state["last_sent"],
                         "タイムアウトでも抑制の記録を元に戻す")
        self._swap_gh(MOCK_GH_BODY)
        manager.report_web_process_terminated(pane=6, reason="crashed")
        self.assertTrue(_wait_for(lambda: len(self._gh_calls()) == 1),
                        "タイムアウト後に同じ異常を再送できること")

    def test_disabled_env_saves_nothing(self) -> None:
        os.environ["MULTIMUSE_CRASH_REPORT"] = "off"
        manager = self._manager()
        self.assertFalse(manager.enabled)
        manager.report_web_process_terminated(pane=1, reason="crashed")
        manager.report_uncaught_exception(exc_type=ValueError, exc_value=None)
        time.sleep(0.3)
        self.assertFalse(self.reports_dir.exists(), "保存もしない")
        self.assertEqual(self._gh_calls(), [])

    def test_disabled_env_ensure_dirs_skips_crash_reports_dir(self) -> None:
        # MULTIMUSE_CRASH_REPORT=off では ensure_dirs も crash-reports を作らない
        from multimuse.paths import AppPaths, ensure_dirs
        os.environ["MULTIMUSE_CRASH_REPORT"] = "off"
        try:
            paths = AppPaths(data=self.base / "d", cache=self.base / "c",
                             config=self.base / "cfg", state=self.base / "st",
                             downloads=self.base / "dl", profile="default",
                             test_override=True)
            ensure_dirs(paths)
            self.assertTrue(paths.state.exists())
            self.assertFalse(paths.crash_reports_dir.exists(),
                             "無効化時は crash-reports ディレクトリを作らない")
        finally:
            os.environ.pop("MULTIMUSE_CRASH_REPORT", None)

    def test_missing_gh_falls_back_to_local(self) -> None:
        os.environ["MULTIMUSE_GH_BIN"] = str(self.base / "gh-does-not-exist")
        messages: list[tuple[str, str]] = []
        manager = self._manager(notify=lambda t, b: messages.append((t, b)))
        manager.report_web_process_terminated(pane=4, reason="crashed")
        self.assertTrue(_wait_for(
            lambda: len(list(self.reports_dir.glob("*.md"))) == 1))
        self.assertEqual(self._gh_calls(), [], "gh 不在では送信しない")
        self.assertTrue(_wait_for(lambda: len(messages) == 1))
        self.assertIn("ローカルに保存", messages[0][1])

    def test_persist_refuses_symlinked_dir(self) -> None:
        # 保存先がシンボリックリンクなら書かない（リンク先の上書き防止）
        outside = self.base / "outside"
        outside.mkdir()
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self.reports_dir.rmdir()
        self.reports_dir.symlink_to(outside)
        manager = self._manager()
        manager.report_web_process_terminated(pane=7, reason="crashed")
        self.assertEqual(list(outside.glob("*.md")), [],
                         "シンボリックリンク先には書かない")
        self.assertEqual(list(self.reports_dir.glob("*.md")), [])

    def test_prune_keeps_20_pairs(self) -> None:
        manager = self._manager()
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        # 古いレポートを 25 ペア作る（名前順 = 時刻順になるよう日時を固定）
        old_stems = [f"crash-20260101-0000{i:02d}-000-web-process-terminated-pane1"
                     for i in range(25)]
        for stem in old_stems:
            (self.reports_dir / (stem + ".md")).write_text("old", encoding="utf-8")
            (self.reports_dir / (stem + ".json")).write_text("{}", encoding="utf-8")
        manager.report_web_process_terminated(pane=1, reason="crashed")
        self.assertTrue(_wait_for(
            lambda: len(list(self.reports_dir.glob("*.md"))) == 20),
            "直近 20 ペアだけ残す")
        jsons = [p for p in self.reports_dir.glob("*.json")
                 if p.name != cr.STATE_FILENAME]
        self.assertEqual(len(jsons), 20, ".md と .json のペアで削除する")
        # 残りは「古い 25 件のうち新しい 19 件 + 今回のレポート」の厳密な集合
        # （26 件 > keep 20 件なので古い 6 件を削除する）
        remaining = {p.stem for p in self.reports_dir.glob("*.md")}
        new_stem = max(remaining - set(old_stems), key=lambda s: s)
        self.assertEqual(remaining, set(old_stems[6:]) | {new_stem})


class InstallExcepthookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.reports_dir = self.base / "crash-reports"
        self._saved_sys_hook = sys.excepthook
        self._saved_thread_hook = threading.excepthook
        self._saved_env = {k: os.environ.get(k) for k in
                           ("MULTIMUSE_GH_BIN", "MULTIMUSE_CRASH_REPORT")}
        # 送信先だけ無効化する（存在しない gh → 同期送信は即座に失敗し、
        # ローカル保存だけが残る）。MULTIMUSE_CRASH_REPORT=off にすると
        # 保存自体が行われず保存・非保存を検証できないため設定しない。
        os.environ["MULTIMUSE_GH_BIN"] = str(self.base / "gh-does-not-exist")
        os.environ.pop("MULTIMUSE_CRASH_REPORT", None)

    def tearDown(self) -> None:
        sys.excepthook = self._saved_sys_hook
        threading.excepthook = self._saved_thread_hook
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        try:
            self.tmp.cleanup()
        except OSError:
            pass

    def _manager(self) -> CrashReportManager:
        return CrashReportManager(reports_dir=self.reports_dir,
                                  app_version="test-1.0", home="/home/testuser")

    def test_chains_previous_hook_and_skips_keyboardinterrupt(self) -> None:
        calls: list[str] = []

        def prev_hook(exc_type, exc_value, exc_tb) -> None:
            calls.append(exc_type.__name__)

        sys.excepthook = prev_hook
        manager = self._manager()
        cmods.install_excepthooks(manager)
        hook = sys.excepthook
        self.assertIsNot(hook, prev_hook)

        try:
            raise ValueError("boom")
        except ValueError as exc:
            hook(type(exc), exc, exc.__traceback__)
        self.assertEqual(calls, ["ValueError"], "既存ハンドラへ連鎖する")
        # ValueError はローカル保存される（送信は存在しない gh で失敗するが保存は残る）
        md_files = list(self.reports_dir.glob("*.md"))
        self.assertEqual(len(md_files), 1, "ValueError のレポートが 1 件保存される")

        # KeyboardInterrupt / SystemExit は報告せず既存ハンドラへだけ連鎖する
        # （既存ハンドラは呼ばれるので prev_hook の記録には残る）
        hook(KeyboardInterrupt, KeyboardInterrupt(), None)
        hook(SystemExit, SystemExit(), None)
        self.assertEqual(calls, ["ValueError", "KeyboardInterrupt", "SystemExit"])
        self.assertEqual(len(list(self.reports_dir.glob("*.md"))), 1,
                         "KeyboardInterrupt / SystemExit は保存しない")

        # 二重登録はしない（連鎖が自分自身になって無限再帰するのを防ぐ）
        cmods.install_excepthooks(manager)
        self.assertIs(sys.excepthook, hook)

    def test_thread_hook_chains_and_skips_keyboardinterrupt(self) -> None:
        calls: list[object] = []

        def prev_thread_hook(args) -> None:
            calls.append(args.exc_type)

        threading.excepthook = prev_thread_hook
        manager = self._manager()
        cmods.install_excepthooks(manager)
        thread_hook = threading.excepthook
        self.assertIsNot(thread_hook, prev_thread_hook)

        class _Args:
            def __init__(self, exc_type):
                self.exc_type = exc_type
                self.exc_value = None
                self.exc_tb = None
                self.thread = None

        thread_hook(_Args(ValueError))
        thread_hook(_Args(KeyboardInterrupt))
        self.assertEqual(calls, [ValueError, KeyboardInterrupt],
                         "既存スレッドフックへ連鎖し（KeyboardInterrupt も連鎖だけ）、"
                         "異常レポートとしては記録しない")
        # ValueError のみ保存される（KeyboardInterrupt は保存しない）
        self.assertEqual(len(list(self.reports_dir.glob("*.md"))), 1)

        cmods.install_excepthooks(manager)
        self.assertIs(threading.excepthook, thread_hook, "二重登録しない")


class SyncFailCooldownTests(unittest.TestCase):
    """同期送信（未捕捉例外）が失敗したあとの SYNC_FAIL_COOLDOWN_SECONDS の検証。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.reports_dir = self.base / "crash-reports"
        self.mock_log = self.base / "gh-args.log"
        self.mock_gh = self.base / "mock-gh.sh"
        self.mock_gh.write_text(MOCK_GH_FAIL_BODY)
        self.mock_gh.chmod(0o755)
        self._saved_env = {k: os.environ.get(k) for k in
                           ("MULTIMUSE_GH_BIN", "MULTIMUSE_CRASH_REPORT", "MOCK_LOG")}
        os.environ["MULTIMUSE_GH_BIN"] = str(self.mock_gh)
        os.environ["MOCK_LOG"] = str(self.mock_log)
        os.environ.pop("MULTIMUSE_CRASH_REPORT", None)

    def tearDown(self) -> None:
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        try:
            self.tmp.cleanup()
        except OSError:
            pass

    def _manager(self) -> CrashReportManager:
        return CrashReportManager(reports_dir=self.reports_dir,
                                  app_version="test-1.0", home="/home/testuser")

    def _gh_calls(self) -> list[list[str]]:
        """モック gh への呼び出しごとに引数のリストを返す。"""
        if not self.mock_log.exists():
            return []
        text = self.mock_log.read_text(encoding="utf-8")
        blocks = text.split("---\n")
        return [block.splitlines() for block in blocks if block.strip()]

    def _raise_and_report(self, manager: CrashReportManager) -> None:
        try:
            raise ValueError("cooldown-probe")
        except ValueError as exc:
            manager.report_uncaught_exception(exc_type=type(exc), exc_value=exc,
                                              exc_tb=exc.__traceback__)

    def test_cooldown_skips_sync_send_but_keeps_saving(self) -> None:
        manager = self._manager()
        self._raise_and_report(manager)
        self.assertEqual(len(self._gh_calls()), 1,
                         "1 回目は同期送信する（モック gh が失敗させる）")
        self.assertEqual(len(list(self.reports_dir.glob("*.md"))), 1)
        # 冷却期間中は同期送信しない（GTK コールバックの例外連鎖で UI が
        # SEND_TIMEOUT_SECONDS ずつフリーズするのを防ぐ）。保存自体は毎回行う。
        self._raise_and_report(manager)
        self._raise_and_report(manager)
        self.assertEqual(len(self._gh_calls()), 1,
                         "SYNC_FAIL_COOLDOWN_SECONDS 内の同期送信はスキップする")
        self.assertEqual(len(list(self.reports_dir.glob("*.md"))), 3,
                         "冷却中もローカル保存は行う")
        # 2 回目以降は送信していないので、1 回目の失敗でロールバック済みのまま
        state = json.loads((self.reports_dir / cr.STATE_FILENAME).read_text(
            encoding="utf-8"))
        self.assertNotIn(f"{cr.KIND_UNCAUGHT}:pane0", state.get("last_sent", {}))

    def test_cooldown_expiry_resumes_sync_send(self) -> None:
        manager = self._manager()
        self._raise_and_report(manager)
        self.assertEqual(len(self._gh_calls()), 1)
        # 冷却時間を 0 に短縮して「時間経過後」を再現する（time はモックしない）
        original = cmods.SYNC_FAIL_COOLDOWN_SECONDS
        cmods.SYNC_FAIL_COOLDOWN_SECONDS = 0.0
        try:
            self._raise_and_report(manager)
        finally:
            cmods.SYNC_FAIL_COOLDOWN_SECONDS = original
        self.assertEqual(len(self._gh_calls()), 2,
                         "冷却期間の経過後は同期送信を再開する")


if __name__ == "__main__":
    unittest.main()
