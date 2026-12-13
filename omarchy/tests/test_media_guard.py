"""media_guard（メディアシンク要素の判定）の単体テスト。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core.media_guard import (INSTALL_HINT, MediaGuardResult,
                                        REQUIRED_ELEMENTS, evaluation_failed,
                                        evaluate)


class MediaGuardTests(unittest.TestCase):
    def test_all_present_enables_media(self) -> None:
        result = evaluate({name: True for name in REQUIRED_ELEMENTS})
        self.assertTrue(result.enabled)
        self.assertEqual(result.missing, ())
        self.assertIsNone(result.reason)

    def test_missing_good_disables_with_reason(self) -> None:
        # gst-plugins-good 未導入の実測パターン: autoaudiosink が無い
        result = evaluate({"autoaudiosink": False, "autovideosink": True})
        self.assertFalse(result.enabled)
        self.assertEqual(result.missing, ("autoaudiosink",))
        self.assertIn("autoaudiosink", result.reason)
        self.assertIn("gst-plugins-good", result.reason)
        self.assertIn("sudo pacman -S --needed", result.reason)

    def test_missing_all_reports_both(self) -> None:
        result = evaluate({})
        self.assertFalse(result.enabled)
        self.assertEqual(result.missing, ("autoaudiosink", "autovideosink"))
        self.assertIn("autoaudiosink", result.reason)
        self.assertIn("autovideosink", result.reason)

    def test_unknown_element_counts_as_missing(self) -> None:
        # 判定結果にキーが無い場合は安全側（欠落扱い）
        result = evaluate({"autoaudiosink": True})
        self.assertFalse(result.enabled)
        self.assertEqual(result.missing, ("autovideosink",))

    def test_extra_keys_are_ignored(self) -> None:
        result = evaluate({"autoaudiosink": True, "autovideosink": True,
                           "osxaudiosink": True})
        self.assertTrue(result.enabled)

    def test_evaluation_failed_is_safe_side(self) -> None:
        result = evaluation_failed()
        self.assertFalse(result.enabled, "判定失敗時は安全側（無効）に倒す")
        self.assertTrue(result.reason)

    def test_install_hint_matches_pacman_command(self) -> None:
        self.assertIn("gst-plugins-good", INSTALL_HINT)
        self.assertIn("gst-plugins-base", INSTALL_HINT)
        self.assertIn("gst-plugins-bad", INSTALL_HINT)

    def test_result_is_immutable(self) -> None:
        result = evaluate({})
        with self.assertRaises(Exception):
            result.enabled = True  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
