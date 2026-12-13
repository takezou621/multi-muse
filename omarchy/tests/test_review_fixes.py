"""レビュー指摘の修正に対する回帰テスト。

gi（WebKit2 4.1）が要るもの（coordinator / downloads）は import できない環境では skip する。
EVO（verify.sh）では全件実行される。
"""

import asyncio
import os
import subprocess
import sys
import tempfile
import time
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

    # 既定値の「未指定」と、テストが意図して渡す None（観測不能）を区別する
    _UNSET = object()

    def __init__(self, config, signal_plan=None, inject_result=None,
                 probe_result=_UNSET):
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
        self.is_loading = False
        self._probe_seq = 0
        self.applied_probe_seq = 0
        self.signal_plan = list(signal_plan or [])   # [(delay, ProbeSignals)]
        self.inject_result = inject_result
        # probe_delivery の既定は「入力欄あり・空」の正常観測。None のままだと
        # delivery は PROBE_FAILED で待ち続け注入に進まない（EVO の gi あり環境で
        # coordinator 系テストが落ちていた）。観測不能を試すテストは明示的に
        # probe_result=None を渡す（未指定と区別されるため既定値は握り潰さない）。
        if probe_result is self._UNSET:
            from multimuse.core.delivery import DeliveryProbeResult
            probe_result = DeliveryProbeResult(ok=True, input_present=True,
                                               input_empty=True)
        self.probe_result = probe_result             # probe_delivery が返す結果
        self.resubmit_result = None                  # resubmit が返す結果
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
        if not self.signal_plan:
            return None
        delay, signals = self.signal_plan.pop(0)
        await asyncio.sleep(delay)
        return signals

    async def probe_delivery(self, needle):
        await asyncio.sleep(0)
        return self.probe_result

    async def resubmit(self, needle):
        await asyncio.sleep(0)
        return self.resubmit_result

    async def inject_text(self, text, require_empty_input=False):
        self.inject_calls.append((text, require_empty_input))
        return self.inject_result


IDLE_SIGNALS = ProbeSignals(chat_input_present=True, send_button=True)
GENERATING_SIGNALS = ProbeSignals(stop_button=True, chat_input_present=True)


# coordinator は実行時に gi を import しない（web.pane は TYPE_CHECKING のみ）ので
# gi のない環境でも実行する
class CoordinatorTests(_TmpCase):
    def setUp(self) -> None:
        super().setUp()
        from multimuse.coordinator import Coordinator
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        self.stores = _stores(self.base)
        self.notifier = _FakeNotifier()
        self.make = lambda panes: Coordinator(panes, self.stores, self.notifier, self.loop)

    def tearDown(self) -> None:
        # delivery ループなどのバックグラウンドタスクを止めてからループを閉じる
        async def drain() -> None:
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for t in tasks:
                t.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        self.loop.run_until_complete(drain())
        super().tearDown()

    def test_tick_exception_keeps_timer_alive(self) -> None:
        coordinator = self.make([])

        def boom(now):
            raise RuntimeError("tick failure")

        coordinator.tasks.apply_timeouts = boom
        self.assertTrue(coordinator._on_tick())
        self.assertTrue(coordinator._on_tick())
        self.assertEqual(coordinator._tick_errors, 2)

    def test_tick_calls_delivery_watchdog(self) -> None:
        """1 秒 tick から到達確認の watchdog が呼ばれる（deadline の二重化）。"""
        coordinator = self.make([_FakePane(PANE_CONFIGS[0])])
        seen: list[float] = []
        coordinator.deliveries.watchdog = lambda now: seen.append(now)
        coordinator._tick()
        self.assertEqual(len(seen), 1)

    def test_finish_batch_summary_reads_finish_snapshots(self) -> None:
        """M2 回帰: バッチの未達理由サマリは終端時に保存した finish_snapshots から
        読む。同ペインの後続 delivery が deliveries[pid] を上書きしていても
        サマリの理由が狂わない。"""
        from multimuse.core.delivery import (DeliveryIssue, DeliveryPhase,
                                             DeliverySnapshot)
        pane = _FakePane(PANE_CONFIGS[0])
        coordinator = self.make([pane])
        summaries: list[str] = []
        coordinator.ui.send_summary = summaries.append
        batch = {
            "text": "テスト", "targets": [pane.config.id], "task_record_id": None,
            "pending_first_injection": set(), "pre_injection_failure": False,
            "pending_finish": set(),
            # このペインは「生成中のため保留」で未達終端した
            "finish_snapshots": {pane.config.id: DeliverySnapshot(
                id="d1", pane=pane.config.id, origin="broadcast", batch_id=None,
                phase=DeliveryPhase.UNDELIVERED, issue=DeliveryIssue.GENERATING,
                attempts=0, resubmits=0, elapsed=55.0, t_appear=None, t_react=None,
                appearance_verified=False, duplicate_suspected=False, reacted=False,
                finished_at=None, last_sent_at=None)},
        }
        # 後続 delivery が同ペインのスナップショットを「別画面」で上書きした状態を再現
        coordinator.deliveries.deliveries[pane.config.id] = DeliverySnapshot(
            id="d2", pane=pane.config.id, origin="broadcast", batch_id=None,
            phase=DeliveryPhase.UNDELIVERED, issue=DeliveryIssue.OFF_CHAT,
            attempts=0, resubmits=0, elapsed=3.0, t_appear=None, t_react=None,
            appearance_verified=False, duplicate_suspected=False, reacted=False,
            finished_at=None, last_sent_at=None)
        coordinator._finish_delivery_batch(batch)
        self.assertTrue(any("生成中" in s for s in summaries),
                        f"finish_snapshots の理由でサマリを組む: {summaries}")
        self.assertFalse(any("別画面" in s for s in summaries),
                         "上書き後の deliveries[pid] を読まない")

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
        """ナッジは delivery 経路で下書きを保護する（require_empty_input=True）。"""
        from multimuse.core.delivery import DeliveryOrigin, DeliveryProbeResult
        pane = _FakePane(PANE_CONFIGS[2],
                         probe_result=DeliveryProbeResult(ok=True, input_present=True,
                                                          input_empty=False,
                                                          input_has_needle=False))
        coordinator = self.make([pane])

        async def drive() -> None:
            coordinator.deliveries.start(pane, "催促", DeliveryOrigin.NUDGE,
                                         require_empty_input=True)
            await asyncio.sleep(0.2)   # 最初の観測（下書き検知）を回す
            # deadline を強制して終端させる（実時間 55 秒を待たない）
            coordinator.deliveries.watchdog(time.monotonic() + 60)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                snapshot = coordinator.deliveries.deliveries.get(pane.config.id)
                if snapshot is None or not snapshot.phase.is_running:
                    break
                await asyncio.sleep(0.05)

        self.loop.run_until_complete(drive())
        self.assertEqual(pane.inject_calls, [], "下書きがあるため注入しない")
        delivery_records = [r for r in self.stores.history.records if r.kind == "delivery"]
        self.assertTrue(any("下書きあり" in r.summary() for r in delivery_records),
                        [r.summary() for r in delivery_records])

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

    def test_polling_completion_uses_last_sent_at(self) -> None:
        """N1 回帰: 完了判定の「送信以降」は delivery が実際に送信した時刻
        （last_sent_at）を基準にする。delivery が待機で遅れている間に前の回答を
        生んだ生成が観測されても誤完了しない。"""
        from datetime import timedelta
        from multimuse.core.extract import ExtractionResult
        pane = _FakePane(PANE_CONFIGS[0])
        pane.state = PaneState.IDLE
        now = datetime.now()
        # record.sent_at = 30 秒前、last_sent_at（実際の送信）= 5 秒前、
        # 生成は 10 秒前（＝ delivery の送信より前の生成）
        pane.last_generating_at = now - timedelta(seconds=10)
        pane.idle_since = now - timedelta(seconds=5)
        pane.extraction = ExtractionResult(ok=True, text="前の生成の回答")
        coordinator = self.make([pane])
        record = coordinator.tasks.begin("質問", [pane.config.id],
                                         sent_at=now - timedelta(seconds=30))
        record.entries[0].baseline = "前の回答の baseline"
        record.entries[0].last_sent_at = now - timedelta(seconds=5)
        self.loop.run_until_complete(coordinator._process_pending_tasks())
        self.assertEqual(record.entries[0].status, PaneTaskStatus.PENDING,
                         "last_sent_at 以降に生成を観測していないため誤完了しない")

    def test_polling_completion_after_last_sent_at(self) -> None:
        """last_sent_at 以降に生成を観測した場合は従来どおり完了する（正例）。"""
        from datetime import timedelta
        from multimuse.core.extract import ExtractionResult
        pane = _FakePane(PANE_CONFIGS[0])
        pane.state = PaneState.IDLE
        now = datetime.now()
        pane.last_generating_at = now - timedelta(seconds=4)
        pane.idle_since = now - timedelta(seconds=5)
        pane.extraction = ExtractionResult(ok=True, text="新しい回答です。")
        coordinator = self.make([pane])
        record = coordinator.tasks.begin("質問", [pane.config.id],
                                         sent_at=now - timedelta(seconds=30))
        record.entries[0].baseline = "前の回答の baseline"
        record.entries[0].last_sent_at = now - timedelta(seconds=5)
        self.loop.run_until_complete(coordinator._process_pending_tasks())
        self.assertEqual(record.entries[0].status, PaneTaskStatus.DONE)
        self.assertEqual(record.entries[0].answer, "新しい回答です。")

    def test_polling_completion_skips_entry_not_sent_yet(self) -> None:
        """N1 回帰: まだ送信していないエントリ（last_sent_at == None、delivery が
        待機中・進行中）は完了判定から外す。record.sent_at を代用すると待機中に
        前の回答を生んだ生成で誤完了する。"""
        from datetime import timedelta
        from multimuse.core.extract import ExtractionResult
        pane = _FakePane(PANE_CONFIGS[0])
        pane.state = PaneState.IDLE
        now = datetime.now()
        pane.last_generating_at = now - timedelta(seconds=4)
        pane.idle_since = now - timedelta(seconds=5)
        pane.extraction = ExtractionResult(ok=True, text="前の生成の回答")
        coordinator = self.make([pane])
        record = coordinator.tasks.begin("質問", [pane.config.id],
                                         sent_at=now - timedelta(seconds=30))
        record.entries[0].baseline = "前の回答の baseline"
        self.assertIsNone(record.entries[0].last_sent_at)
        # delivery がそのペインで走っている（送信待ち）状態を再現する
        coordinator.deliveries._running_pane[pane.config.id] = "delivery-x"
        self.loop.run_until_complete(coordinator._process_pending_tasks())
        self.assertEqual(record.entries[0].status, PaneTaskStatus.PENDING,
                         "delivery が走っている（送信待ち）エントリは完了判定から外れる")

    def test_polling_completion_falls_back_to_record_sent_at_without_delivery(self) -> None:
        """L-a 回帰: last_sent_at がなく delivery も走っていないエントリは
        record.sent_at を「送信以降」の基準にして完了判定する。旧データ・
        delivery が消えたエントリが pending のまま固まるのを防ぐ。"""
        from datetime import timedelta
        from multimuse.core.extract import ExtractionResult
        pane = _FakePane(PANE_CONFIGS[0])
        pane.state = PaneState.IDLE
        now = datetime.now()
        # record.sent_at = 30 秒前、生成は 10 秒前（送信以降）、idle は 5 秒継続
        pane.last_generating_at = now - timedelta(seconds=10)
        pane.idle_since = now - timedelta(seconds=5)
        pane.extraction = ExtractionResult(ok=True, text="新しい回答です。")
        coordinator = self.make([pane])
        record = coordinator.tasks.begin("質問", [pane.config.id],
                                         sent_at=now - timedelta(seconds=30))
        record.entries[0].baseline = "前の回答の baseline"
        self.assertIsNone(record.entries[0].last_sent_at)
        self.assertFalse(coordinator.deliveries.has_delivery(pane.config.id))
        self.loop.run_until_complete(coordinator._process_pending_tasks())
        self.assertEqual(record.entries[0].status, PaneTaskStatus.DONE,
                         "delivery が走っていないので record.sent_at で判定する")

    def test_broadcast_rejects_duplicate_text_in_flight(self) -> None:
        """H3 回帰: 同じテキストのバッチが進行中のとき、連打した send_broadcast
        が弾かれること（同じ文の二重送信防止）。プリセット送信も同じ入口を通る。"""
        from multimuse.core.send_result import SendResult
        pane = _FakePane(PANE_CONFIGS[0],
                         inject_result=SendResult(ok=True, send_method="button"))
        coordinator = self.make([pane])
        targets = [pane.config.id]

        async def run() -> None:
            await coordinator.send_broadcast("同じ文", targets, False)
            await coordinator.send_broadcast("同じ文", targets, False)   # 連打

        self.loop.run_until_complete(run())
        in_flight = [d for d in coordinator.deliveries._active.values()
                     if d.text == "同じ文"]
        self.assertEqual(len(in_flight), 1,
                         "同じテキストのバッチが進行中なら 2 回目は start しない")

    def test_first_injection_clears_broadcast_text(self) -> None:
        """M4 回帰: バッチ内の全ペインで最初の注入が終わったとき、送信したテキスト
        で clear_broadcast_text が呼ばれる。注入前に失敗したペインがあるときは
        呼ばれない（macOS 版と同じタイミング）。"""
        from multimuse.core.send_result import SendResult
        sent = SendResult(ok=True, send_method="button")
        p1 = _FakePane(PANE_CONFIGS[0], inject_result=sent)
        p2 = _FakePane(PANE_CONFIGS[1], inject_result=sent)
        coordinator = self.make([p1, p2])
        cleared: list[str] = []
        coordinator.ui.clear_broadcast_text = cleared.append

        async def run() -> None:
            await coordinator.send_broadcast("本文", [p1.config.id, p2.config.id], False)
            await asyncio.sleep(0.3)   # 最初の注入を回す

        self.loop.run_until_complete(run())
        self.assertEqual(cleared, ["本文"])

    def test_pre_injection_failure_keeps_broadcast_text(self) -> None:
        from multimuse.core.send_result import SendResult
        ok = SendResult(ok=True, send_method="button")
        p1 = _FakePane(PANE_CONFIGS[0],
                       inject_result=SendResult(ok=False, reason="no-input"))
        p2 = _FakePane(PANE_CONFIGS[1], inject_result=ok)
        coordinator = self.make([p1, p2])
        cleared: list[str] = []
        coordinator.ui.clear_broadcast_text = cleared.append

        async def run() -> None:
            await coordinator.send_broadcast("本文", [p1.config.id, p2.config.id], False)
            await asyncio.sleep(0.3)

        self.loop.run_until_complete(run())
        self.assertEqual(cleared, [],
                         "注入前に失敗したペインがあるときは本文を消さない")

    def test_relay_evaluate_failed_records_attempt_and_does_not_defer(self) -> None:
        """M-1 回帰: relay の最初の注入が evaluate-failed（書き込みの成否不明）でも
        書き込み済みの可能性があるとして delivery を止めず・relay を再試行（defer）
        せず確定記録（record_attempt）をする。注入の直後に relay を再試行すると
        二重送信につながる。"""
        from multimuse.core.extract import ExtractionResult
        from multimuse.core.send_result import SendResult
        source = _FakePane(PANE_CONFIGS[1])
        source.extraction = ExtractionResult(ok=True, text="転送する応答")
        destination = _FakePane(PANE_CONFIGS[0],
                                signal_plan=[(0, IDLE_SIGNALS)],
                                inject_result=SendResult(ok=False, reason="evaluate-failed"))
        coordinator = self.make([destination, source])

        async def run() -> None:
            await coordinator.relay(source.config.id, destination.config.id,
                                    auto=True, generating=datetime.now())

        self.loop.run_until_complete(run())
        self.assertEqual(len(destination.inject_calls), 1, "注入は 1 回だけ")
        self.assertIn(source.config.id, coordinator.relay_guard.last_relay_at,
                      "確定記録（record_attempt）をする")
        self.assertNotIn(source.config.id, coordinator.relay_guard.deferral_count,
                         "見送り回数を数えない（defer しない）")
        self.assertNotIn(destination.config.id, coordinator.relay_guard.deferred_until,
                         "クールダウンを置かない（defer しない）")
        self.assertTrue(coordinator._relay_delivery_context,
                        "delivery を止めず文脈を残す（未達なら履歴に残る）")

    def test_relay_wrote_result_keeps_delivery_and_does_not_defer(self) -> None:
        """対比: send-not-confirmed（書き込み済み）も従来どおり delivery に任せ、
        defer しない。evaluate-failed と同じ経路を通ることの確認。"""
        from multimuse.core.extract import ExtractionResult
        from multimuse.core.send_result import SendResult
        source = _FakePane(PANE_CONFIGS[1])
        source.extraction = ExtractionResult(ok=True, text="転送する応答")
        destination = _FakePane(PANE_CONFIGS[0],
                                signal_plan=[(0, IDLE_SIGNALS)],
                                inject_result=SendResult(ok=False, reason="send-not-confirmed"))
        coordinator = self.make([destination, source])

        async def run() -> None:
            await coordinator.relay(source.config.id, destination.config.id,
                                    auto=True, generating=datetime.now())

        self.loop.run_until_complete(run())
        self.assertEqual(len(destination.inject_calls), 1)
        self.assertIn(source.config.id, coordinator.relay_guard.last_relay_at)
        self.assertNotIn(source.config.id, coordinator.relay_guard.deferral_count)
        self.assertTrue(coordinator._relay_delivery_context)

    def test_relay_queued_wait_does_not_count_toward_deferral_limit(self) -> None:
        """N-1 回帰: relay の見送り（delivery の実行待ち pane-queued）は上限カウント
        の対象外。キュー待ちは deadline を消費せず、キューが進めば必ず実行される。
        見送り reason を日本語文（failure_reason_jp）で relay_guard.defer に渡す旧実装
        だと除外判定に一致せずカウントされ、このテストは落ちる。判定には reason
        コードを渡すこと。キュー待ちが「承認待ち」と誤表示される問題もここで直る。"""
        from multimuse.core.delivery import DeliveryOrigin
        from multimuse.core.extract import ExtractionResult
        from multimuse.core.send_result import SendResult
        source = _FakePane(PANE_CONFIGS[1])
        source.extraction = ExtractionResult(ok=True, text="転送する応答")
        # 先行 delivery の状態プローブと relay の事前確認の両方が消費するため
        # IDLE を複数用意する（1 件だけだと事前確認が probe 失敗で見送りになる）
        destination = _FakePane(PANE_CONFIGS[0],
                                signal_plan=[(0, IDLE_SIGNALS)] * 4,
                                inject_result=SendResult(ok=True, send_method="button"))
        destination.probe_result = None   # 先の delivery を注入なしで実行中のまま保つ
        coordinator = self.make([destination, source])

        async def run() -> None:
            # 転送先ペインで delivery を 1 件実行させておき、relay をキュー待ちにする
            coordinator.deliveries.start(destination, "先の送信", DeliveryOrigin.BROADCAST,
                                         require_empty_input=False)
            await asyncio.sleep(0.1)
            await coordinator.relay(source.config.id, destination.config.id,
                                    auto=True, generating=datetime.now())

        self.loop.run_until_complete(run())
        self.assertNotIn(source.config.id, coordinator.relay_guard.deferral_count,
                         "実行待ち（pane-queued）は上限カウントの対象外")
        self.assertIn(destination.config.id, coordinator.relay_guard.deferred_until,
                      "クールダウンは効く（8 秒後に再試行する）")
        self.assertEqual(
            destination.status_message,
            "転送を見送り: 他の送信の完了を待っています",
            "キュー待ちの表示は実行待ちの文言（「承認待ち」と誤表示しない）")

    def test_relay_approval_waiting_counts_toward_deferral_limit(self) -> None:
        """N-1b 回帰: 承認待ちの見送り（pane-approval-waiting）は上限カウントの対象。
        承認待ちはユーザーの承認まで解消しないため、実行待ちと同じ「数えない」扱いに
        すると relay が無限再試行する。旧 pane-busy コードを渡す実装だと除外判定に
        一致してカウントされず、このテストは落ちる。"""
        from multimuse.core.delivery import DeliveryProbeResult
        from multimuse.core.extract import ExtractionResult
        from multimuse.core.send_result import SendResult
        source = _FakePane(PANE_CONFIGS[1])
        source.extraction = ExtractionResult(ok=True, text="転送する応答")
        destination = _FakePane(PANE_CONFIGS[0],
                                signal_plan=[(0, IDLE_SIGNALS)],
                                inject_result=SendResult(ok=True, send_method="button"))
        # 注入前の待機として承認待ちを観測させる（state は probe で上書きされない）
        destination.state = PaneState.APPROVAL_WAITING
        destination.probe_result = DeliveryProbeResult(ok=True, input_present=True,
                                                       input_empty=True)
        coordinator = self.make([destination, source])

        async def run() -> None:
            await coordinator.relay(source.config.id, destination.config.id,
                                    auto=True, generating=datetime.now())
            await asyncio.sleep(0.1)

        self.loop.run_until_complete(run())
        self.assertEqual(coordinator.relay_guard.deferral_count.get(source.config.id, 0), 1,
                         "承認待ちは上限カウントの対象")
        self.assertEqual(
            destination.status_message,
            "転送を見送り: 承認待ちのため送信を保留中",
            "承認待ちの表示は承認待ちの文言（実行待ちと混同しない）")
        self.assertNotIn(source.config.id, coordinator.relay_guard.last_relay_at,
                         "見送りは確定記録（record_attempt）しない")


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
