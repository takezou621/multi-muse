"""crash_report（異常レポートの純粋ロジック）の単体テスト。

機密が含まれないこと（トークン入り URL はホスト名だけ、絶対パスは ~ 置換）を
重点的に検証する。
"""

import json
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core import crash_report as cr
from multimuse.core.crash_report import (KIND_CRASH_LOOP, KIND_UNCAUGHT,
                                         KIND_WEB_PROCESS, CrashReport)


def _report(**overrides) -> CrashReport:
    # tz 付き UTC を渡す（build の astimezone() は引数が naive だとローカル tz を
    # 付けるため、タイムゾーン非依存の期待値が必要なテストでは UTC を明示する）
    kwargs = dict(
        kind=KIND_WEB_PROCESS,
        occurred_at=datetime(2026, 12, 13, 10, 30, 0, 123000, tzinfo=timezone.utc),
        app_version="0.1.0",
        platform=cr.PLATFORM_OMARCHY,
        os_version="Omarchy 260000",
        engine_version="WebKitGTK 2.48.0",
        pane=1,
        reason="crashed",
        url="https://muse.ai/chat?token=SECRET&session=abc",
    )
    kwargs.update(overrides)
    return cr.build(**kwargs)


class HostOfTests(unittest.TestCase):
    def test_token_url_yields_host_only(self) -> None:
        self.assertEqual(
            cr.host_of("https://muse.ai/chat?token=SECRET&session=abc"), "muse.ai")

    def test_port_and_path_dropped(self) -> None:
        self.assertEqual(cr.host_of("http://example.com:8080/a/b#frag"), "example.com")

    def test_non_http_is_dropped(self) -> None:
        self.assertEqual(cr.host_of("file:///home/user/secret.txt"), "")
        self.assertEqual(cr.host_of(""), "")
        self.assertEqual(cr.host_of("not a url"), "")


class SanitizeTests(unittest.TestCase):
    def test_replace_home(self) -> None:
        text = "File \"/home/kawai/dev/multi-muse/app.py\", line 3"
        out = cr.replace_home(text, home="/home/kawai")
        self.assertNotIn("/home/kawai", out)
        self.assertIn("~/dev/multi-muse/app.py", out)

    def test_replace_home_default_uses_expanduser(self) -> None:
        self.assertNotIn(str(Path.home()), cr.replace_home(str(Path.home()) + "/x"))

    def test_replace_home_boundary_does_not_corrupt_similar_paths(self) -> None:
        # /home/user2 の一部として /home/user を誤置換しない
        out = cr.replace_home("/home/user2/x /home/user/y", home="/home/user")
        self.assertIn("/home/user2/x", out)
        self.assertIn("~/y", out)

    def test_replace_home_data_volume_variant(self) -> None:
        # macOS のデータボリューム経由のパスもホームとみなして ~ に置換する
        out = cr.replace_home("/System/Volumes/Data/Users/kawai/Library/log",
                              home="/Users/kawai")
        self.assertEqual(out, "~/Library/log")

    def test_replace_username_masks_email_and_standalone(self) -> None:
        text = "owner=kawai@corp.example and kawai logged in"
        out = cr.replace_username(text, user="kawai")
        self.assertNotIn("kawai@corp.example", out)
        self.assertIn("[user]@corp.example", out)
        self.assertIn("[user] logged in", out)
        # user / root は一般的な語なので置換しない
        self.assertEqual(cr.replace_username("user=root", user="user"), "user=root")

    def test_replace_username_masks_host_and_hyphen_suffixes(self) -> None:
        # 後方境界に . や - が続く場合も置換する（ホスト名・マシン名の取りこぼし防止）
        text = "host kawai.local kawai-laptop kawai.taro@example.com"
        out = cr.replace_username(text, user="kawai")
        self.assertNotIn("kawai", out)
        self.assertEqual(out, "host [user].local [user]-laptop [user].taro@example.com")

    def test_sanitize_shortens_url_and_masks_secrets(self) -> None:
        text = cr.sanitize_text(
            "GET https://api.example.com/v1?token=SECRET\n"
            "Authorization: Bearer TOK_123\n"
            "cookie=abc123", home="/home/testuser", user="testuser")
        self.assertNotIn("SECRET", text)
        self.assertNotIn("TOK_123", text)
        self.assertNotIn("abc123", text)
        self.assertIn("https://api.example.com", text)
        self.assertIn("[MASKED]", text)

    def test_sanitize_masks_quoted_json_and_dict_keys(self) -> None:
        # JSON / dict 形式（キー直後にクォートがある形式）の資格情報キーもマスクする
        text = cr.sanitize_text(
            '{"password": "hunter2", "token": "SECRET", "cookie": "sid=xyz"}\n'
            "{'token': 'abc', 'api_key': 'KEY-VALUE'}\n"
            '"authorization": "Bearer XYZ"', home="/home/testuser", user="testuser")
        self.assertNotIn("hunter2", text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("sid=xyz", text)
        self.assertNotIn("abc", text)
        self.assertNotIn("KEY-VALUE", text)
        self.assertNotIn("XYZ", text)
        # キー名自体はデバッグ用に残る
        self.assertIn('"password"', text)
        self.assertIn("[MASKED]", text)

    def test_clip_appends_marker(self) -> None:
        clipped = cr.clip("a" * 100, 10)
        self.assertTrue(clipped.startswith("a" * 10))
        self.assertIn("切り詰め", clipped)
        self.assertLess(len(clipped), 40)

    def test_clip_short_text_untouched(self) -> None:
        self.assertEqual(cr.clip("短いテキスト", 100), "短いテキスト")

    def test_build_sanitizes_traceback_and_url(self) -> None:
        tb = (
            "Traceback (most recent call last):\n"
            '  File "/home/kawai/secret/x.py", line 3, in send\n'
            '  requests.post("https://api.example.com/v1/chat?token=SECRET&sid=abc"\n'
            '  headers={"Authorization": "Bearer TOK_SECRET"}\n'
            '  owner=kawai@corp.example password=hunter2\n'
            '  log at "/System/Volumes/Data/Users/kawai/Library/log.txt"\n'
        )
        report = _report(traceback_text=tb, home="/home/kawai", user="kawai")
        text = cr.markdown(report)
        # トレースバック内の URL クエリトークン・資格情報・ユーザー名・ホームパスが
        # 本文（トレースバック + 併記 JSON）に出ないこと
        self.assertNotIn("/home/kawai", text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("TOK_SECRET", text)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("kawai@corp.example", text)
        self.assertIn("https://api.example.com", text)
        self.assertIn("[MASKED]", text)
        self.assertIn("[user]", text)
        self.assertEqual(report.url_host, "muse.ai")


class MarkdownJsonTests(unittest.TestCase):
    def test_markdown_contains_expected_fields(self) -> None:
        text = cr.markdown(_report(restarts=5))
        self.assertIn("発生日時", text)
        self.assertIn("0.1.0", text)
        self.assertIn("Omarchy", text)
        self.assertIn("ペイン: 1", text)
        self.assertIn("crashed", text)
        self.assertIn("再読込", text)
        self.assertIn("```json", text, "JSON を併記する")

    def test_markdown_has_no_secrets(self) -> None:
        # URL のトークンは落とし、ホームの絶対パスは ~ になる。
        # （トレースバック本文の内容自体は残す: デバッグに必要なため）
        report = _report(traceback_text='File "/home/kawai/secret/x.py", line 3',
                         home="/home/kawai", user="kawai",
                         media_disabled_reason="/home/kawai 配下の判定")
        text = cr.markdown(report)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("/home/kawai", text)
        self.assertIn("muse.ai", text)
        self.assertIn("~/secret/x.py", text)

    def test_markdown_fence_not_broken_by_backticks(self) -> None:
        # トレースバックに ``` が混ざってもコードブロックを壊さない（フェンスを
        # 本文中の最長連続より長くする）。フェンス行は偶数個で閉じる。
        report = _report(traceback_text='ValueError: ``` nested ```\n  File "x.py"')
        text = cr.markdown(report)
        fence_lines = [line for line in text.splitlines()
                       if re.match(r"^`{3,}", line)]
        self.assertGreaterEqual(len(fence_lines), 2)
        self.assertEqual(len(fence_lines) % 2, 0, "フェンスは必ず閉じる")
        self.assertTrue(text.rstrip().endswith("`"), "本文は閉じフェンスで終わる")

    def test_clip_markdown_closes_open_fence(self) -> None:
        text = "head\n```json\n" + "x" * 5000
        out = cr.clip_markdown(text, 100)
        self.assertIn("切り詰め", out)
        self.assertTrue(out.rstrip().endswith("```"), "開いたコードブロックを閉じる")
        # 切り詰めない場合はそのまま
        self.assertEqual(cr.clip_markdown(text, 99999), text)

    def test_clip_markdown_nested_shorter_fence_does_not_close(self) -> None:
        # 本文内の行頭フェンス（外側より短い）で偶奇が逆転しない
        # （CommonMark: 開いているフェンスより長いフェンス行でのみ閉じる）
        text = "head\n````\n```\n" + "x" * 5000
        out = cr.clip_markdown(text, 20)
        self.assertTrue(out.rstrip().endswith("````"),
                        "外側の 4 連フェンスのまま開いているので 4 連で閉じる")

    def test_clip_markdown_already_closed_by_longer_fence(self) -> None:
        # 本文内でより長いフェンスで閉じているなら、閉じフェンスを補わない
        text = "head\n```\nA\n`````\nB\n" + "y" * 5000
        out = cr.clip_markdown(text, 20)
        self.assertFalse(out.rstrip().endswith("`"), "閉じた後は補わない")
        self.assertIn("切り詰め", out)

    def test_json_roundtrip(self) -> None:
        report = _report()
        doc = json.loads(cr.json_text(report))
        self.assertEqual(doc["kind"], KIND_WEB_PROCESS)
        self.assertEqual(doc["url_host"], "muse.ai")
        self.assertIsNone(doc["traceback"])

    def test_exception_report_includes_stack_frames_not_message(self) -> None:
        # 未捕捉例外は例外メッセージ（会話内容等を含みうる）を含めず、
        # スタックフレームだけをレポートする。メッセージは文字列連結で作り、
        # ソース行（format_tb が表示する）に現れないようにする。
        secret_message = "le" + "aked" + "-message-token"
        try:
            raise ValueError(secret_message)
        except ValueError as e:
            import traceback
            tb = traceback.format_tb(e.__traceback__)
        report = _report(kind=KIND_UNCAUGHT, pane=None, reason="ValueError",
                         url="", traceback_text="".join(tb))
        text = cr.markdown(report)
        self.assertNotIn(secret_message, text, "例外メッセージは含めない")
        self.assertNotIn("ValueError: ", text, "format_exception 形式の行は含めない")
        self.assertIn("test_crash_report", text, "スタックフレームは含める")

    def test_reason_is_clipped(self) -> None:
        long_reason = "x" * 500
        report = _report(reason=long_reason)
        self.assertLessEqual(len(report.reason), 220)
        self.assertTrue(report.reason.startswith("x" * 200))


class FilenameTests(unittest.TestCase):
    def test_stem_format(self) -> None:
        stem = cr.filename_stem(_report())
        self.assertTrue(stem.startswith("crash-20261213-103000-123-"))
        self.assertIn("web-process-terminated", stem)
        self.assertIn("pane1", stem)

    def test_stem_sanitizes_kind(self) -> None:
        stem = cr.filename_stem(_report(kind="weird/kind name"))
        self.assertNotIn("/", stem)
        self.assertNotIn(" ", stem)

    def test_stem_orders_by_time(self) -> None:
        early = cr.filename_stem(_report(
            occurred_at=datetime(2026, 12, 13, 9, 0, 0, tzinfo=timezone.utc)))
        late = cr.filename_stem(_report(
            occurred_at=datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)))
        self.assertLess(early, late)

    def test_stem_uses_utc_for_equivalent_instants(self) -> None:
        # 同一時刻でもタイムゾーン表記が違えば同じ stem になる（UTC で整形）
        utc = cr.filename_stem(_report(
            occurred_at=datetime(2026, 12, 13, 10, 30, 0, 123000,
                                 tzinfo=timezone.utc)))
        tokyo = cr.filename_stem(_report(
            occurred_at=datetime(2026, 12, 13, 19, 30, 0, 123000,
                                 tzinfo=timezone(timedelta(hours=9)))))
        self.assertEqual(utc, tokyo)


class PruneTests(unittest.TestCase):
    def test_keep_newest(self) -> None:
        stems = [f"crash-20261213-0000{i:02d}-00-web-process-terminated-pane1"
                 for i in range(25)]
        targets = cr.prune_targets(stems, keep=20)
        self.assertEqual(len(targets), 5)
        # 削除対象は最も古い 5 件（誤って新しい方を消しても通らない厳密検証）
        self.assertEqual(set(targets), set(stems[:5]))

    def test_under_limit_returns_empty(self) -> None:
        self.assertEqual(cr.prune_targets(["a", "b"], keep=20), [])
        self.assertEqual(cr.prune_targets([], keep=20), [])

    def test_duplicates_deduplicated(self) -> None:
        self.assertEqual(cr.prune_targets(["x", "x", "y"], keep=1), ["x"])


class SuppressionTests(unittest.TestCase):
    def test_first_send_allowed(self) -> None:
        self.assertTrue(cr.should_send({}, KIND_WEB_PROCESS, 1, now=1000.0))

    def test_second_send_within_window_suppressed(self) -> None:
        last: dict[str, float] = {}
        cr.mark_sent(last, KIND_WEB_PROCESS, 1, now=1000.0)
        self.assertFalse(cr.should_send(last, KIND_WEB_PROCESS, 1, now=1000.0 + 599))
        self.assertTrue(cr.should_send(last, KIND_WEB_PROCESS, 1, now=1000.0 + 600))

    def test_other_pane_not_suppressed(self) -> None:
        last: dict[str, float] = {}
        cr.mark_sent(last, KIND_WEB_PROCESS, 1, now=1000.0)
        self.assertTrue(cr.should_send(last, KIND_WEB_PROCESS, 2, now=1000.0 + 1))

    def test_other_kind_not_suppressed(self) -> None:
        last: dict[str, float] = {}
        cr.mark_sent(last, KIND_WEB_PROCESS, 1, now=1000.0)
        self.assertTrue(cr.should_send(last, KIND_CRASH_LOOP, 1, now=1000.0 + 1))

    def test_none_pane_uses_pane0_key(self) -> None:
        last: dict[str, float] = {}
        cr.mark_sent(last, KIND_UNCAUGHT, None, now=100.0)
        self.assertIn(f"{KIND_UNCAUGHT}:pane0", last)
        self.assertFalse(cr.should_send(last, KIND_UNCAUGHT, None, now=101.0))


class TitleTests(unittest.TestCase):
    def test_title_format(self) -> None:
        report = _report()
        self.assertEqual(
            cr.issue_title(report),
            "[crash-report] Omarchy pane1 web-process-terminated (crashed)")

    def test_title_has_no_internal_codename(self) -> None:
        title = cr.issue_title(_report(kind=KIND_UNCAUGHT, pane=None,
                                       reason="ValueError"))
        self.assertNotIn("号", title)
        self.assertNotIn("1号", title)
        self.assertEqual(
            title, "[crash-report] Omarchy uncaught-exception (ValueError)")


if __name__ == "__main__":
    unittest.main()
