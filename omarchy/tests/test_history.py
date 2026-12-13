"""HistoryRecordTests.swift の移植。"""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core.history import (HistoryRecord, PaneSendOutcome, decode,
                                    decode_line, encode_line, markdown)
from multimuse.core.state import PaneState
from multimuse.core.tasks import PaneTaskStatus
from multimuse.panes import PaneID


class HistoryRecordTests(unittest.TestCase):
    def test_round_trip_all_kinds(self) -> None:
        records = [
            HistoryRecord.make_send([PaneID(1), PaneID(2)], "報告してください",
                                    [PaneSendOutcome(PaneID(1), True, "送信ボタン"),
                                     PaneSendOutcome(PaneID(2), False, "入力欄が見つかりません")]),
            HistoryRecord.make_answer(PaneID(3), 120, "進捗は…"),
            HistoryRecord.make_state_change(PaneID(4), PaneState.GENERATING,
                                            PaneState.IDLE),
            HistoryRecord.make_nudge(PaneID(2), "送信 1/3"),
            HistoryRecord.make_relay(PaneID(2), PaneID(1), 80, True, None),
            HistoryRecord.make_task_update(__import__("uuid").uuid4(), PaneID(1),
                                            PaneTaskStatus.DONE),
            HistoryRecord.make_delivery(PaneID(2), "broadcast", "delivered",
                                        1, 0, 2.4, "表示・反応あり"),
            HistoryRecord.make_delivery(PaneID(3), "nudge", "undelivered",
                                        1, 2, 55.0, "承認待ち"),
        ]
        jsonl = "\n".join(encode_line(r) for r in records)
        self.assertIn("\n", jsonl, "JSONL は行で分かれる")
        decoded = decode(jsonl)
        self.assertEqual(len(decoded), len(records))
        for a, b in zip(records, decoded):
            self.assertEqual(a.kind, b.kind)
            self.assertEqual(a.payload, b.payload)
            self.assertEqual(a.id, b.id)

    def test_decode_ignores_broken_lines(self) -> None:
        good = encode_line(HistoryRecord.make_nudge(PaneID(1), "x"))
        decoded = decode(f"broken line\n{good}\n{{bad json\n")
        self.assertEqual(len(decoded), 1)

    def test_timestamp_is_iso8601_with_tz(self) -> None:
        record = HistoryRecord.make_nudge(PaneID(1), "x",
                                           timestamp=datetime(2026, 12, 12, 9, 0, 0))
        line = encode_line(record)
        self.assertIn("2026-12-12T09:00:00.000", line)
        self.assertIn("+", line.split('timestamp')[1][:40] or line)  # TZ 付き
        decoded = decode_line(line)
        self.assertIsNotNone(decoded)
        self.assertEqual(decoded.timestamp.year, 2026)

    def test_decode_accepts_swift_double_timestamp(self) -> None:
        # macOS 版の timeIntervalSinceReferenceDate（2001-01-01 UTC 基準）形式
        line = ('{"id":"00000000-0000-0000-0000-000000000001",'
                '"timestamp":819532800.0,'
                '"kind":{"nudge":{"pane":1,"action":"swift 形式"}}}')
        record = decode_line(line)
        self.assertIsNotNone(record)
        # 819532800 秒 = 約 25.97 年 → 2001-01-01 から 2026-12-28 頃
        self.assertEqual(record.timestamp.year, 2026)
        self.assertEqual(record.payload.get("action"), "swift 形式")

    def test_summaries(self) -> None:
        rec = HistoryRecord.make_state_change(PaneID(3), PaneState.UNKNOWN,
                                              PaneState.IDLE)
        self.assertIn("3号 状態: 不明 → 入力待ち", rec.summary())
        self.assertEqual(rec.kind_name(), "状態")
        answer = HistoryRecord.make_answer(PaneID(1), 42, "テスト")
        self.assertIn("42 文字", answer.summary())

    def test_download_summary(self) -> None:
        ok = HistoryRecord.make_download("report.pdf", "/tmp/x/report.pdf", True)
        self.assertIn("ダウンロード完了: report.pdf", ok.summary())
        ng = HistoryRecord.make_download("report.pdf", "/tmp/x/report.pdf", False,
                                         "network")
        self.assertIn("ダウンロード失敗", ng.summary())

    def test_delivery_summary_and_roundtrip(self) -> None:
        """到達確認の履歴（macOS 版と同じ payload 形式・サマリ）。"""
        delivered = HistoryRecord.make_delivery(PaneID(2), "broadcast", "delivered",
                                                1, 0, 2.4, "表示・反応あり")
        self.assertEqual(delivered.kind_name(), "到達")
        self.assertIn("2号 到達確認: 到達", delivered.summary())
        self.assertIn("表示・反応あり", delivered.summary())
        self.assertIn("2.4 秒", delivered.summary())
        self.assertIn("ブロードキャスト", delivered.summary())
        undelivered = HistoryRecord.make_delivery(PaneID(3), "nudge", "undelivered",
                                                  1, 2, 55.0, "承認待ち")
        self.assertEqual(undelivered.summary(),
                         "3号 到達確認: 未達（承認待ち、注入 1 回、55.0 秒、ナッジ）・再送クリック 2 回")
        decoded = decode(encode_line(delivered))
        self.assertEqual(len(decoded), 1)
        self.assertEqual(decoded[0].kind, "delivery")
        self.assertEqual(decoded[0].payload, delivered.payload)

    def test_markdown_export(self) -> None:
        records = [
            HistoryRecord.make_send([PaneID(1)], "状態は?",
                                    [PaneSendOutcome(PaneID(1), True)]),
            HistoryRecord.make_answer(PaneID(1), 10, "正常です"),
        ]
        md = markdown(records)
        self.assertIn("# multi-muse 履歴", md)
        self.assertIn("1号", md)
        self.assertIn("> 正常です", md)


if __name__ == "__main__":
    unittest.main()
