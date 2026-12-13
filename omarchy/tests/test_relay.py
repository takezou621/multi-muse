"""any-to-any 中継（multimuse-ctl relay / RelayWorker）のテスト。gi 不要・実 GitHub には触れない。

test_control と同じ実 Coordinator + 模擬ペインのアプリに、メモリ上の GitHub（_FakeGitHub）を
gh ランナーとして差し込み、送信側 CLI（ctl.run）→ 専用 Issue → アプリのポーリング →
注入・到達確認・返信回収 → 結果コメント → 送信側の回収までを通しで検証する。
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

OMARCHY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(OMARCHY))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_control import _AppCase, _panes  # noqa: E402

from multimuse import ctl  # noqa: E402
from multimuse.control import protocol as P  # noqa: E402
from multimuse.control import relay_wire as W  # noqa: E402
from multimuse.control import relay_worker as RW  # noqa: E402

REPO = "takezou621/muse-coord"


class _GhFailure(Exception):
    pass


class _FakeGitHub:
    """gh api の呼び出しをメモリ上の Issue / コメントで処理する（スレッド安全）。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.issues: list[dict] = [{"number": 1, "title": "無関係な Issue"},
                                   {"number": 2, "title": W.RELAY_ISSUE_TITLE,
                                    "pull_request": {}}]   # PR は対象外
        self.comments: dict[int, list[dict]] = {}
        self.next_comment_id = 1000
        self.fail: str | None = None   # None / "missing" / "auth" / "failed"
        self.calls: list[tuple[str, str]] = []

    def __call__(self, args: list, stdin):
        with self.lock:
            if self.fail == "missing":
                raise W.GhError("missing", "gh CLI が見つかりません")
            if self.fail == "auth":
                return W.GhOutput(4, "", "To get started with GitHub CLI, please run:  gh auth login")
            if self.fail == "failed":
                return W.GhOutput(1, "", "error connecting to api.github.com")
            assert args[:2] == ["api", "-X"], args
            method, path = args[2], args[5]
            body = json.loads(stdin) if stdin else None
            self.calls.append((method, path))
            try:
                return W.GhOutput(0, json.dumps(self._route(method, path, body)), "")
            except _GhFailure as e:
                return W.GhOutput(1, "", str(e))

    @staticmethod
    def _state(issue: dict) -> str:
        return issue.get("state", "open")

    def _route(self, method: str, path: str, body):
        url = urlsplit(path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = url.path.split("/")
        if method == "GET" and url.path == "search/issues":
            # GitHub と同じく is:open が無ければ閉じた Issue も返す
            items = [i for i in self.issues
                     if "is:open" not in q.get("q", "") or self._state(i) == "open"]
            return {"items": self._page(items, q)}
        if parts[:3] == ["repos", "takezou621", "muse-coord"]:
            rest = parts[3:]
            if rest == ["issues"] and method == "GET":
                state = q.get("state", "open")
                return self._page([i for i in self.issues
                                   if state == "all" or self._state(i) == state], q)
            if rest == ["issues"] and method == "POST":
                number = max(i["number"] for i in self.issues) + 1
                self.issues.append({"number": number, "title": body["title"], "state": "open"})
                return {"number": number}
            if len(rest) == 2 and rest[0] == "issues" and method == "GET":
                issue = next((i for i in self.issues if i["number"] == int(rest[1])), None)
                if issue is None:
                    raise _GhFailure("gh: Not Found (HTTP 404)")
                return dict(issue, state=self._state(issue))
            if len(rest) == 3 and rest[0] == "issues" and rest[2] == "comments":
                number = int(rest[1])
                if number not in [i["number"] for i in self.issues]:
                    raise AssertionError(f"unknown issue {number}")
                if method == "POST":
                    return self._add(number, body["body"])
                items = [c for c in self.comments.get(number, [])
                         if "since" not in q or c["updated_at"] >= q["since"]]
                return self._page(items, q)
        raise AssertionError(f"未対応の呼び出し: {method} {path}")

    @staticmethod
    def _page(items: list, q: dict) -> list:
        per_page, page = int(q.get("per_page", 30)), int(q.get("page", 1))
        return items[(page - 1) * per_page: page * per_page]

    def _add(self, issue: int, body: str, created_at: datetime | None = None) -> dict:
        ts = W.github_time(created_at or datetime.now(timezone.utc))
        self.next_comment_id += 1
        c = {"id": self.next_comment_id, "body": body, "created_at": ts, "updated_at": ts,
             "html_url": f"https://github.com/{REPO}/issues/{issue}#issuecomment-"
                         f"{self.next_comment_id}"}
        self.comments.setdefault(issue, []).append(c)
        return c

    # テストから直接操作する
    def queue_issue(self) -> int | None:
        """open な中継キューのうち最小番号。"""
        with self.lock:
            return next((i["number"] for i in sorted(self.issues, key=lambda i: i["number"])
                         if i["title"] == W.RELAY_ISSUE_TITLE and "pull_request" not in i
                         and self._state(i) == "open"), None)

    def close_issue(self, number: int) -> None:
        with self.lock:
            next(i for i in self.issues if i["number"] == number)["state"] = "closed"

    def add_comment(self, body: str, created_at: datetime | None = None) -> dict:
        with self.lock:
            return self._add(self.queue_issue(), body, created_at)

    def markers(self, kind: str) -> list[dict]:
        with self.lock:
            return [payload for cs in self.comments.values() for c in cs
                    for k, payload in W.parse_markers(c["body"]) if k == kind]


def _request_comment(frm=2, to=(3,), text="こんにちは", wait=15, rid=None) -> str:
    payload = {"v": 1, "id": rid or f"req-{time.monotonic_ns()}", "from": frm,
               "to": list(to), "text": text, "wait": wait}
    return "```multimuse-relay\n" + json.dumps(payload, ensure_ascii=False) + "\n```"


class _RelayCase(_AppCase):
    def setUp(self) -> None:
        super().setUp()
        self.gh = _FakeGitHub()
        self.logs: list[str] = []
        for module, name, value in ((ctl, "RELAY_POLL_SECONDS", 0.1),
                                    (W, "RESULT_GRACE_SECONDS", 5.0)):
            self.addCleanup(setattr, module, name, getattr(module, name))
            setattr(module, name, value)

    def start_relay(self, env=None):
        handle = self.lt.call(lambda: RW.start_relay(
            self.server.service, self.base / "state", env=env or {}, runner=self.gh,
            poll_interval=0.1, busy_retry_seconds=0.2, log=self.logs.append))
        self.assertIsNotNone(handle)
        self.worker, self.task = handle
        self.addCleanup(lambda: self.lt.call(self.task.cancel))
        self.wait_until(lambda: self.gh.queue_issue() is not None, "Issue の作成")
        return self.worker

    def wait_until(self, cond, what: str, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while not cond():
            if time.monotonic() > deadline:
                self.fail(f"{what} を待ちきれませんでした: {self.logs}")
            time.sleep(0.05)

    def relay(self, *args, stdin=None):
        """送信側 CLI（ctl.main）を、ローカルソケットなしでこのスレッドから実行する。"""
        import contextlib
        import io
        out = io.StringIO()
        old_stdin = sys.stdin
        if stdin is not None:
            sys.stdin = io.StringIO(stdin)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                sub = args if args[:1] == ("result",) else ("send", *args)
                code = ctl.main(["relay", *sub], gh_runner=self.gh)
        finally:
            sys.stdin = old_stdin
        data = json.loads(out.getvalue())
        self.assertEqual(data["exit_code"], code, data)
        return code, data


class RelayFlowTests(_RelayCase):
    def test_any_to_any_from_every_origin(self) -> None:
        """1〜4 号のそれぞれが起点になって他の号へ届き、反応と返信が送信側に戻る。"""
        self.start_app(_panes())
        self.start_relay()
        issue = self.gh.queue_issue()
        self.assertEqual(issue, 3)   # 無関係な Issue と同名の PR は使わず、新規作成した
        for frm in (1, 2, 3, 4):
            others = [n for n in (1, 2, 3, 4) if n != frm]
            started = time.monotonic()
            code, out = self.relay("--from", str(frm), "--to", ",".join(map(str, others)),
                                   "--wait", "15", f"{frm}号の進捗確認")
            self.assertEqual(code, P.EXIT_OK, out)
            self.assertLess(time.monotonic() - started, 60)
            data = out["data"]
            self.assertEqual(data["status"], "completed")
            self.assertEqual(data["issue"], issue)
            self.assertEqual(data["from"], frm)
            self.assertFalse(data["wait_timed_out"])
            for n in others:
                pane = data["panes"][str(n)]
                self.assertEqual(pane["phase"], "replied", pane)
                self.assertTrue(pane["delivered"])
                self.assertIsNotNone(pane["reacted_at"])
                self.assertEqual(pane["reply"], f"REPLY:[{frm}号から] {frm}号の進捗確認")
                self.assertIsNone(pane["undelivered_reason"])
        # 各ペインには他の 3 者からの 3 通だけが、送信者表示つき・下書き保護つきで届いた
        for n, pane in self.panes.items():
            self.assertEqual(sorted(t for t, _ in pane.inject_calls),
                             sorted(f"[{f}号から] {f}号の進捗確認" for f in (1, 2, 3, 4) if f != n))
            self.assertTrue(all(require_empty for _, require_empty in pane.inject_calls))
        # 送信者ペインへ返信を注入しない（返信は結果コメント経由）
        self.assertEqual(len(self.gh.markers(W.RESULT_KIND)), 4)
        # 制御 API のジョブとしても見える（multimuse-ctl status の active_job_id など）
        self.assertEqual(len(self.server.service.jobs), 12)

    def test_stdin_and_self_excluded_and_result_lookup(self) -> None:
        self.start_app(_panes())
        self.start_relay()
        code, out = self.relay("--from", "2", "--to", "2,3", "--stdin", "--wait", "15",
                               stdin='複数行\n```\n"引用"')
        self.assertEqual(code, P.EXIT_OK, out)
        self.assertEqual(out["data"]["to"], [3])   # 送信者自身は宛先から除く
        self.assertEqual(out["data"]["panes"]["3"]["reply"], 'REPLY:[2号から] 複数行\n```\n"引用"')
        self.assertEqual(self.panes[2].inject_calls, [])
        code, again = self.relay("result", out["data"]["relay_id"])
        self.assertEqual(code, P.EXIT_OK)
        self.assertEqual(again["data"]["panes"], out["data"]["panes"])

    def test_undelivered_reason_is_reported(self) -> None:
        self.start_app(_panes({3: {"draft": "書きかけ"}}))
        self.start_relay()
        code, out = self.relay("--from", "1", "--to", "2,3", "--wait", "15", "確認")
        self.assertEqual(code, P.EXIT_PARTIAL, out)
        pane3 = out["data"]["panes"]["3"]
        self.assertEqual(pane3["phase"], "undelivered")
        self.assertEqual(pane3["undelivered_reason"], "draftPresent")
        self.assertEqual(self.panes[3].draft, "書きかけ")

    def test_busy_target_is_rejected_after_retry(self) -> None:
        self.start_app(_panes({3: {"gen_seconds": 30}}))
        self.start_relay()
        code, local = self.ctl("send", "--to", "3", "長い作業", "--wait", "10",
                               "--wait-for", "delivery")
        self.assertEqual(code, P.EXIT_OK, local)   # 3 号は生成中（返信待ち）のまま
        self.addCleanup(setattr, W, "MIN_WAIT_SECONDS", W.MIN_WAIT_SECONDS)
        W.MIN_WAIT_SECONDS = 1.0
        code, out = self.relay("--from", "2", "--to", "3", "--wait", "1", "割り込み")
        self.assertEqual(code, P.EXIT_REJECTED, out)
        self.assertEqual(out["data"]["panes"]["3"]["phase"], W.BUSY_REJECTED)
        self.assertEqual(out["data"]["panes"]["3"]["error"]["code"], "PANE_BUSY")
        self.assertEqual([t for t, _ in self.panes[3].inject_calls], ["長い作業"])


class RelayRobustnessTests(_RelayCase):
    def _settle(self, seconds: float = 0.6) -> None:
        time.sleep(seconds)   # ワーカーが数回ポーリングする時間

    def test_duplicate_ids_are_ignored_even_after_restart(self) -> None:
        self.start_app(_panes())
        worker = self.start_relay()
        body = _request_comment(frm=4, to=(2,), rid="dup-0001-abcd")
        self.gh.add_comment(body)
        self.gh.add_comment(body)   # 同じ id の再投稿
        self.wait_until(lambda: len(self.gh.markers(W.RESULT_KIND)) == 1, "結果コメント")
        self._settle()
        self.assertEqual(len(self.panes[2].inject_calls), 1)
        self.assertEqual(len(self.gh.markers(W.RESULT_KIND)), 1)
        # 再起動（状態ファイルから処理済み id と Issue 番号を読む）しても再注入しない
        self.lt.call(self.task.cancel)
        state = json.loads((self.base / "state" / RW.STATE_FILE_NAME).read_text())
        self.assertIn("dup-0001-abcd", state["processed"])
        self.assertEqual(state["issue"], self.gh.queue_issue())
        self.assertEqual(stat.S_IMODE(os.stat(self.base / "state" / RW.STATE_FILE_NAME).st_mode),
                         0o600)
        self.assertIsNot(self.start_relay(), worker)
        self._settle()
        self.assertEqual(len(self.panes[2].inject_calls), 1)

    def test_request_with_existing_result_is_not_reprocessed(self) -> None:
        """状態ファイルを失っても、スレッド上に結果がある要求は処理しない。"""
        self.start_app(_panes())
        self.gh.issues.append({"number": 7, "title": W.RELAY_ISSUE_TITLE})
        self.gh.add_comment(_request_comment(frm=1, to=(2,), rid="answered-0001"))
        self.gh.add_comment(W.result_comment({"id": "answered-0001", "status": "completed",
                                              "panes": {}}))
        self.start_relay()
        self._settle()
        self.assertEqual(self.panes[2].inject_calls, [])

    def test_invalid_markers_are_ignored(self) -> None:
        self.start_app(_panes())
        self.start_relay()
        old = datetime.now(timezone.utc) - timedelta(seconds=300)
        for body in (
                "```multimuse-relay\n{これは JSON ではない\n```",
                _request_comment(frm=5, to=(2,)),
                _request_comment(frm=2, to=(2,)),                 # 自分宛てのみ
                _request_comment(frm=1, to=(2, 2)),
                _request_comment(frm=1, to=(2,), text="x" * (W.MAX_TEXT_CHARS + 1)),
                _request_comment(frm=1, to=(2,), wait=10_000),
                _request_comment(frm=1, to=(2,), rid="bad id!"),
                _request_comment(frm=1, to=(2,), text="   "),
                # 結果マーカーは要求として扱わない
                "```multimuse-result\n" + json.dumps(
                    {"v": 1, "id": "r-00000001", "from": 1, "to": [2], "text": "x",
                     "wait": 15}) + "\n```",
                "普通のコメント（マーカーなし）",
        ):
            self.gh.add_comment(body)
        # 送信側が諦めた後の古い要求も処理しない
        self.gh.add_comment(_request_comment(frm=1, to=(2,), wait=60, rid="expired-0001"), old)
        self._settle()
        self.assertEqual(self.panes[2].inject_calls, [])
        self.assertEqual(self.gh.markers(W.RESULT_KIND)[1:], [])   # 自分で足した 1 件だけ
        # その後の正しい要求は処理される（ワーカーは止まっていない）
        self.gh.add_comment(_request_comment(frm=1, to=(2,), rid="valid-0001"))
        self.wait_until(lambda: any(r.get("id") == "valid-0001"
                                    for r in self.gh.markers(W.RESULT_KIND)), "結果コメント")
        self.assertEqual([t for t, _ in self.panes[2].inject_calls], ["[1号から] こんにちは"])

    def test_gh_failures_do_not_stop_the_app(self) -> None:
        self.start_app(_panes())
        self.start_relay()
        self.gh.fail = "failed"
        self._settle()
        self.assertFalse(self.task.done())
        self.assertTrue(any("通信に失敗" in line for line in self.logs), self.logs)
        # 同じ失敗はログに 1 回だけ
        self.assertEqual(sum("通信に失敗" in line for line in self.logs), 1)
        # 制御 API は動き続ける
        code, out = self.ctl("ping")
        self.assertEqual(code, P.EXIT_OK, out)
        self.gh.fail = "auth"
        self._settle()
        self.assertFalse(self.task.done())
        # 回復したら、失敗中に投稿された要求も処理する
        self.gh.fail = None
        self.gh.add_comment(_request_comment(frm=3, to=(4,), rid="after-fail-01"))
        self.wait_until(lambda: any(r.get("id") == "after-fail-01"
                                    for r in self.gh.markers(W.RESULT_KIND)),
                        "回復後の結果コメント", timeout=15)
        self.assertTrue(any("回復" in line for line in self.logs))

    def test_missing_gh_disables_relay_only(self) -> None:
        self.start_app(_panes())
        self.gh.fail = "missing"
        handle = self.lt.call(lambda: RW.start_relay(
            self.server.service, self.base / "state", env={}, runner=self.gh,
            poll_interval=0.1, log=self.logs.append))
        worker, task = handle
        self.wait_until(task.done, "ワーカーの終了")
        self.assertIsNone(task.exception())
        self.assertIn("gh", worker.disabled_reason)
        code, out = self.ctl("ping")
        self.assertEqual(code, P.EXIT_OK, out)

    def test_since_cursor_only_moves_forward(self) -> None:
        self.start_app(_panes())
        self.start_relay()
        self.gh.add_comment("普通のコメント")
        self._settle()
        state_file = self.base / "state" / RW.STATE_FILE_NAME
        first = json.loads(state_file.read_text())["since"]
        self._settle()   # 新しいコメントが無い間は据え置く（後退しない）
        self.assertEqual(json.loads(state_file.read_text())["since"], first)
        comment_time = W.parse_github_time(self.gh.comments[self.gh.queue_issue()][0]["created_at"])
        self.assertEqual(W.parse_github_time(first),
                         comment_time - timedelta(seconds=RW.CURSOR_OVERLAP_SECONDS))
        since_args = [parse_qs(urlsplit(p).query).get("since") for _, p in self.gh.calls
                      if p.split("?")[0].endswith("/comments")]
        self.assertEqual(since_args[-1], [first])

    def test_issue_override_skips_search_and_creation(self) -> None:
        self.start_app(_panes())
        self.gh.issues.append({"number": 42, "title": "別名のキュー"})
        handle = self.lt.call(lambda: RW.start_relay(
            self.server.service, self.base / "state", env={W.ENV_ISSUE: "42"},
            runner=self.gh, poll_interval=0.1, log=self.logs.append))
        self.addCleanup(lambda: self.lt.call(handle[1].cancel))
        time.sleep(0.4)
        self.assertFalse(any("search" in path for _, path in self.gh.calls))
        self.assertFalse(any(m == "POST" for m, _ in self.gh.calls))
        self.assertTrue(any("issues/42/comments" in path for _, path in self.gh.calls))


class RelayReviewRegressionTests(_RelayCase):
    def _settle(self, seconds: float = 0.6) -> None:
        time.sleep(seconds)

    def _results_on(self, issue: int) -> list[dict]:
        with self.gh.lock:
            return [payload for c in self.gh.comments.get(issue, [])
                    for k, payload in W.parse_markers(c["body"]) if k == W.RESULT_KIND]

    def test_closed_queue_issue_is_not_reused(self) -> None:
        """閉じた同名 Issue は受信側も送信側も使わない（検索で is:open を要求する）。"""
        self.start_app(_panes())
        self.gh.issues.append({"number": 5, "title": W.RELAY_ISSUE_TITLE, "state": "closed"})
        self.start_relay()
        self.assertEqual(self.gh.queue_issue(), 6)   # 閉じた #5 ではなく新規作成
        self.assertTrue(any("is:open" in parse_qs(urlsplit(p).query).get("q", [""])[0]
                            for _, p in self.gh.calls if p.startswith("search/issues")))
        self.assertEqual(W.GhClient(REPO, self.gh).find_issue(), 6)
        code, out = self.relay("--from", "1", "--to", "2", "--wait", "15", "新しいキュー")
        self.assertEqual(code, P.EXIT_OK, out)
        self.assertEqual(out["data"]["issue"], 6)

    def test_cached_issue_closed_before_restart_is_replaced(self) -> None:
        self.start_app(_panes())
        self.start_relay()
        old = self.gh.queue_issue()
        self.lt.call(self.task.cancel)
        self.gh.close_issue(old)   # ローテーション: 閉じてからアプリを再起動
        calls_before = len(self.gh.calls)
        self.start_relay()
        new = self.gh.queue_issue()
        self.assertNotEqual(new, old)
        # 閉じた Issue は open かを確かめるだけで、コメントを読みに行かない
        self.assertFalse([path for _, path in self.gh.calls[calls_before:]
                          if f"issues/{old}/comments" in path])
        state = json.loads((self.base / "state" / RW.STATE_FILE_NAME).read_text())
        self.assertEqual(state["issue"], new)
        code, out = self.relay("--from", "3", "--to", "4", "--wait", "15", "再起動後")
        self.assertEqual(code, P.EXIT_OK, out)
        self.assertEqual(out["data"]["issue"], new)

    def test_issue_closed_while_running_switches_queue_and_answers_on_origin(self) -> None:
        """稼働中に閉じても再確認で新しいキューへ移る。処理中だった要求の結果は
        要求を読んだ（送信側が見ている）Issue へ返す。"""
        self.addCleanup(setattr, RW, "ISSUE_RECHECK_SECONDS", RW.ISSUE_RECHECK_SECONDS)
        RW.ISSUE_RECHECK_SECONDS = 0.2
        self.start_app(_panes({2: dict(gen_seconds=1.5)}))
        self.start_relay()
        old = self.gh.queue_issue()
        self.gh.add_comment(_request_comment(frm=1, to=(2,), rid="inflight-0001"))
        self.wait_until(lambda: self.panes[2].inject_calls, "注入")
        self.gh.close_issue(old)
        self.wait_until(lambda: self.gh.queue_issue() not in (None, old), "新しい Issue の作成")
        new = self.gh.queue_issue()
        self.wait_until(lambda: self._results_on(old), "元の Issue への結果コメント")
        self.assertEqual(self._results_on(old)[0]["id"], "inflight-0001")
        self.assertEqual(self._results_on(new), [])
        code, out = self.relay("--from", "4", "--to", "3", "--wait", "15", "切り替え後")
        self.assertEqual(code, P.EXIT_OK, out)
        self.assertEqual(out["data"]["issue"], new)

    def test_busy_target_is_delivered_once_it_frees_up(self) -> None:
        """宛先が別件の回答待ちでも、wait の範囲内で空けば再試行して届ける。"""
        self.start_app(_panes({3: {"gen_seconds": 1.5}}))
        self.start_relay()
        code, local = self.ctl("send", "--to", "3", "長い作業", "--wait", "10",
                               "--wait-for", "delivery")
        self.assertEqual(code, P.EXIT_OK, local)
        code, out = self.relay("--from", "2", "--to", "3", "--wait", "20", "空いたら")
        self.assertEqual(code, P.EXIT_OK, out)
        self.assertEqual(out["data"]["panes"]["3"]["reply"], "REPLY:[2号から] 空いたら")
        self.assertEqual([t for t, _ in self.panes[3].inject_calls],
                         ["長い作業", "[2号から] 空いたら"])

    def test_long_replies_fit_in_one_result_comment(self) -> None:
        """3 宛先の長文返信（エスケープで膨らむ）でも結果コメントが GitHub の上限に収まる。"""
        heavy = '"\\\n' * 4000   # 12000 字。JSON で 2 倍（3 宛先で 72000 字）に膨らむ
        self.start_app(_panes({n: dict(reply_for=lambda t: heavy) for n in (2, 3, 4)}))
        self.start_relay()
        code, out = self.relay("--from", "1", "--to", "2,3,4", "--wait", "15", "長文で")
        self.assertEqual(code, P.EXIT_OK, out)
        with self.gh.lock:
            bodies = [c["body"] for cs in self.gh.comments.values() for c in cs
                      if W.RESULT_KIND in c["body"]]
        self.assertEqual(len(bodies), 1)
        self.assertLessEqual(len(bodies[0]), W.MAX_COMMENT_CHARS)
        for n in ("2", "3", "4"):
            reply = out["data"]["panes"][n]["reply"]
            self.assertTrue(heavy.startswith(reply.split("\n…（")[0]), n)
            self.assertTrue(reply.endswith("字省略）"), (n, len(reply), reply[-30:]))

    def test_stopping_the_worker_cancels_in_flight_requests(self) -> None:
        self.start_app(_panes({2: dict(gen_seconds=30)}))
        worker = self.start_relay()
        self.gh.add_comment(_request_comment(frm=1, to=(2,), wait=60, rid="cancel-0001"))
        self.wait_until(lambda: self.panes[2].inject_calls, "注入")
        self.assertEqual(len(worker._handlers), 1)
        handler = next(iter(worker._handlers))
        self.lt.call(self.task.cancel)
        self.wait_until(handler.done, "処理中の要求の停止")
        self.assertTrue(handler.cancelled())
        self._settle()
        self.assertEqual(self.gh.markers(W.RESULT_KIND), [])

    def test_corrupted_state_file_does_not_disable_relay(self) -> None:
        self.start_app(_panes())
        state_dir = self.base / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / RW.STATE_FILE_NAME).write_text(json.dumps(
            {"processed": None, "issue": "x", "since": 123, "repo": 5}))
        self.start_relay()
        self.gh.add_comment(_request_comment(frm=1, to=(2,), rid="after-corrupt-1"))
        self.wait_until(lambda: any(r.get("id") == "after-corrupt-1"
                                    for r in self.gh.markers(W.RESULT_KIND)), "結果コメント")
        other = state_dir / "other-state.json"   # 稼働中のワーカーが書く状態ファイルとは別
        for processed in (123, {"a": 1}, ["ok-id-0001", 7, None]):
            other.write_text(json.dumps({"processed": processed}))
            worker = RW.RelayWorker(None, W.GhClient(REPO, self.gh), other)
            self.assertEqual(list(worker._processed),
                             ["ok-id-0001"] if isinstance(processed, list) else [])

    def test_internal_error_is_not_reported_as_busy(self) -> None:
        self.start_app(_panes())
        worker = self.start_relay()

        async def boom(op, params):
            raise RuntimeError("想定外")
        worker.service = type("S", (), {"handle": staticmethod(boom)})()
        code, out = self.relay("--from", "1", "--to", "2", "--wait", "15", "壊れる")
        self.assertEqual(code, P.EXIT_INTERNAL, out)
        self.assertEqual(out["data"]["status"], "error")
        self.assertEqual(out["data"]["error"]["code"], "INTERNAL_ERROR")


class RelaySenderTests(_RelayCase):
    def test_queue_missing_exits_3(self) -> None:
        self.gh.issues = []
        code, out = self.relay("--from", "2", "--to", "3", "やあ")
        self.assertEqual(code, P.EXIT_UNREACHABLE)
        self.assertEqual(out["error"]["code"], "RELAY_QUEUE_NOT_FOUND")
        self.assertFalse(any(m == "POST" for m, _ in self.gh.calls))   # 送信側は作らない

    def test_no_result_exits_12(self) -> None:
        self.gh.issues.append({"number": 9, "title": W.RELAY_ISSUE_TITLE})
        W.RESULT_GRACE_SECONDS = 0.3
        self.addCleanup(setattr, W, "MIN_WAIT_SECONDS", W.MIN_WAIT_SECONDS)
        W.MIN_WAIT_SECONDS = 0.2
        code, out = self.relay("--from", "2", "--to", "3", "--wait", "0.2", "やあ")
        self.assertEqual(code, P.EXIT_WAIT_TIMEOUT, out)
        self.assertTrue(out["data"]["wait_timed_out"])
        self.assertEqual(len(self.gh.markers(W.REQUEST_KIND)), 1)

    def test_gh_errors_map_to_exit_codes(self) -> None:
        for fail, exit_code, code_name in (("missing", 3, "GH_MISSING"),
                                           ("auth", 4, "GH_AUTH"),
                                           ("failed", 3, "GH_FAILED")):
            self.gh.fail = fail
            code, out = self.relay("--from", "2", "--to", "3", "--issue", "5", "やあ")
            self.assertEqual((code, out["error"]["code"]), (exit_code, code_name), out)

    def test_usage_errors(self) -> None:
        for args in (("--from", "2", "--to", "2", "x"), ("--from", "5", "--to", "3", "x"),
                     ("--from", "2", "--to", "3", "--wait", "601", "x"),
                     ("--from", "2", "--to", "3", "   "),
                     ("--from", "2", "--to", "3", "x" * (W.MAX_TEXT_CHARS + 1)), ()):
            code, out = self.relay(*args)
            self.assertEqual(code, P.EXIT_USAGE, (args, out))
        self.assertEqual(self.gh.calls, [])


class RelayWireTests(unittest.TestCase):
    def test_marker_roundtrip_with_fences_in_text(self) -> None:
        req = W.validate_request({"v": 1, "id": "abcdefgh-1", "from": 2, "to": [3, 4],
                                  "text": "a\n```\nb", "wait": 60})
        markers = W.parse_markers("前置き\n" + req.to_comment() + "\n後書き")
        self.assertEqual(markers, [(W.REQUEST_KIND, req.to_payload())])
        self.assertEqual(W.validate_request(markers[0][1]), req)
        self.assertEqual(req.injected_text, "[2号から] a\n```\nb")

    def test_repo_with_dot_segments_is_rejected(self) -> None:
        for bad in ("../foo", "a/..", "./b", "a/.", "../..", "a/b/c", "a"):
            with self.assertRaises(W.GhError, msg=bad):
                W.GhClient(bad)
        self.assertEqual(W.GhClient("my.org/repo.name-1").repo, "my.org/repo.name-1")

    def test_result_comment_stays_under_github_limit(self) -> None:
        heavy = '\n"\\' * 4000   # 12000 字。JSON では 1 字が 2 字になる
        result = {"v": 1, "id": "abcdefgh-1", "status": "completed",
                  "panes": {str(n): {"phase": "replied", "reply": heavy} for n in (2, 3, 4)}}
        body = W.result_comment(result)
        self.assertLessEqual(len(body), W.MAX_COMMENT_CHARS)
        parsed = W.find_result([{"body": body}], "abcdefgh-1")
        for n in ("2", "3", "4"):
            self.assertIn("字省略", parsed["panes"][n]["reply"])
        self.assertEqual(result["panes"]["2"]["reply"], heavy)   # 呼び出し側の dict は変えない
        short = dict(result, panes={"2": {"phase": "replied", "reply": "短い"}, "3": {"phase": "x"}})
        self.assertEqual(W.find_result([{"body": W.result_comment(short)}],
                                       "abcdefgh-1")["panes"],
                         short["panes"])

    def test_exit_codes(self) -> None:
        def r(*phases, status="x"):
            return {"status": status, "panes": {str(i): {"phase": p}
                                                for i, p in enumerate(phases)}}
        self.assertEqual(W.relay_exit_code(r("replied", "replied")), P.EXIT_OK)
        self.assertEqual(W.relay_exit_code(r("replied", "undelivered")), P.EXIT_PARTIAL)
        self.assertEqual(W.relay_exit_code(r("undelivered", "failed")), P.EXIT_ALL_FAILED)
        self.assertEqual(W.relay_exit_code(r("undelivered", W.BUSY_REJECTED)), P.EXIT_ALL_FAILED)
        self.assertEqual(W.relay_exit_code(r(W.BUSY_REJECTED)), P.EXIT_REJECTED)
        self.assertEqual(W.relay_exit_code(r("awaiting_reply")), P.EXIT_WAIT_TIMEOUT)
        self.assertEqual(W.relay_exit_code(r(status="rejected")), P.EXIT_REJECTED)
        self.assertEqual(W.relay_exit_code(r(status="error")), P.EXIT_INTERNAL)

    def test_start_relay_disabled_by_env_and_test_data_dir(self) -> None:
        import asyncio

        async def start(env, test_override):
            return RW.start_relay(None, Path("/nonexistent"), env=env,
                                  test_override=test_override, runner=None)
        self.assertIsNone(asyncio.run(start({W.ENV_ENABLED: "0"}, False)))
        self.assertIsNone(asyncio.run(start({}, True)))
        self.assertIsNone(asyncio.run(start({W.ENV_ISSUE: "abc"}, False)))
        self.assertIsNone(asyncio.run(start({W.ENV_REPO: "bad repo"}, False)))

    def test_subprocess_runner_with_fake_gh_binary(self) -> None:
        """実際の gh 呼び出し（引数・標準入力・終了コードの解釈）をモック gh で確認する。"""
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log.json"
            fake = Path(tmp) / "gh"
            fake.write_text(
                "#!" + sys.executable + "\n"
                "import json, sys\n"
                f"log = {str(log)!r}\n"
                "data = sys.stdin.read()\n"
                "json.dump({'args': sys.argv[1:], 'stdin': data}, open(log, 'w'))\n"
                "if 'fail' in ' '.join(sys.argv):\n"
                "    sys.stderr.write('HTTP 401: Bad credentials; run gh auth login'); sys.exit(1)\n"
                "print(json.dumps({'id': 1, 'html_url': 'u', 'created_at': '2026-01-01T00:00:00Z'}))\n")
            fake.chmod(0o755)
            old = os.environ.get(W.ENV_GH_BIN)
            os.environ[W.ENV_GH_BIN] = str(fake)
            try:
                client = W.GhClient(REPO)
                posted = client.post_comment(12, "本文 ```")
                self.assertEqual(posted["id"], 1)
                seen = json.loads(log.read_text())
                self.assertEqual(seen["args"][:3], ["api", "-X", "POST"])
                self.assertIn(f"repos/{REPO}/issues/12/comments", seen["args"])
                self.assertEqual(seen["args"][-2:], ["--input", "-"])
                self.assertEqual(json.loads(seen["stdin"]), {"body": "本文 ```"})
                with self.assertRaises(W.GhError) as cm:
                    W.GhClient("takezou621/fail").post_comment(1, "x")
                self.assertEqual(cm.exception.kind, "auth")
            finally:
                if old is None:
                    os.environ.pop(W.ENV_GH_BIN, None)
                else:
                    os.environ[W.ENV_GH_BIN] = old


if __name__ == "__main__":
    unittest.main()
