"""LinkPolicyTests.swift の移植。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core import link_policy
from multimuse.core.link_policy import (NewWindowDecision, classify_muse_page,
                                        decide_new_window, is_auth_host,
                                        is_muse_host)


class LinkPolicyTests(unittest.TestCase):
    def test_nil_or_blank_opens_popup(self) -> None:
        self.assertEqual(decide_new_window(None, False, True),
                         NewWindowDecision.IN_APP_POPUP)
        self.assertEqual(decide_new_window("about:blank", False, True),
                         NewWindowDecision.IN_APP_POPUP)
        self.assertEqual(decide_new_window("about:blank#blocked", False, True),
                         NewWindowDecision.IN_APP_POPUP)
        self.assertEqual(decide_new_window("javascript:void(0)", False, True),
                         NewWindowDecision.IN_APP_POPUP)

    def test_muse_hosts_open_popup(self) -> None:
        self.assertEqual(decide_new_window("https://muse.ai/a/b", False, True),
                         NewWindowDecision.IN_APP_POPUP)
        self.assertEqual(decide_new_window("https://api.muse.ai/x", False, True),
                         NewWindowDecision.IN_APP_POPUP)

    def test_auth_hosts_open_popup(self) -> None:
        for host in ("accounts.google.com", "appleid.apple.com", "github.com",
                     "login.microsoftonline.com", "login.live.com",
                     "www.facebook.com", "discord.com"):
            self.assertEqual(decide_new_window(f"https://{host}/oauth", False, True),
                             NewWindowDecision.IN_APP_POPUP, host)
        self.assertEqual(decide_new_window("https://accounts.google.co.jp/x", False, True),
                         NewWindowDecision.EXTERNAL_BROWSER)

    def test_popup_features_force_popup(self) -> None:
        self.assertEqual(decide_new_window("https://example.com/x", True, True),
                         NewWindowDecision.IN_APP_POPUP)

    def test_external_link_respects_setting(self) -> None:
        self.assertEqual(decide_new_window("https://example.com/x", False, True),
                         NewWindowDecision.EXTERNAL_BROWSER)
        self.assertEqual(decide_new_window("https://example.com/x", False, False),
                         NewWindowDecision.IN_APP_POPUP)

    def test_host_predicates(self) -> None:
        self.assertTrue(is_muse_host("muse.ai"))
        self.assertTrue(is_muse_host("WWW.Muse.AI"))
        self.assertTrue(is_muse_host("cdn.muse.ai"))
        self.assertFalse(is_muse_host("muse.ai.evil.com"))
        self.assertFalse(is_muse_host("notmuse.ai"))
        self.assertTrue(is_auth_host("github.com"))
        self.assertTrue(is_auth_host("accounts.google.com"))
        self.assertFalse(is_auth_host("evil.com"))

    def test_classify_muse_page(self) -> None:
        """遷移途中の about:blank やホストのない URL は判定不能（再試行対象）。"""
        self.assertEqual(classify_muse_page("https://muse.ai/chat"),
                         link_policy.MusePageCheck.MUSE)
        self.assertEqual(classify_muse_page("https://accounts.google.com/o/oauth2"),
                         link_policy.MusePageCheck.NOT_MUSE)
        self.assertEqual(classify_muse_page("about:blank"),
                         link_policy.MusePageCheck.UNKNOWN)
        self.assertEqual(classify_muse_page("ABOUT:blank"),
                         link_policy.MusePageCheck.UNKNOWN)
        self.assertEqual(classify_muse_page(""), link_policy.MusePageCheck.UNKNOWN)
        self.assertEqual(classify_muse_page(None), link_policy.MusePageCheck.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
