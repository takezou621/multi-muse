"""クォーラム比較（新規機能、設計 §5.5）のテスト。閾値を固定して回帰を防ぐ。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core.quorum import compare_answers, normalize_for_compare, similarity
from multimuse.panes import PaneID


class SimilarityTests(unittest.TestCase):
    def test_short_texts_require_exact_match(self) -> None:
        self.assertEqual(similarity("問題なし", "問題なし"), 1.0)
        self.assertEqual(similarity("問題なし", "問題あり"), 0.0,
                         "短文は完全一致だけを一致とする")

    def test_fold_fullwidth_and_punctuation(self) -> None:
        self.assertEqual(normalize_for_compare("Ａｂｃ　１２３！"),
                         normalize_for_compare("abc 123!"))
        self.assertEqual(normalize_for_compare("「引用」の、テスト。"),
                         normalize_for_compare("引用のテスト"))

    def test_long_texts_use_sequence_ratio(self) -> None:
        a = "この実装は保存時に一時ファイルへ書き出したあとrenameで置き換える原子的書込を採用しています"
        b = "この実装は保存時に一時ファイルへ書き出したあとrenameで置き換える原子的書込を採用しています。"
        self.assertGreaterEqual(similarity(a, b), 0.8)
        c = ("まったく別の話題として、今日の天気は晴れで、散歩に最適な気候でした。"
             "そちらの調子はいかがですか、最近寒いですか。")
        self.assertLess(similarity(a, c), 0.5)


class QuorumTests(unittest.TestCase):
    def test_fewer_than_two_answers_is_undecided(self) -> None:
        result = compare_answers({PaneID(1): "問題なし"})
        self.assertFalse(result.decided)
        self.assertIn("判定不能", result.summary)

    def test_unanimous(self) -> None:
        result = compare_answers({PaneID(1): "問題なし", PaneID(2): "問題なし",
                                  PaneID(3): "問題なし", PaneID(4): "問題なし"})
        self.assertTrue(result.decided)
        self.assertIn("多数一致 4/4", result.summary)
        self.assertEqual(result.dissenters, [])

    def test_majority_with_dissenter(self) -> None:
        result = compare_answers({
            PaneID(1): "完了しました。テストは全て通っています。",
            PaneID(2): "完了しました。テストは全て通っています。",
            PaneID(4): "完了しました。テストは全て通っています。",
            PaneID(3): "失敗しています。ログを確認してください。",
        })
        self.assertIn("多数一致 3/4", result.summary)
        self.assertIn("相違", result.summary)
        self.assertIn("3号", result.summary.split("相違: ")[1])

    def test_split_opinions(self) -> None:
        result = compare_answers({
            PaneID(1): "問題なし。継続してください。",
            PaneID(2): "問題なし。継続してください。",
            PaneID(3): "重大な問題があります。停止してください。",
            PaneID(4): "重大な問題があります。停止してください。",
        })
        self.assertIn("意見が割れています", result.summary)

    def test_clusters_are_grouped(self) -> None:
        result = compare_answers({
            PaneID(1): "はい、承認します。この方針で進めます。",
            PaneID(2): "はい、承認します。この方針で進めます。",
            PaneID(3): "いいえ、反対します。別の案を検討すべきです。",
        })
        self.assertEqual(len(result.clusters), 2)
        self.assertEqual(len(result.largest.members), 2)


if __name__ == "__main__":
    unittest.main()
