"""レビュー指摘の修正に対する回帰テスト。

gi（WebKit2 4.1）が要るもの（coordinator / downloads）は import できない環境では skip する。
EVO（verify.sh）では全件実行される。
"""

import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

OMARCHY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(OMARCHY))

from multimuse.core import link_policy
from multimuse.core.history import HistoryRecord, HistoryStore
from multimuse.core.state import PaneState, ProbeSignals
from multimuse.core.tasks import PaneTaskStatus, TaskStore, display_signature, update_entry
from multimuse.panes import PANE_CONFIGS, PaneID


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


def _stores(base: Path):
    from multimuse.paths import AppPaths
    from multimuse.stores import AppStores
    return AppStores(AppPaths(
        data=base / "data", cache=base / "cache", config=base / "config",
        state=base / "state", downloads=base / "downloads", profile="default",
        test_override=True))


class _TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="mm-fix-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()


# ---- #1 ランチャー / インストール ----

class InstallLauncherTests(_TmpCase):
    def test_installed_launcher_runs_outside_repo(self) -> None:
        root = self.base / "install"
        env = dict(os.environ, MULTIMUSE_INSTALL_ROOT=str(root))
        subprocess.run(["bash", str(OMARCHY / "packaging" / "install-local.sh")],
                       env=env, check=True, capture_output=True)
        launcher = root / "bin" / "multimuse"
        self.assertNotIn("@MULTIMUSE_INSTALLED_HOME@", launcher.read_text(encoding="utf-8"))
        run_env = {k: v for k, v in os.environ.items()
                   if k not in ("PYTHONPATH", "MULTIMUSE_HOME", "MULTIMUSE_INSTALL_ROOT")}
        out = subprocess.run([str(launcher), "--version"], cwd="/", env=run_env,
                             check=True, capture_output=True, text=True).stdout
        self.assertIn(f"({root / 'share' / 'multimuse-app' / 'multimuse'})", out)

    def test_install_dir_is_not_session_dir(self) -> None:
        """$XDG_DATA_HOME/multimuse はセッションの置き場。インストール先と分ける。"""
        text = (OMARCHY / "packaging" / "install-local.sh").read_text(encoding="utf-8")
        self.assertIn("multimuse-app", text)
        self.assertNotIn('share}/multimuse"', text)

    def test_pkgbuild_single_copy_and_embeds_path(self) -> None:
        text = (OMARCHY / "packaging" / "PKGBUILD").read_text(encoding="utf-8")
        self.assertIn("@MULTIMUSE_INSTALLED_HOME@", text)
        self.assertNotIn(".tar.gz", text)
        self.assertEqual(text.count("cp -a"), 1, "multimuse/ を 1 回だけコピーする")


# ---- #6 / #9 静的検査 ----

class KeyboardAndClipboardStaticTests(unittest.TestCase):
    def setUp(self) -> None:
        self.window = (OMARCHY / "multimuse" / "ui" / "window.py").read_text(encoding="utf-8")

    def test_no_global_ctrl_enter_or_plain_ctrl_letters(self) -> None:
        self.assertNotIn('"<control>Return"', self.window)
        for key in ("H", "O", "B"):
            self.assertNotIn(f'"<control>{key}"', self.window)
            self.assertIn(f'"<control><shift>{key}"', self.window)

    def test_readme_keys_match(self) -> None:
        readme = (OMARCHY / "README.md").read_text(encoding="utf-8")
        for key in ("Ctrl+Shift+H", "Ctrl+Shift+O", "Ctrl+Shift+B"):
            self.assertIn(key, readme)
        for bad in ("目录", "上游", "隔离", "test_static.py"):
            self.assertNotIn(bad, readme)

    def test_wl_copy_text_not_in_argv(self) -> None:
        self.assertNotIn('"wl-copy", text', self.window)
        self.assertIn("STDIN_PIPE", self.window)


# ---- P3: 権限は https の muse ペイン本体のみ ----

class MediaPermissionTests(unittest.TestCase):
    def test_https_muse_pane_body_only(self) -> None:
        allowed = link_policy.media_permission_allowed
        self.assertTrue(allowed("https://muse.ai/chat", True))
        self.assertTrue(allowed("https://app.muse.ai/x", True))
        self.assertFalse(allowed("http://muse.ai/chat", True))
        self.assertFalse(allowed("https://muse.ai/chat", False))
        self.assertFalse(allowed("https://evilmuse.ai/", True))
        self.assertFalse(allowed("", True))
        self.assertFalse(allowed(None, True))

    def test_injection_page_check_is_https_only(self) -> None:
        # 注入先判定も権限判定と同じく https の muse.ai に限る（N4）
        check = link_policy.classify_muse_page
        muse = link_policy.MusePageCheck
        self.assertEqual(check("https://muse.ai/mock-standard"), muse.MUSE)
        self.assertEqual(check("https://app.muse.ai/chat"), muse.MUSE)
        self.assertEqual(check("http://muse.ai/chat"), muse.NOT_MUSE)
        self.assertEqual(check("about:blank"), muse.UNKNOWN)
        self.assertTrue(link_policy.is_secure_muse_url("https://muse.ai/"))
        self.assertFalse(link_policy.is_secure_muse_url("http://muse.ai/"))
        self.assertFalse(link_policy.is_secure_muse_url("muse.ai"))


# ---- #11 表示キャッシュ用の指紋 ----

class DisplaySignatureTests(unittest.TestCase):
    def test_history_revision_changes_on_append(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mm-hist-") as tmp:
            store = HistoryStore(Path(tmp) / "h.jsonl")
            before = store.revision
            store.append(HistoryRecord.make_nudge(PaneID(1), "x"))
            self.assertNotEqual(store.revision, before)

    def test_task_signature_changes_only_on_visible_change(self) -> None:
        store = TaskStore()
        record = store.begin("質問", [PaneID(1), PaneID(2)])
        sig1 = display_signature(store.records)
        self.assertEqual(sig1, display_signature(store.records))
        update_entry(record, PaneID(1), PaneTaskStatus.DONE, "回答", datetime.now())
        self.assertNotEqual(sig1, display_signature(store.records))


# ---- P3: プリセット編集のキャンセル ----

class PresetWorkingCopyTests(_TmpCase):
    def test_cancel_leaves_store_untouched(self) -> None:
        from multimuse.stores import PresetStore
        stores = _stores(self.base)
        original = [p.text for p in stores.presets.presets]
        working = PresetStore.detached_copy(stores.presets)
        working.presets[0].text = "編集中"
        working.add()
        self.assertEqual([p.text for p in stores.presets.presets], original)

    def test_save_applies_working_copy(self) -> None:
        from multimuse.stores import PresetStore
        stores = _stores(self.base)
        working = PresetStore.detached_copy(stores.presets)
        working.presets[0].text = "保存する文言"
        stores.presets.replace_all(working.presets)
        self.assertEqual(stores.presets.presets[0].text, "保存する文言")
        working.presets[0].text = "後から変えても"
        self.assertEqual(stores.presets.presets[0].text, "保存する文言")


# ---- #8 JS 不整合で落ちない ----

class JSBundleMismatchTests(_TmpCase):
    def test_missing_manifest_does_not_raise(self) -> None:
        from multimuse.web.jsbridge import JSBundle, JSBundleError
        bundle = JSBundle(self.base / "no-js")
        self.assertFalse(bundle.ok)
        with self.assertRaises(JSBundleError):
            bundle.get("probe.js")

    def test_js_mismatch_reason_has_japanese(self) -> None:
        from multimuse.core.send_result import SendResult
        result = SendResult(ok=False, reason="js-mismatch")
        self.assertIn("JS 不整合", result.failure_reason_jp)


# ---- #5 セルフテストの判定 ----

class SelftestVerdictTests(unittest.TestCase):
    def test_js_selftest_requires_completion_and_count(self) -> None:
        from multimuse.selftest.js_mock import EXPECTED_CHECKS, _Checks
        checks = _Checks()
        for i in range(EXPECTED_CHECKS - 1):
            checks.passed += 1
        checks.completed = True
        self.assertFalse(checks.verdict(EXPECTED_CHECKS), "件数不足は FAIL")
        checks.passed += 1
        self.assertTrue(checks.verdict(EXPECTED_CHECKS))
        checks.error = "boom"
        self.assertFalse(checks.verdict(EXPECTED_CHECKS), "例外は FAIL")
        checks.error = None
        checks.completed = False
        self.assertFalse(checks.verdict(EXPECTED_CHECKS), "途中終了は FAIL")

    def test_js_selftest_expected_count_matches_source(self) -> None:
        from multimuse.selftest import js_mock
        source = Path(js_mock.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count("checks.check("), js_mock.EXPECTED_CHECKS)

    def test_isolation_expected_keys(self) -> None:
        from multimuse.selftest.isolation import EXPECTED_RESULT_KEYS
        self.assertEqual(len(EXPECTED_RESULT_KEYS["write"]), 12)
        self.assertEqual(len(EXPECTED_RESULT_KEYS["read"]), 13)


# ---- coordinator（gi 必須）----

class _FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, title: str, body: str, urgency: str = "normal") -> None:
        self.sent.append((title, body))


class _FakePane:
    """Coordinator が触る属性だけを持つ PaneController の代役。"""

    def __init__(self, config, signal_plan=None, inject_result=None):
        from multimuse.core.nudge import NudgeConfig, NudgeScheduler
        self.config = config
        self.state = PaneState.UNKNOWN
        self.status_message = None
        self.pending_attention = False
        self.pending_generation_complete = False
        self.auto_relay_enabled = False
        self.nudge_active = False
        self.nudge = NudgeScheduler(config=NudgeConfig(5, 3, 0))
        self.last_generating_at = None
        self.idle_since = None
        self.last_activity_at = datetime.now()
        self.unavailable = False
        self._probe_seq = 0
        self.applied_probe_seq = 0
        self.signal_plan = list(signal_plan or [])   # [(delay, ProbeSignals)]
        self.inject_result = inject_result
        self.inject_calls: list[tuple[str, bool]] = []
        self.extraction = None        # extract_latest_response が返す ExtractionResult
        self.on_extract = None        # 抽出時に呼ぶフック（呼び出し順の検査用）

    async def extract_latest_response(self):
        if self.on_extract is not None:
            self.on_extract(self)
        await asyncio.sleep(0)
        return self.extraction

    def next_probe_seq(self) -> int:
        self._probe_seq += 1
        return self._probe_seq

    async def probe_signals(self):
        delay, signals = self.signal_plan.pop(0)
        await asyncio.sleep(delay)
        return signals

    async def inject_text(self, text, require_empty_input=False):
        self.inject_calls.append((text, require_empty_input))
        return self.inject_result


IDLE_SIGNALS = ProbeSignals(chat_input_present=True, send_button=True)
GENERATING_SIGNALS = ProbeSignals(stop_button=True, chat_input_present=True)


@unittest.skipUnless(GI, "gi / WebKit2 4.1 が無い環境")
class CoordinatorTests(_TmpCase):
    def setUp(self) -> None:
        super().setUp()
        from multimuse.coordinator import Coordinator
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        self.stores = _stores(self.base)
        self.notifier = _FakeNotifier()
        self.make = lambda panes: Coordinator(panes, self.stores, self.notifier, self.loop)

    def test_tick_exception_keeps_timer_alive(self) -> None:
        coordinator = self.make([])

        def boom(now):
            raise RuntimeError("tick failure")

        coordinator.tasks.apply_timeouts = boom
        self.assertTrue(coordinator._on_tick())
        self.assertTrue(coordinator._on_tick())
        self.assertEqual(coordinator._tick_errors, 2)

    def test_concurrent_probes_notify_once(self) -> None:
        pane = _FakePane(PANE_CONFIGS[1],
                         signal_plan=[(0, IDLE_SIGNALS), (0, IDLE_SIGNALS)])
        pane.state = PaneState.GENERATING
        coordinator = self.make([pane])
        self._run_two_probes(coordinator, pane)
        self.assertEqual(pane.state, PaneState.IDLE)
        self.assertEqual(len(self.notifier.sent), 1, self.notifier.sent)
        # 状態変化の履歴も 1 件だけ（このテストでは他の履歴は発生しない）
        self.assertEqual(len(self.stores.history.records), 1)

    def test_stale_probe_does_not_overwrite_newer(self) -> None:
        # 1 本目（遅い）が generating、2 本目（速い）が idle。最終状態は新しい方の idle。
        pane = _FakePane(PANE_CONFIGS[1],
                         signal_plan=[(0.05, GENERATING_SIGNALS), (0, IDLE_SIGNALS)])
        pane.state = PaneState.IDLE
        coordinator = self.make([pane])
        self._run_two_probes(coordinator, pane)
        self.assertEqual(pane.state, PaneState.IDLE)
        self.assertEqual(self.stores.history.records, [])

    def _run_two_probes(self, coordinator, pane) -> None:
        async def both() -> None:   # gather はループ内で作る（ループ外だと別ループになる）
            await asyncio.gather(coordinator._probe(pane), coordinator._probe(pane))
        self.loop.run_until_complete(both())

    def test_nudge_protects_draft_and_records_skip(self) -> None:
        from multimuse.core.send_result import SendResult
        pane = _FakePane(PANE_CONFIGS[2],
                         inject_result=SendResult(ok=False, reason="input-not-empty"))
        coordinator = self.make([pane])
        self.loop.run_until_complete(coordinator._send_nudge(pane, "催促", 1, 3))
        self.assertEqual(pane.inject_calls, [("催促", True)])
        self.assertIn("見送り", self.stores.history.records[-1].summary())
        self.assertIn("見送り", pane.status_message or "")

    # ---- N2: タスク baseline ----

    def test_task_baselines_collected_before_begin(self) -> None:
        from multimuse.core.extract import ExtractionResult
        from multimuse.core.send_result import SendResult
        sent = SendResult(ok=True, send_method="button")
        p1 = _FakePane(PANE_CONFIGS[0], inject_result=sent)
        p2 = _FakePane(PANE_CONFIGS[1], inject_result=sent)
        p3 = _FakePane(PANE_CONFIGS[2], inject_result=sent)
        p1.extraction = ExtractionResult(ok=True, text="前回の回答")
        p2.extraction = ExtractionResult.failure("no-candidate")     # 前の回答なし
        p3.extraction = ExtractionResult.failure("evaluate-failed")  # 抽出失敗
        coordinator = self.make([p1, p2, p3])
        records_seen: list[int] = []
        for p in (p1, p2, p3):
            p.on_extract = lambda _p: records_seen.append(len(coordinator.tasks.records))
        targets = [p1.config.id, p2.config.id, p3.config.id]
        self.loop.run_until_complete(coordinator.send_broadcast("質問", targets, True))
        # baseline 取得中はまだタスクが存在しない（tick が誤完了させられない）
        self.assertEqual(records_seen, [0, 0, 0])
        record = coordinator.tasks.records[0]
        baselines = {e.pane: e.baseline for e in record.entries}
        self.assertEqual(baselines, {p1.config.id: "前回の回答",
                                     p2.config.id: "",
                                     p3.config.id: None})
        self.assertTrue(all(e.status == PaneTaskStatus.PENDING for e in record.entries))

    def _stale_idle_task(self, baseline):
        """送信 30 秒前・idle 20 秒継続・generating 未観測（短い生成の取りこぼし）。"""
        from datetime import timedelta
        from multimuse.core.extract import ExtractionResult
        pane = _FakePane(PANE_CONFIGS[0])   # panes[pid.index] で引けるよう 1 号
        pane.state = PaneState.IDLE
        now = datetime.now()
        pane.idle_since = now - timedelta(seconds=20)
        pane.extraction = ExtractionResult(ok=True, text="新しい回答です。")
        coordinator = self.make([pane])
        record = coordinator.tasks.begin("質問", [pane.config.id],
                                         sent_at=now - timedelta(seconds=30))
        record.entries[0].baseline = baseline
        self.loop.run_until_complete(coordinator._process_pending_tasks())
        return record.entries[0]

    def test_fallback_completes_when_no_previous_answer(self) -> None:
        entry = self._stale_idle_task("")
        self.assertEqual(entry.status, PaneTaskStatus.DONE)
        self.assertEqual(entry.answer, "新しい回答です。")
        self.assertTrue(entry.via_fallback)

    def test_unknown_baseline_is_not_completed_by_polling(self) -> None:
        entry = self._stale_idle_task(None)
        self.assertEqual(entry.status, PaneTaskStatus.PENDING)


# ---- downloads（gi 必須）----

class _FakeDownload:
    def __init__(self) -> None:
        self.handlers: dict[str, tuple] = {}
        self.destination = None

    def connect(self, name, callback, *args):
        self.handlers[name] = (callback, args)

    def emit(self, name, *values):
        callback, args = self.handlers[name]
        return callback(self, *values, *args)

    def set_allow_overwrite(self, value) -> None:
        pass

    def set_destination(self, uri) -> None:
        self.destination = uri

    def get_destination(self):
        return self.destination


class _FakeError:
    message = "network error"


@unittest.skipUnless(GI, "gi / WebKit2 4.1 が無い環境")
class DownloadTests(_TmpCase):
    def setUp(self) -> None:
        super().setUp()
        from multimuse.web.downloads import DownloadCoordinator
        self.statuses: list[str] = []
        self.finished: list[tuple[Path, bool]] = []
        self.coordinator = DownloadCoordinator(
            self.base / "dl",
            on_status=lambda pane, m: self.statuses.append(m),
            on_finished=lambda pane, path, ok, err: self.finished.append((path, ok)))

    def test_failed_then_finished_is_not_success(self) -> None:
        d = _FakeDownload()
        self.coordinator.register(d, "pane")
        d.emit("decide-destination", "a.pdf")
        d.emit("failed", _FakeError())
        d.emit("finished")
        self.assertEqual([ok for _, ok in self.finished], [False])

    def test_reservations_survive_new_download(self) -> None:
        d1, d2 = _FakeDownload(), _FakeDownload()
        self.coordinator.register(d1, "pane")
        d1.emit("decide-destination", "a.pdf")
        self.coordinator.register(d2, "pane")
        d2.emit("decide-destination", "a.pdf")
        from multimuse.web.downloads import path_from_uri
        self.assertEqual(path_from_uri(d1.destination).name, "a.pdf")
        self.assertEqual(path_from_uri(d2.destination).name, "a (1).pdf")

    def test_finished_records_decoded_path(self) -> None:
        d = _FakeDownload()
        self.coordinator.register(d, "pane")
        d.emit("decide-destination", "my report.pdf")
        d.emit("finished")
        self.assertEqual(self.finished, [(self.base / "dl" / "my report.pdf", True)])

    def test_path_from_uri_decodes(self) -> None:
        from multimuse.web.downloads import path_from_uri
        self.assertEqual(path_from_uri("file:///tmp/a%20b.pdf"), Path("/tmp/a b.pdf"))
        self.assertIsNone(path_from_uri("https://muse.ai/x"))
        self.assertIsNone(path_from_uri(None))


if __name__ == "__main__":
    unittest.main()
