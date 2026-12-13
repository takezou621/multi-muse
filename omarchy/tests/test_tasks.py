"""TaskAndPresetTests.swift の移植（TaskTracker / Preset / ChatInjector parse）。"""

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core import tasks as task_core
from multimuse.core.nudge import NudgeScheduler  # noqa: F401 (互換確認用)
from multimuse.core.presets import Preset, decode as presets_decode, defaults, encode
from multimuse.core.send_result import SendResult
from multimuse.core.state import PaneState
from multimuse.core.tasks import (PaneTaskStatus, TaskEntry, TaskRecord,
                                  TaskStore, fallback_answer_acceptable,
                                  fallback_timing_satisfied,
                                  is_generation_transition, polling_can_complete,
                                  update_entry, apply_timeouts)
from multimuse.panes import PaneID


class TaskTrackerTests(unittest.TestCase):
    def test_update_pending_entry(self) -> None:
        record = TaskRecord(text="報告", sent_at=datetime.now(), timeout_seconds=600,
                            entries=[TaskEntry(pane=PaneID(1)),
                                     TaskEntry(pane=PaneID(2))])
        update_entry(record, PaneID(1), PaneTaskStatus.DONE, "完了しました",
                    datetime.now())
        self.assertEqual(record.entries[0].status, PaneTaskStatus.DONE)
        self.assertEqual(record.entries[0].answer, "完了しました")
        self.assertIsNotNone(record.entries[0].finished_at)
        self.assertEqual(record.entries[1].status, PaneTaskStatus.PENDING)
        self.assertFalse(record.is_complete)

    def test_update_ignores_second_write(self) -> None:
        record = TaskRecord(text="報告", sent_at=datetime.now(), timeout_seconds=600,
                            entries=[TaskEntry(pane=PaneID(1))])
        update_entry(record, PaneID(1), PaneTaskStatus.DONE, "a", datetime.now())
        update_entry(record, PaneID(1), PaneTaskStatus.FAILED, None, datetime.now())
        self.assertEqual(record.entries[0].status, PaneTaskStatus.DONE,
                         "pending 以外への上書きはしない")

    def test_timeout(self) -> None:
        sent_at = datetime(2026, 1, 1)
        record = TaskRecord(text="報告", sent_at=sent_at, timeout_seconds=600,
                            entries=[TaskEntry(pane=PaneID(1)),
                                     TaskEntry(pane=PaneID(2), status=PaneTaskStatus.DONE,
                                               answer="x")])
        self.assertEqual(apply_timeouts(record, sent_at + timedelta(seconds=599)), [])
        changed = apply_timeouts(record, sent_at + timedelta(seconds=601))
        self.assertEqual(changed, [PaneID(1)])
        self.assertEqual(record.entries[0].status, PaneTaskStatus.TIMEOUT)
        self.assertEqual(record.entries[1].status, PaneTaskStatus.DONE)
        self.assertTrue(record.is_complete)

    def test_status_counts(self) -> None:
        record = TaskRecord(text="x", sent_at=datetime.now(), timeout_seconds=600,
                            entries=[TaskEntry(pane=PaneID(1), status=PaneTaskStatus.DONE),
                                     TaskEntry(pane=PaneID(2), status=PaneTaskStatus.FAILED),
                                     TaskEntry(pane=PaneID(3), status=PaneTaskStatus.TIMEOUT),
                                     TaskEntry(pane=PaneID(4))])
        done, failed, pending = record.status_counts
        self.assertEqual((done, failed, pending), (1, 2, 1))

    # MARK: 完了判定の状態機械（H2/M5）

    def test_generation_transition_only_completes_on_generating_to_idle(self) -> None:
        self.assertTrue(is_generation_transition(PaneState.GENERATING, PaneState.IDLE))
        self.assertFalse(is_generation_transition(PaneState.IDLE, PaneState.IDLE),
                         "idle → idle は遷移ではない")
        self.assertFalse(is_generation_transition(PaneState.UNKNOWN, PaneState.IDLE))
        self.assertFalse(is_generation_transition(PaneState.GENERATING,
                                                  PaneState.APPROVAL_WAITING))

    def test_polling_cannot_complete_on_idle_only(self) -> None:
        sent_at = datetime(2026, 1, 1)
        self.assertFalse(polling_can_complete(
            PaneState.IDLE, None, sent_at, sent_at, sent_at + timedelta(seconds=30)),
            "生成を一度も観測していない idle は完了にしない")

    def test_polling_requires_generating_observed_after_send(self) -> None:
        sent_at = datetime(2026, 1, 1)
        self.assertFalse(polling_can_complete(
            PaneState.IDLE, sent_at - timedelta(seconds=1),
            sent_at + timedelta(seconds=5), sent_at, sent_at + timedelta(seconds=30)),
            "送信前の生成観測で完了にしない")
        self.assertTrue(polling_can_complete(
            PaneState.IDLE, sent_at + timedelta(seconds=1),
            sent_at + timedelta(seconds=2), sent_at, sent_at + timedelta(seconds=10)))

    def test_polling_requires_sustained_idle(self) -> None:
        sent_at = datetime(2026, 1, 1)
        self.assertFalse(polling_can_complete(
            PaneState.IDLE, sent_at + timedelta(seconds=1),
            sent_at + timedelta(seconds=6), sent_at, sent_at + timedelta(seconds=8)),
            "idle 直後（デバウンス内）は完了にしない")
        self.assertFalse(polling_can_complete(
            PaneState.IDLE, sent_at + timedelta(seconds=1),
            None, sent_at, sent_at + timedelta(seconds=30)),
            "idle が観測されていなければ完了にしない")
        self.assertTrue(polling_can_complete(
            PaneState.IDLE, sent_at + timedelta(seconds=1),
            sent_at + timedelta(seconds=6), sent_at, sent_at + timedelta(seconds=11)),
            "idle が閾値以上続いたら完了できる")
        self.assertFalse(polling_can_complete(
            PaneState.GENERATING, sent_at + timedelta(seconds=1),
            sent_at + timedelta(seconds=6), sent_at, sent_at + timedelta(seconds=30)),
            "生成中は完了にしない")

    # MARK: 生成未観測のフォールバック（N2）

    def test_fallback_timing_requires_sustained_idle_and_time_since_send(self) -> None:
        sent_at = datetime(2026, 1, 1)
        self.assertTrue(fallback_timing_satisfied(
            PaneState.IDLE, sent_at + timedelta(seconds=3),
            sent_at, sent_at + timedelta(seconds=15)))
        self.assertFalse(fallback_timing_satisfied(
            PaneState.IDLE, sent_at + timedelta(seconds=3),
            sent_at, sent_at + timedelta(seconds=12)), "送信から 15 秒未満は不可")
        self.assertFalse(fallback_timing_satisfied(
            PaneState.IDLE, sent_at + timedelta(seconds=8),
            sent_at, sent_at + timedelta(seconds=16)), "idle 持続 10 秒未満は不可")
        self.assertFalse(fallback_timing_satisfied(
            PaneState.IDLE, None, sent_at, sent_at + timedelta(seconds=60)),
            "idle 未観測は不可")
        self.assertFalse(fallback_timing_satisfied(
            PaneState.GENERATING, sent_at, sent_at,
            sent_at + timedelta(seconds=60)), "生成中は不可")
        self.assertFalse(fallback_timing_satisfied(
            PaneState.APPROVAL_WAITING, sent_at, sent_at,
            sent_at + timedelta(seconds=60)))

    def test_fallback_timing_counts_idle_from_send_at_earliest(self) -> None:
        sent_at = datetime(2026, 1, 1)
        self.assertTrue(fallback_timing_satisfied(
            PaneState.IDLE, sent_at - timedelta(seconds=100),
            sent_at, sent_at + timedelta(seconds=15)))
        self.assertFalse(fallback_timing_satisfied(
            PaneState.IDLE, sent_at - timedelta(seconds=100),
            sent_at, sent_at + timedelta(seconds=9),
            minimum_since_send_seconds=0), "送信前の idle を持続時間に算入しない")

    def test_fallback_answer_accepts_changed_response(self) -> None:
        self.assertTrue(fallback_answer_acceptable("新しい回答です。", "古い回答", "質問"))
        self.assertTrue(fallback_answer_acceptable(
            "質問 への回答: はい。理由は三つあり、まず仕様上そう定義されているためです。",
            "古い回答", "質問"), "送信文を引用していても、残りが十分長ければ回答とみなす")
        self.assertTrue(fallback_answer_acceptable(
            "「要約して」とのことなので要約します。本文の主旨は、検証を自動化して手戻りを減らすことです。",
            "古い回答", "要約して"), "送信文の語句を含む本物の長い回答は採用")

    def test_fallback_answer_rejects_labeled_or_transformed_echo(self) -> None:
        self.assertFalse(fallback_answer_acceptable("You\n要約して", "古い回答", "要約して"),
                         "話者ラベル + 改行付きエコー")
        self.assertFalse(fallback_answer_acceptable("あなた: 要約して", "古い回答", "要約して"),
                         "話者ラベル付きエコー")
        self.assertFalse(fallback_answer_acceptable("行1\n\n行2", "古い回答", "行1\n行2"),
                         "改行が変形したエコー")
        self.assertFalse(fallback_answer_acceptable("質問 への回答: はい。", "古い回答", "質問"),
                         "送信文 + 短い残り（ラベル程度）はエコーとみなす")

    def test_fallback_completion_is_marked(self) -> None:
        record = TaskRecord(text="q", sent_at=datetime.now(), timeout_seconds=60,
                            entries=[TaskEntry(pane=PaneID(1)),
                                     TaskEntry(pane=PaneID(2))])
        update_entry(record, PaneID(1), PaneTaskStatus.DONE, "a", datetime.now(),
                     via_fallback=True)
        update_entry(record, PaneID(2), PaneTaskStatus.DONE, "b", datetime.now())
        self.assertTrue(record.entries[0].via_fallback)
        self.assertIsNone(record.entries[1].via_fallback)

    def test_fallback_answer_rejects_unchanged_or_missing(self) -> None:
        self.assertFalse(fallback_answer_acceptable("古い回答", "古い回答", "質問"))
        self.assertFalse(fallback_answer_acceptable("古い回答\n\n", "  古い回答", "質問"),
                         "正規化後に同じなら変化なし")
        self.assertFalse(fallback_answer_acceptable(None, "古い回答", "質問"))
        self.assertFalse(fallback_answer_acceptable("回答", None, "質問"),
                         "基準が無いと変化を判定できない")
        self.assertFalse(fallback_answer_acceptable("  ", "古い回答", "質問"))

    def test_fallback_answer_rejects_own_sent_text(self) -> None:
        sent = "次の文章を要約してください。\n本文です。"
        self.assertFalse(fallback_answer_acceptable(sent, "古い回答", sent), "送信文と一致")
        self.assertFalse(fallback_answer_acceptable("  " + sent + "\n\n\n\n",
                                                    "古い回答", sent),
                         "正規化後に送信文と一致")
        self.assertFalse(fallback_answer_acceptable("次の文章を要約してください。",
                                                    "古い回答", sent),
                         "送信文の一部（表示の切り詰め等）")
        self.assertFalse(fallback_answer_acceptable(sent + "\n" + sent, "古い回答", sent),
                         "送信文だけで構成")

    def test_completion_sent_at_falls_back_to_record_sent_at(self) -> None:
        """L-a 回帰: 完了判定の「送信以降」の基準。last_sent_at を優先し、None でも
        delivery が走っていなければ record.sent_at で代替、delivery が走っていれば
        判定から外す（None）。"""
        sent = datetime.now()
        entry_sent = sent + timedelta(seconds=5)
        self.assertEqual(
            task_core.completion_sent_at(entry_sent, sent, False), entry_sent,
            "last_sent_at を優先する")
        self.assertEqual(
            task_core.completion_sent_at(None, sent, False), sent,
            "delivery がなければ record.sent_at で代替する")
        self.assertIsNone(
            task_core.completion_sent_at(None, sent, True),
            "delivery がまだ走っていれば判定から外す")

    def test_delivery_task_record_id_limits_fallback_to_task_origin(self) -> None:
        """L-b 回帰: delivery をタスクに結び付ける判定。batch の紐付けは origin に
        よらず優先し、pending タスクの検索はタスク配信（task）に限る。
        無関係な delivery（broadcast・nudge・relay）の終端が pending タスクの状態を
        変えないようにする。手動再送（manualResend）も検索対象から外す
        （N-2 回帰: 未達文の再送が batchID なしで pending タスクを failed にしない）。"""
        record = TaskRecord(text="報告", sent_at=datetime.now(), timeout_seconds=600,
                            entries=[TaskEntry(pane=PaneID(1)),
                                     TaskEntry(pane=PaneID(2))])
        records = [record]
        # batch に紐付く場合は origin に限らず使う（一斉送信がタスク追跡で始まったもの）
        self.assertEqual(task_core.delivery_task_record_id(records, PaneID(1),
                                                           record.id, "broadcast"),
                         record.id)
        # batch なしのタスク配信は pending タスクを検索してよい
        self.assertEqual(task_core.delivery_task_record_id(records, PaneID(1),
                                                           None, "task"), record.id)
        # 無関係な origin（手動再送を含む）は pending タスクを検索しない
        for origin in ("broadcast", "nudge", "relay", "manualResend"):
            self.assertIsNone(task_core.delivery_task_record_id(records, PaneID(1),
                                                                None, origin),
                              f"{origin} の delivery はタスクに紐付けない")
        # タスク配信でも対象ペインの pending エントリがなければ None
        self.assertIsNone(task_core.delivery_task_record_id(records, PaneID(3),
                                                            None, "task"))


class PresetCodecTests(unittest.TestCase):
    def test_defaults_encode_decode(self) -> None:
        presets = defaults()
        self.assertEqual(len(presets), 3)
        self.assertIn("問題なし", presets[2].text)
        json = encode(presets)
        decoded = presets_decode(json)
        self.assertEqual(decoded, presets)

    def test_short_label(self) -> None:
        p = Preset.new("現在の進捗と次アクションをこのチャットで報告してください。")
        self.assertEqual(len(p.short_label), 15)  # 14 文字 + …
        self.assertTrue(p.short_label.endswith("…"))

    def test_decode_garbage_returns_none(self) -> None:
        self.assertIsNone(presets_decode("!!!"))


class ChatInjectorParseTests(unittest.TestCase):
    def test_parse_success(self) -> None:
        r = SendResult.parse(
            '{"ok":true,"reason":null,"sendMethod":"button",'
            '"inputSelector":"textarea","candidates":1}')
        self.assertTrue(r.ok)
        self.assertEqual(r.send_method, "button")
        self.assertIsNone(r.failure_reason_jp)
        self.assertEqual(r.method_label, "送信ボタン")

    def test_parse_failure_with_japanese_reason(self) -> None:
        r = SendResult.parse('{"ok":false,"reason":"no-input"}')
        self.assertFalse(r.ok)
        self.assertEqual(r.failure_reason_jp, "入力欄が見つかりません")

    def test_parse_garbage(self) -> None:
        r = SendResult.parse("!!!")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "parse-failed")

    def test_all_failure_reasons_are_japanese(self) -> None:
        for reason in ("no-input", "set-value-failed", "evaluate-failed",
                       "send-not-confirmed", "send-not-executed", "not-muse-host",
                       "host-unknown", "input-not-empty", "input-unknown",
                       "pane-unavailable"):
            r = SendResult(ok=False, reason=reason)
            self.assertTrue(r.failure_reason_jp and "失敗（" not in r.failure_reason_jp,
                            f"{reason} は日本語理由が必要")


class TaskStoreTests(unittest.TestCase):
    def test_begin_and_first_pending_for(self) -> None:
        store = TaskStore()
        record = store.begin("報告", [PaneID(1), PaneID(2)])
        self.assertIs(store.first_pending_for(PaneID(1)), record)
        update_entry(record, PaneID(1), PaneTaskStatus.DONE, "a", datetime.now())
        self.assertIs(store.first_pending_for(PaneID(2)), record)
        update_entry(record, PaneID(2), PaneTaskStatus.DONE, "b", datetime.now())
        self.assertIsNone(store.first_pending_for(PaneID(1)))


class BaselineTests(unittest.TestCase):
    """N2: 「前の回答なし」("") と「抽出失敗」(None) を区別する。"""

    def test_success_keeps_text(self) -> None:
        self.assertEqual(task_core.baseline_from_extraction(True, "前回", None), "前回")

    def test_no_previous_answer_is_empty_string(self) -> None:
        for reason in ("no-candidate", "empty-text"):
            self.assertEqual(
                task_core.baseline_from_extraction(False, None, reason), "", reason)

    def test_extraction_failure_is_none(self) -> None:
        for reason in ("evaluate-failed", "not-muse-host", "js-mismatch",
                       "decode-failed", "unknown", None):
            self.assertIsNone(
                task_core.baseline_from_extraction(False, None, reason), reason)

    def test_fallback_accepts_answer_when_no_previous_answer(self) -> None:
        self.assertTrue(fallback_answer_acceptable("新しい回答です。", "", "質問"))
        # 送信文のエコーは "" baseline でも採用しない
        self.assertFalse(fallback_answer_acceptable("質問", "", "質問"))
        # 抽出失敗（None）は比較不能なので採用しない
        self.assertFalse(fallback_answer_acceptable("新しい回答です。", None, "質問"))


if __name__ == "__main__":
    unittest.main()
