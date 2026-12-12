"""ResponseExtractorTests.swift の移植 + 正規化の追加ケース。"""

import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core.extract import normalize, parse_extraction, quoted_relay


class ResponseExtractorTests(unittest.TestCase):
    def test_parse_success_normalizes_text(self) -> None:
        r = parse_extraction('{"ok":true,"text":"回答です。\\n\\n\\n\\n続き。",'
                            '"selector":"[data-role=assistant]","reason":null}')
        self.assertTrue(r.ok)
        self.assertEqual(r.text, "回答です。\n\n\n続き。")
        self.assertEqual(r.selector, "[data-role=assistant]")

    def test_parse_failure_keeps_reason(self) -> None:
        r = parse_extraction('{"ok":false,"text":null,"selector":null,'
                            '"reason":"no-candidate"}')
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "no-candidate")
        self.assertIsNone(r.text)

    def test_parse_garbage_fails(self) -> None:
        self.assertFalse(parse_extraction("!!!").ok)

    def test_parse_empty_text_is_failure(self) -> None:
        r = parse_extraction('{"ok":true,"text":"  \\n ","selector":"p"}')
        self.assertFalse(r.ok, "空テキストは成功とみなさない")
        self.assertEqual(r.reason, "empty-text")

    def test_quoted_relay_format(self) -> None:
        out = quoted_relay("1 行目\n2 行目", "1号",
                           datetime(2026, 1, 2, 3, 4, 5))
        self.assertIn("【転送】1号 の回答", out)
        self.assertIn("> 1 行目", out)
        self.assertIn("> 2 行目", out)
        self.assertTrue(out.endswith("（以上、1号 から転送）"))
        self.assertIn("03:04:05", out)

    def test_quoted_relay_empty_lines(self) -> None:
        out = quoted_relay("a\n\nb", "2号", datetime.now())
        self.assertIn("> a\n>\n> b", out)

    def test_normalize_variants(self) -> None:
        # 行の中の空白は保存し、空行 3 連続以上は 2 に圧縮、両端はトリム（Swift 版と同じ挙動）
        self.assertEqual(normalize("  x  \n\n\n\n\n y \n\n\n"), "x  \n\n\n y")
        self.assertEqual(normalize("\n\n"), "")
        self.assertEqual(normalize("a\n  \nb"), "a\n\nb")
        self.assertEqual(normalize("一行のみ"), "一行のみ")


if __name__ == "__main__":
    unittest.main()
