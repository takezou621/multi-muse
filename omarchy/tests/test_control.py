"""制御 API（multimuse-ctl）のテスト。gi 不要。

実 AF_UNIX ソケット + ControlServer + ControlService + 実 Coordinator / DeliveryRunner に、
muse.ai のチャットを模したペイン（_ChatPane）を組み合わせ、CLI は subprocess で実行して
終了コードと JSON を検証する。到達確認の時間定数だけ短縮する（判定ロジックは本番と同じ）。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

OMARCHY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(OMARCHY))

from multimuse.control import protocol as P  # noqa: E402
from multimuse.control.protocol import ControlError  # noqa: E402
from multimuse.control.server import ControlServer  # noqa: E402
from multimuse.control.service import ControlService  # noqa: E402
from multimuse.coordinator import Coordinator  # noqa: E402
from multimuse.core import tasks as core_tasks  # noqa: E402
from multimuse.core.delivery import DeliveryProbeResult, DeliveryTiming  # noqa: E402
from multimuse.core.extract import ExtractionResult  # noqa: E402
from multimuse.core.nudge import NudgeConfig, NudgeScheduler  # noqa: E402
from multimuse.core.send_result import ResubmitOutcome, SendResult  # noqa: E402
from multimuse.core.state import PaneState, ProbeSignals  # noqa: E402
from multimuse.panes import PANE_CONFIGS  # noqa: E402
from multimuse.paths import AppPaths, ControlPaths, resolve_control_paths  # noqa: E402
from multimuse.stores import AppStores  # noqa: E402

FAST_TIMING = DeliveryTiming(fast_poll_interval=0.05, fast_window_seconds=1.0,
                             poll_interval=0.1, appear_timeout=1.0, resubmit_after=0.5,
                             no_reaction_notice=1.0, deadline=2.0,
                             injection_reserve_seconds=0.3)
TICK_SECONDS = 0.1
MUSE_URL = "https://muse.ai/chat"


class _ChatPane:
    """Coordinator / DeliveryRunner が触る PaneController の面だけを持つ、muse.ai チャットの模擬。

    注入されると（reply_for が文を返すなら）gen_seconds だけ生成中になり、その後
    アシスタント発言が 1 件増える。"""

    def __init__(self, config, *, url=MUSE_URL, logged_in=True, draft="",
                 previous_answer="前回の回答", reply_for=lambda text: f"REPLY:{text}",
                 gen_seconds=0.3):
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
        self.last_signals = None
        self.unavailable = False
        self.is_loading = False
        self._probe_seq = 0
        self.applied_probe_seq = 0

        self.url = url
        self.logged_in = logged_in
        self.draft = draft
        self.assistant = [previous_answer] if previous_answer else []
        self.users: list[str] = []
        self.reply_for = reply_for
        self.gen_seconds = gen_seconds
        self._generating: tuple[float, str] | None = None
        self.inject_calls: list[tuple[str, bool]] = []

    @property
    def on_muse(self) -> bool:
        return self.url.startswith("https://muse.ai")

    def _advance(self) -> bool:
        if self._generating is not None and time.monotonic() >= self._generating[0]:
            self.assistant.append(self._generating[1])
            self._generating = None
        return self._generating is not None

    def next_probe_seq(self) -> int:
        self._probe_seq += 1
        return self._probe_seq

    async def probe_signals(self):
        await asyncio.sleep(0)
        generating = self._advance()
        chat = self.on_muse and self.logged_in
        return ProbeSignals(url=self.url, login_form=self.on_muse and not self.logged_in,
                            stop_button=generating, chat_input_present=chat,
                            chat_input_empty=not self.draft, send_button=chat)

    async def probe_delivery(self, needle):
        await asyncio.sleep(0)
        self._advance()
        if not self.on_muse:
            return DeliveryProbeResult(ok=False, reason="not-muse-host", url=self.url)
        return DeliveryProbeResult(
            ok=True, url=self.url, input_present=self.logged_in, input_empty=not self.draft,
            input_has_needle=bool(self.draft) and needle.lower() in self.draft.lower(),
            user_matches=self.users.count(needle), user_total=len(self.users),
            assistant_count=len(self.assistant),
            last_assistant_sig=self.assistant[-1] if self.assistant else None)

    async def extract_latest_response(self):
        await asyncio.sleep(0)
        self._advance()
        if not self.on_muse:
            return ExtractionResult.failure("not-muse-host")
        if not self.assistant:
            return ExtractionResult.failure("no-candidate")
        return ExtractionResult(ok=True, text=self.assistant[-1])

    async def resubmit(self, needle):
        await asyncio.sleep(0)
        return ResubmitOutcome(ok=False, reason="no-input")

    async def diagnose(self):
        await asyncio.sleep(0)
        return {"ok": True, "host": "muse.ai",
                "inputs": [{"tag": "textarea", "valueLength": len(self.draft)}],
                "buttons": [{"ariaLabel": "Dictate a message"}]}

    async def clear_draft(self, needle):
        await asyncio.sleep(0)
        if self.draft != needle:
            return ResubmitOutcome(ok=False, reason="input-mismatch")
        self.draft = ""
        return ResubmitOutcome(ok=True)

    async def inject_text(self, text, require_empty_input=False):
        await asyncio.sleep(0)
        self.inject_calls.append((text, require_empty_input))
        if not self.on_muse:
            return SendResult(ok=False, reason="not-muse-host")
        if require_empty_input and self.draft:
            return SendResult(ok=False, reason="input-not-empty")
        self.users.append(text)
        reply = self.reply_for(text)
        if reply is not None:
            self._generating = (time.monotonic() + self.gen_seconds, reply)
        return SendResult(ok=True, send_method="button")


class _Notifier:
    def send(self, title, body, urgency="normal") -> None:
        pass


class _LoopThread:
    """アプリの GLib メインループの代わりに、別スレッドで asyncio ループを回す。"""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coro, timeout=10.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def call(self, fn, *args):
        async def wrapper():
            return fn(*args)
        return self.run(wrapper())

    def close(self) -> None:
        async def drain() -> None:
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.run(drain())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


def _short_tmpdir() -> tempfile.TemporaryDirectory:
    # AF_UNIX のパス長上限（macOS 104 バイト）に収めるため /tmp 直下に作る
    return tempfile.TemporaryDirectory(prefix="mmctl-", dir="/tmp")


class _AppCase(unittest.TestCase):
    """Coordinator + ControlServer を起動し、CLI を subprocess で叩く。"""

    def setUp(self) -> None:
        self.tmp = _short_tmpdir()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.control_dir = self.base / "ctl"
        original_idle = core_tasks.COMPLETION_MINIMUM_IDLE_SECONDS
        core_tasks.COMPLETION_MINIMUM_IDLE_SECONDS = 0.2
        self.addCleanup(setattr, core_tasks, "COMPLETION_MINIMUM_IDLE_SECONDS", original_idle)
        self.lt = _LoopThread()
        self.addCleanup(self.lt.close)
        self.ui_calls: list[tuple] = []

    def start_app(self, panes, peer_uid_fn=None) -> None:
        self.panes = {p.config.id.value: p for p in panes}
        stores = AppStores(AppPaths(
            data=self.base / "data", cache=self.base / "cache", config=self.base / "config",
            state=self.base / "state", downloads=self.base / "dl", profile="default",
            test_override=True))
        self.coordinator = Coordinator(panes, stores, _Notifier(), self.lt.loop)
        self.coordinator.deliveries._timing = FAST_TIMING
        ui = self.coordinator.ui
        ui.clear_broadcast_text = lambda text: self.ui_calls.append(("clear", text))
        ui.focus_pane = lambda pid: self.ui_calls.append(("focus", pid))
        ui.set_clipboard_fallback = lambda text: self.ui_calls.append(("clipboard", text))
        ui.set_clipboard = lambda text: self.ui_calls.append(("set_clipboard", text))
        kwargs = {} if peer_uid_fn is None else {"peer_uid_fn": peer_uid_fn}
        self.server = ControlServer(ControlPaths(self.control_dir),
                                    ControlService(self.coordinator), **kwargs)
        self.assertTrue(self.lt.run(self.server.start()))
        self.addCleanup(lambda: self.lt.call(self.server.stop))

        async def ticker() -> None:   # GLib の 1 秒 tick の代わり（短縮）
            while True:
                self.coordinator._on_tick()
                await asyncio.sleep(TICK_SECONDS)
        self.lt.loop.call_soon_threadsafe(lambda: self.lt.loop.create_task(ticker()))

    def ctl(self, *args, stdin=None, env_extra=None):
        env = dict(os.environ, PYTHONPATH=str(OMARCHY),
                   MULTIMUSE_CONTROL_DIR=str(self.control_dir))
        env.update(env_extra or {})
        proc = subprocess.run([sys.executable, "-m", "multimuse.ctl", *args],
                              cwd="/", env=env, input=stdin, capture_output=True,
                              text=True, timeout=60)
        try:
            out = json.loads(proc.stdout)
        except ValueError:
            self.fail(f"stdout が JSON ではありません: {proc.stdout!r} / {proc.stderr!r}")
        self.assertEqual(out["exit_code"], proc.returncode, out)
        return proc.returncode, out

    def raw_request(self, request: dict | bytes, token_override=None):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(10)
        sock.connect(str(self.control_dir / "control.sock"))
        try:
            data = request if isinstance(request, bytes) else \
                json.dumps(request).encode() + b"\n"
            sock.sendall(data)
            buf = b""
            while b"\n" not in buf:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
            return json.loads(buf.split(b"\n", 1)[0])
        finally:
            sock.close()

    def token(self) -> str:
        return (self.control_dir / "control.token").read_text()


def _panes(overrides=None):
    """1〜4 号。overrides は {番号: dict(_ChatPane の引数)}。"""
    overrides = overrides or {}
    return [_ChatPane(c, **overrides.get(c.id.value, {})) for c in PANE_CONFIGS]


class SendFlowTests(_AppCase):
    def test_send_reacts_and_collects_replies(self) -> None:
        self.start_app(_panes())
        code, out = self.ctl("send", "--to", "2,3,4", "進捗を1行で", "--wait", "15")
        self.assertEqual(code, P.EXIT_OK, out)
        data = out["data"]
        self.assertEqual(data["status"], "completed")
        self.assertFalse(data["wait_timed_out"])
        for n in ("2", "3", "4"):
            pane = data["panes"][n]
            self.assertEqual(pane["phase"], "replied", pane)
            self.assertEqual(pane["reply_text"], "REPLY:進捗を1行で")
            self.assertTrue(pane["delivered"])
            self.assertIsNotNone(pane["reacted_at"])
            self.assertEqual(pane["reaction_kind"], "generating")
            self.assertIsNotNone(pane["sent_at"])
            self.assertIsNotNone(pane["replied_at"])
            # 既存の到達確認ループで 1 回だけ注入し、下書き保護つき
            self.assertEqual(self.panes[int(n)].inject_calls, [("進捗を1行で", True)])
        self.assertEqual(self.panes[1].inject_calls, [])
        # 制御 API の送信は一斉送信欄の本文・クリップボード・フォーカスに触らない
        self.assertEqual(self.ui_calls, [])

    def test_stdin_and_result_latest(self) -> None:
        self.start_app(_panes())
        code, out = self.ctl("send", "--to", "2", "--stdin", "--wait", "15",
                             stdin="複数行\nのメッセージ")
        self.assertEqual(code, P.EXIT_OK, out)
        self.assertEqual(out["data"]["panes"]["2"]["reply_text"], "REPLY:複数行\nのメッセージ")
        code, result = self.ctl("result")
        self.assertEqual(code, P.EXIT_OK)
        self.assertEqual(result["data"]["job_id"], out["data"]["job_id"])

    def test_identical_reply_text_is_collected(self) -> None:
        """前回と同じ文面の返答（OK → OK）でも、発言数の増加で新しい回答として回収する。"""
        self.start_app(_panes({2: dict(previous_answer="OK", reply_for=lambda t: "OK")}))
        code, out = self.ctl("send", "--to", "2", "OKとだけ返答して", "--wait", "15")
        self.assertEqual(code, P.EXIT_OK, out)
        self.assertEqual(out["data"]["panes"]["2"]["reply_text"], "OK")

    def test_draft_is_protected_and_reported(self) -> None:
        self.start_app(_panes({4: dict(draft="書きかけ")}))
        code, out = self.ctl("send", "--to", "3,4", "確認", "--wait", "15")
        self.assertEqual(code, P.EXIT_PARTIAL, out)
        pane4 = out["data"]["panes"]["4"]
        self.assertEqual(pane4["phase"], "undelivered")
        self.assertEqual(pane4["delivery_issue"], "draftPresent")
        self.assertTrue(pane4["delivery_issue_jp"])
        self.assertEqual(self.panes[4].inject_calls, [])   # 下書きのあるペインへは注入しない
        self.assertEqual(self.panes[4].draft, "書きかけ")
        self.assertEqual(out["data"]["panes"]["3"]["phase"], "replied")
        self.assertEqual(self.ui_calls, [])

    def test_draft_containing_the_text_is_not_submitted(self) -> None:
        """入力欄の下書きが送信文を含んでいても、注入前の API 送信は再送クリックしない。"""
        self.start_app(_panes({3: dict(draft="OK、ただしまだ書きかけ")}))
        clicks: list[str] = []

        async def resubmit(needle):
            clicks.append(needle)
            return ResubmitOutcome(ok=False, reason="no-input")
        self.panes[3].resubmit = resubmit
        code, out = self.ctl("send", "--to", "3", "OK", "--wait", "15")
        self.assertEqual(code, P.EXIT_ALL_FAILED, out)
        self.assertEqual(out["data"]["panes"]["3"]["delivery_issue"], "draftPresent")
        self.assertEqual(clicks, [])
        self.assertEqual(self.panes[3].inject_calls, [])

    def test_off_host_and_logged_out_are_undelivered(self) -> None:
        self.start_app(_panes({2: dict(url="https://example.com/"),
                                 3: dict(logged_in=False)}))
        code, out = self.ctl("send", "--to", "2,3", "届かない", "--wait", "15")
        self.assertEqual(code, P.EXIT_ALL_FAILED, out)
        self.assertEqual(out["data"]["status"], "failed")
        self.assertEqual(out["data"]["panes"]["2"]["delivery_issue"], "offChat")
        self.assertEqual(out["data"]["panes"]["3"]["delivery_issue"], "loggedOut")
        self.assertEqual(self.panes[2].inject_calls, [])   # muse.ai 以外へは注入しない
        self.assertEqual(self.panes[3].inject_calls, [])

    def test_no_reaction_is_undelivered(self) -> None:
        self.start_app(_panes({2: dict(reply_for=lambda t: None)}))
        code, out = self.ctl("send", "--to", "2", "反応しない", "--wait", "15")
        self.assertEqual(code, P.EXIT_ALL_FAILED, out)
        self.assertEqual(out["data"]["panes"]["2"]["delivery_issue"], "noReaction")
        self.assertEqual(len(self.panes[2].inject_calls), 1)   # 表示済みなら再注入しない

    def test_wait_timeout_then_wait_again(self) -> None:
        self.start_app(_panes({2: dict(gen_seconds=2.5)}))
        code, out = self.ctl("send", "--to", "2", "長い生成", "--wait", "0.8")
        self.assertEqual(code, P.EXIT_WAIT_TIMEOUT, out)
        self.assertTrue(out["data"]["wait_timed_out"])
        self.assertEqual(out["data"]["panes"]["2"]["phase"], "awaiting_reply")
        code, again = self.ctl("wait", out["data"]["job_id"], "--timeout", "15")
        self.assertEqual(code, P.EXIT_OK, again)
        self.assertEqual(again["data"]["panes"]["2"]["reply_text"], "REPLY:長い生成")
        self.assertEqual(len(self.panes[2].inject_calls), 1)   # 待ち直しで再送しない

    def test_wait_for_delivery(self) -> None:
        self.start_app(_panes({2: dict(gen_seconds=3.0)}))
        code, out = self.ctl("send", "--to", "2", "届いたか", "--wait", "10",
                             "--wait-for", "delivery")
        self.assertEqual(code, P.EXIT_OK, out)
        self.assertEqual(out["data"]["panes"]["2"]["phase"], "awaiting_reply")

    def test_busy_pane_is_rejected_without_injection(self) -> None:
        self.start_app(_panes({2: dict(gen_seconds=3.0)}))
        code, first = self.ctl("send", "--to", "2", "一通目")
        self.assertEqual(code, P.EXIT_OK, first)
        self.assertEqual(first["data"]["status"], "running")
        code, second = self.ctl("send", "--to", "2,3", "二通目")
        self.assertEqual(code, P.EXIT_REJECTED, second)
        self.assertEqual(second["error"]["code"], "PANE_BUSY")
        self.assertEqual(second["error"]["details"]["busy_panes"], [2])
        self.assertEqual(second["error"]["details"]["active_job_ids"],
                         [first["data"]["job_id"]])
        time.sleep(0.5)
        self.assertEqual([t for t, _ in self.panes[2].inject_calls], ["一通目"])
        self.assertEqual(self.panes[3].inject_calls, [])

    def test_ui_broadcast_still_clears_entry_and_focuses(self) -> None:
        """UI の一斉送信は従来どおり（本文クリア・未達時のクリップボード退避とフォーカス）。"""
        self.start_app(_panes({3: dict(reply_for=lambda t: None)}))   # 3 号は反応なしで未達
        self.lt.run(self.coordinator.send_broadcast("UI から", [self.panes[2].config.id,
                                                              self.panes[3].config.id],
                                                    track_as_task=False))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not any(c[0] == "focus" for c in self.ui_calls):
            time.sleep(0.1)
        self.assertIn(("clear", "UI から"), self.ui_calls)
        self.assertIn(("clipboard", "UI から"), self.ui_calls)
        self.assertIn(("focus", self.panes[3].config.id), self.ui_calls)
        self.assertEqual(self.panes[2].inject_calls, [("UI から", False)])


class StatusAndErrorTests(_AppCase):
    def test_status_reports_each_pane(self) -> None:
        self.start_app(_panes({2: dict(logged_in=False), 3: dict(draft="下書き"),
                                 4: dict(url="https://example.com/")}))
        code, out = self.ctl("status")
        self.assertEqual(code, P.EXIT_OK, out)
        panes = out["data"]["panes"]
        self.assertEqual(sorted(panes), ["1", "2", "3", "4"])
        self.assertEqual(panes["1"]["state"], "idle")
        self.assertTrue(panes["1"]["logged_in"])
        self.assertTrue(panes["1"]["ready_to_send"])
        self.assertFalse(panes["1"]["generating"])
        self.assertEqual(panes["2"]["state"], "loggedOut")
        self.assertFalse(panes["2"]["logged_in"])
        self.assertTrue(panes["3"]["draft_present"])
        self.assertFalse(panes["3"]["ready_to_send"])
        self.assertFalse(panes["4"]["on_muse_host"])
        self.assertIsNone(panes["4"]["logged_in"])   # 不明は推測しない
        code, one = self.ctl("status", "--panes", "2")
        self.assertEqual(list(one["data"]["panes"]), ["2"])

    def test_diagnose_and_clear_draft_exact_only(self) -> None:
        self.start_app(_panes({2: dict(draft="残った送信文")}))
        code, out = self.ctl("diagnose", "--panes", "2")
        self.assertEqual(code, P.EXIT_OK, out)
        diag = out["data"]["panes"]["2"]
        self.assertTrue(diag["ok"])
        self.assertEqual(diag["inputs"][0]["tag"], "textarea")
        self.assertNotIn("残った送信文", str(diag))   # 本文は含めない
        # 不一致では消さない（ユーザーの下書き保護）
        code, out = self.ctl("clear-draft", "--to", "2", "別の文")
        self.assertEqual(code, P.EXIT_REJECTED, out)
        self.assertFalse(out["data"]["panes"]["2"]["ok"])
        code, out = self.ctl("status", "--panes", "2")
        self.assertTrue(out["data"]["panes"]["2"]["draft_present"])
        # 完全一致のときだけ消す
        code, out = self.ctl("clear-draft", "--to", "2", "残った送信文")
        self.assertEqual(code, P.EXIT_OK, out)
        self.assertTrue(out["data"]["panes"]["2"]["ok"])
        code, out = self.ctl("status", "--panes", "2")
        self.assertFalse(out["data"]["panes"]["2"]["draft_present"])

    def test_clear_draft_rejected_while_busy(self) -> None:
        self.start_app(_panes({2: dict(gen_seconds=5.0)}))
        code, out = self.ctl("send", "--to", "2", "質問です")
        self.assertEqual(code, P.EXIT_OK, out)
        self.panes[2].draft = "残った送信文"
        code, out = self.ctl("clear-draft", "--to", "2", "残った送信文")
        self.assertEqual(code, P.EXIT_REJECTED, out)
        self.assertEqual(out["error"]["code"], "PANE_BUSY")
        self.assertEqual(self.panes[2].draft, "残った送信文")

    def test_status_shows_generating_and_active_job(self) -> None:
        self.start_app(_panes({2: dict(gen_seconds=3.0)}))
        _code, sent = self.ctl("send", "--to", "2", "生成させる", "--wait", "1",
                               "--wait-for", "delivery")
        code, out = self.ctl("status", "--panes", "2")
        pane = out["data"]["panes"]["2"]
        self.assertTrue(pane["generating"])
        self.assertEqual(pane["active_job_id"], sent["data"]["job_id"])

    def test_usage_errors_exit_2(self) -> None:
        self.start_app(_panes())
        for args in (["send", "--to", "5", "x"], ["send", "--to", "2"], [],
                     ["send", "--to", "2", "x", "--wait", "9999"]):
            code, out = self.ctl(*args)
            self.assertEqual(code, P.EXIT_USAGE, (args, out))
        code, out = self.ctl("result", "no-such-job")
        self.assertEqual(code, P.EXIT_USAGE)
        self.assertEqual(out["error"]["code"], "JOB_NOT_FOUND")

    def test_bad_control_dir_env_still_prints_json(self) -> None:
        code, out = self.ctl("ping", env_extra={"MULTIMUSE_CONTROL_DIR": "relative"})
        self.assertEqual(code, P.EXIT_USAGE, out)

    def test_app_not_running_exits_3(self) -> None:
        self.control_dir.mkdir(mode=0o700)
        code, out = self.ctl("status")
        self.assertEqual(code, P.EXIT_UNREACHABLE, out)
        self.assertFalse(out["ok"])


class AuthTests(_AppCase):
    def test_missing_and_wrong_token_are_unauthorized(self) -> None:
        self.start_app(_panes())
        base = {"v": 1, "id": "t", "op": "ping", "params": {}}
        for request in (base, dict(base, token="x" * 43), dict(base, token=None),
                        dict(base, token=self.token() + "x")):
            resp = self.raw_request(request)
            self.assertFalse(resp["ok"], request)
            self.assertEqual(resp["error"]["code"], "UNAUTHORIZED")
        ok = self.raw_request(dict(base, token=self.token()))
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["data"]["protocol_version"], 1)
        # 認証前に op を実行しない（送信も起きない）
        resp = self.raw_request({"v": 1, "op": "send",
                                 "params": {"to": [2], "text": "無認証"}})
        self.assertEqual(resp["error"]["code"], "UNAUTHORIZED")
        self.assertEqual(self.panes[2].inject_calls, [])

    def test_cli_token_missing_or_mismatched_exits_4(self) -> None:
        self.start_app(_panes())
        token_path = self.control_dir / "control.token"
        token_path.write_text("wrong-token")
        code, out = self.ctl("send", "--to", "2", "x")
        self.assertEqual(code, P.EXIT_UNAUTHORIZED, out)
        self.assertEqual(out["error"]["code"], "UNAUTHORIZED")
        token_path.unlink()
        code, out = self.ctl("status")
        self.assertEqual(code, P.EXIT_UNAUTHORIZED, out)
        self.assertEqual(out["error"]["code"], "TOKEN_UNREADABLE")
        self.assertEqual(self.panes[2].inject_calls, [])

    def test_peer_uid_mismatch_rejected_even_with_token(self) -> None:
        self.start_app(_panes(), peer_uid_fn=lambda sock: os.getuid() + 1)
        resp = self.raw_request({"v": 1, "op": "ping", "token": self.token(), "params": {}})
        self.assertEqual(resp["error"]["code"], "UNAUTHORIZED")
        code, _out = self.ctl("ping")
        self.assertEqual(code, P.EXIT_UNAUTHORIZED)

    def test_real_peer_uid_is_own_uid(self) -> None:
        from multimuse.control.server import peer_uid
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.assertEqual(peer_uid(a), os.getuid())
        finally:
            a.close()
            b.close()

    def test_bad_json_and_oversize_line_keep_server_alive(self) -> None:
        self.start_app(_panes())
        resp = self.raw_request(b"not json\n")
        self.assertEqual(resp["error"]["code"], "BAD_REQUEST")
        resp = self.raw_request(b"{" + b" " * (P.MAX_LINE_BYTES + 10) + b"}\n")
        self.assertEqual(resp["error"]["code"], "BAD_REQUEST")
        code, _out = self.ctl("ping")
        self.assertEqual(code, P.EXIT_OK)

    def test_permissions(self) -> None:
        self.start_app(_panes())
        mode = lambda p: stat.S_IMODE(os.lstat(p).st_mode)   # noqa: E731
        self.assertEqual(mode(self.control_dir), 0o700)
        self.assertEqual(mode(self.control_dir / "control.sock"), 0o600)
        self.assertEqual(mode(self.control_dir / "control.token"), 0o600)
        self.assertEqual(mode(self.control_dir / "control.lock"), 0o600)
        self.assertGreaterEqual(len(self.token()), 43)   # 256 bit（base64url）


class ServerLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = _short_tmpdir()
        self.addCleanup(self.tmp.cleanup)
        self.paths = ControlPaths(Path(self.tmp.name) / "ctl")
        self.lt = _LoopThread()
        self.addCleanup(self.lt.close)

    def test_stale_socket_is_replaced_and_stop_cleans_up(self) -> None:
        self.paths.dir.mkdir(mode=0o700)
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(self.paths.socket))
        stale.close()   # 異常終了の残骸（誰も listen していない）
        server = ControlServer(self.paths, service=None)
        self.assertTrue(self.lt.run(server.start()))
        self.lt.call(server.stop)
        self.assertFalse(self.paths.socket.exists())
        self.assertFalse(self.paths.token.exists())

    def test_second_instance_does_not_touch_live_socket(self) -> None:
        first = ControlServer(self.paths, service=None)
        self.assertTrue(self.lt.run(first.start()))
        self.addCleanup(lambda: self.lt.call(first.stop))
        token = self.paths.token.read_text()
        second = ControlServer(self.paths, service=None)
        self.assertFalse(self.lt.run(second.start()))
        self.assertTrue(self.paths.socket.exists())
        self.assertEqual(self.paths.token.read_text(), token)

    def test_symlinked_dir_is_refused(self) -> None:
        real = Path(self.tmp.name) / "real"
        real.mkdir()
        self.paths.dir.symlink_to(real)
        with self.assertRaises(OSError):
            self.lt.run(ControlServer(self.paths, service=None).start())

    def test_stop_during_start_leaves_nothing(self) -> None:
        server = ControlServer(self.paths, service=None)
        server.stop()   # アプリの shutdown が起動処理より先に走った
        self.assertFalse(self.lt.run(server.start()))
        self.assertFalse(self.paths.socket.exists())
        self.assertFalse(self.paths.token.exists())
        self.assertFalse(self.paths.lock.exists(), "停止済みなら何も作らない")
        second = ControlServer(self.paths, service=None)
        self.assertTrue(self.lt.run(second.start()))
        self.lt.call(second.stop)   # ソケットを閉じる（ResourceWarning を出さない）

    def test_existing_lock_file_mode_is_tightened(self) -> None:
        self.paths.dir.mkdir(mode=0o700)
        self.paths.lock.write_text("")
        os.chmod(self.paths.lock, 0o644)
        server = ControlServer(self.paths, service=None)
        self.assertTrue(self.lt.run(server.start()))
        self.addCleanup(lambda: self.lt.call(server.stop))
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.lock).st_mode), 0o600)

    def test_non_socket_at_socket_path_is_refused(self) -> None:
        self.paths.dir.mkdir(mode=0o700)
        self.paths.socket.write_text("not a socket")
        with self.assertRaises(OSError):
            self.lt.run(ControlServer(self.paths, service=None).start())
        self.assertTrue(self.paths.socket.exists())


class PeerUidTests(unittest.TestCase):
    def test_missing_socket_is_oserror(self) -> None:
        """get_extra_info("socket") が None でも UNAUTHORIZED 扱い（OSError）になる。"""
        from multimuse.control.server import peer_uid
        with self.assertRaises(OSError):
            peer_uid(None)

    def test_so_peercred_uid_is_unsigned(self) -> None:
        """uid_t は符号なし: 2^31 以上の UID（user namespace 等）を負数にしない。"""
        import struct
        from unittest import mock
        from multimuse.control.server import peer_uid
        big = 2 ** 31 + 5

        class _Sock:
            def getsockopt(self, level, name, size):
                return struct.pack("iII", 1234, big, big)
        with mock.patch.object(socket, "SO_PEERCRED", 17, create=True):
            self.assertEqual(peer_uid(_Sock()), big)


class ReviewRegressionTests(_AppCase):
    def _service(self, op: str, params: dict):
        return self.lt.run(self.server.service.handle(op, params), timeout=30)

    def _wait_phase(self, job_id: str, pane: int, phase: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            view = self._service("result", {"job_id": job_id})["panes"][str(pane)]
            if view["phase"] == phase:
                return view
            if time.monotonic() > deadline:
                self.fail(f"{pane} 号が {phase} になりません: {view}")
            time.sleep(0.05)

    def test_draft_typed_during_failed_injection_is_not_submitted(self) -> None:
        """未書き込みの注入失敗（input-not-empty）の後、送信文を含むユーザーの下書きを
        自分の注入の残りと誤認して再送クリック（= 下書きの送信）しない。"""
        self.start_app(_panes())
        pane = self.panes[3]
        clicks: list[str] = []

        async def inject_text(text, require_empty_input=False):
            await asyncio.sleep(0)
            pane.inject_calls.append((text, require_empty_input))
            pane.draft = "OK、確認中"   # 注入の直前にユーザーが打ち始めた
            return SendResult(ok=False, reason="input-not-empty")

        async def resubmit(needle):
            clicks.append(needle)
            return ResubmitOutcome(ok=True)
        pane.inject_text = inject_text
        pane.resubmit = resubmit
        code, out = self.ctl("send", "--to", "3", "OK", "--wait", "15")
        self.assertEqual(code, P.EXIT_ALL_FAILED, out)
        self.assertEqual(out["data"]["panes"]["3"]["delivery_issue"], "draftPresent")
        self.assertEqual(clicks, [])
        self.assertEqual(pane.inject_calls, [("OK", True)])
        self.assertEqual(pane.draft, "OK、確認中")

    def test_fast_identical_reply_is_collected_by_fallback(self) -> None:
        """生成中を一度も観測できない速い同一文面の返答（OK → OK）でも、フォールバックで回収する。"""
        self.start_app(_panes({2: dict(previous_answer="OK", reply_for=lambda t: "OK",
                                       gen_seconds=0.0)}))
        job = self._service("send", {"to": [2], "text": "OKとだけ返答して"})
        self._wait_phase(job["job_id"], 2, P.AWAITING_REPLY)
        time.sleep(1.0)
        # 生成を観測していないので通常の完了判定では回収されない（フォールバック待ち）
        self.assertEqual(self._service("result", {"job_id": job["job_id"]})
                         ["panes"]["2"]["phase"], P.AWAITING_REPLY)
        self.assertIsNone(self.panes[2].last_generating_at)

        def age() -> None:   # フォールバックの時間条件（送信から 15 秒・idle 10 秒）を満たす
            control_job = self.server.service.jobs[job["job_id"]]
            record = control_job.submission.record
            ago = timedelta(seconds=30)
            record.sent_at -= ago
            record.entries[0].last_sent_at -= ago
            self.panes[2].idle_since = datetime.now() - ago
        self.lt.call(age)
        view = self._wait_phase(job["job_id"], 2, P.REPLIED)
        self.assertEqual(view["reply_text"], "OK")
        self.assertTrue(view["reply_via_fallback"])

    def test_busy_error_lists_only_jobs_active_on_the_busy_pane(self) -> None:
        self.start_app(_panes({2: dict(gen_seconds=0.2), 3: dict(gen_seconds=8.0)}))
        job1 = self._service("send", {"to": [2, 3], "text": "一通目"})
        self._wait_phase(job1["job_id"], 2, P.REPLIED)   # 3 号はまだ生成中
        self.panes[2].gen_seconds = 8.0
        job2 = self._service("send", {"to": [2], "text": "二通目"})
        with self.assertRaises(ControlError) as cm:
            self._service("send", {"to": [2], "text": "三通目"})
        self.assertEqual(cm.exception.code, "PANE_BUSY")
        # job1 は 3 号が未完了でも、busy な 2 号では完了済みなので含めない
        self.assertEqual(cm.exception.details["active_job_ids"], [job2["job_id"]])


class TaskStoreRetentionTests(unittest.TestCase):
    def test_pending_records_are_not_evicted(self) -> None:
        from multimuse.panes import PaneID
        store = core_tasks.TaskStore()
        waiting = store.begin("長い作業", [PaneID(2)])
        for i in range(core_tasks.MAX_TASK_RECORDS + 5):
            done = store.begin(f"短い作業{i}", [PaneID(3)])
            core_tasks.update_entry(done, PaneID(3), core_tasks.PaneTaskStatus.DONE, "済",
                                    datetime.now())
        self.assertIn(waiting, store.records)
        self.assertEqual(len(store.records), core_tasks.MAX_TASK_RECORDS)
        self.assertIs(store.first_pending_for(PaneID(2)), waiting)
        # 古い完了済みから捨てる（新しいものは残る）
        self.assertEqual(store.records[0].text, f"短い作業{core_tasks.MAX_TASK_RECORDS + 4}")

    def test_all_pending_records_are_kept(self) -> None:
        from multimuse.panes import PaneID
        store = core_tasks.TaskStore()
        records = [store.begin(f"t{i}", [PaneID(2)])
                   for i in range(core_tasks.MAX_TASK_RECORDS + 3)]
        self.assertEqual(len(store.records), core_tasks.MAX_TASK_RECORDS + 3)
        for r in records:
            core_tasks.update_entry(r, PaneID(2), core_tasks.PaneTaskStatus.DONE, "済",
                                    datetime.now())
        store.begin("次", [PaneID(2)])
        self.assertEqual(len(store.records), core_tasks.MAX_TASK_RECORDS)


class InstallTests(unittest.TestCase):
    def test_install_local_places_ctl_that_runs_outside_repo(self) -> None:
        with _short_tmpdir() as tmp:
            root = Path(tmp) / "install"
            subprocess.run(["bash", str(OMARCHY / "packaging" / "install-local.sh")],
                           env=dict(os.environ, MULTIMUSE_INSTALL_ROOT=str(root)),
                           check=True, capture_output=True)
            ctl = root / "bin" / "multimuse-ctl"
            self.assertNotIn("@MULTIMUSE_INSTALLED_HOME@", ctl.read_text(encoding="utf-8"))
            env = {k: v for k, v in os.environ.items()
                   if k not in ("PYTHONPATH", "MULTIMUSE_HOME", "MULTIMUSE_INSTALL_ROOT")}
            env["MULTIMUSE_CONTROL_DIR"] = str(Path(tmp) / "no-app")
            proc = subprocess.run([str(ctl), "status"], cwd="/", env=env,
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, P.EXIT_UNREACHABLE, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["exit_code"], P.EXIT_UNREACHABLE)
            version = subprocess.run([str(ctl), "--version"], cwd="/", env=env,
                                     capture_output=True, text=True, timeout=30)
            self.assertEqual(version.returncode, 0)

    def test_pkgbuild_installs_ctl(self) -> None:
        text = (OMARCHY / "packaging" / "PKGBUILD").read_text(encoding="utf-8")
        self.assertIn("multimuse-ctl", text)


class ProtocolTests(unittest.TestCase):
    def _job(self, *phases):
        delivered = {P.AWAITING_REPLY, P.REPLIED, P.REPLY_TIMEOUT}
        return {"panes": {str(i): {"phase": p, "delivered": p in delivered}
                          for i, p in enumerate(phases, 2)}}

    def test_exit_codes(self) -> None:
        R, U, A, D = P.REPLIED, P.UNDELIVERED, P.AWAITING_REPLY, P.DELIVERING
        cases = [((R, R), "reply", 0), ((R, U), "reply", 10), ((U, U), "reply", 11),
                 ((U, P.REPLY_TIMEOUT), "reply", 11), ((A, D), "reply", 12),
                 ((R, A), "reply", 10), ((A, R), "delivery", 0), ((A, U), "delivery", 10),
                 ((D,), "delivery", 12), ((U,), "delivery", 11),
                 ((P.REPLY_TIMEOUT, P.REPLY_TIMEOUT), "delivery", 0)]
        for phases, until, expected in cases:
            self.assertEqual(P.job_exit_code(self._job(*phases), until), expected,
                             (phases, until))


class ControlPathTests(unittest.TestCase):
    def test_resolution_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            run.mkdir()
            uid = os.getuid()
            linux = dict(platform="linux", uid=uid, home=Path("/home/u"))
            self.assertEqual(resolve_control_paths({"MULTIMUSE_CONTROL_DIR": "/x/y"}, **linux).dir,
                             Path("/x/y"))
            self.assertEqual(resolve_control_paths({"MULTIMUSE_DATA_DIR": "/t/d"}, **linux).dir,
                             Path("/t/d/runtime"))
            self.assertEqual(resolve_control_paths({"XDG_RUNTIME_DIR": str(run)}, **linux).dir,
                             run / "multimuse")
            self.assertEqual(
                resolve_control_paths({"XDG_RUNTIME_DIR": str(run),
                                       "MULTIMUSE_PROFILE": "exp/1"}, **linux).dir,
                run / "multimuse" / "p-exp_1")
            # XDG_RUNTIME_DIR が他人所有なら使わない
            other = resolve_control_paths({"XDG_RUNTIME_DIR": str(run)}, platform="linux",
                                          uid=uid + 1, home=Path("/home/u")).dir
            self.assertNotEqual(other, run / "multimuse")
            self.assertEqual(
                resolve_control_paths({}, platform="darwin", uid=uid, home=Path("/Users/u")).dir,
                Path("/Users/u/Library/Application Support/MultiMuse/run"))
            with self.assertRaises(SystemExit):
                resolve_control_paths({"MULTIMUSE_CONTROL_DIR": "rel"}, **linux)


class ResubmitNormalizationTests(unittest.TestCase):
    """no-send-target 後のボタン出現待ちポーリングと失敗理由の正規化
    （書き込み済みを未書き込みと誤認して再注入＝二重送信しない）。"""

    def _pane(self, eval_answers, *, wait_schedule=(0.0, 0.0, 0.0, 0.0)):
        from multimuse.web import pane as pane_mod
        from multimuse.web.pane import PaneController

        calls: list[tuple[str, object]] = []

        class _Bundle:
            def get(self, rel):
                return ""
            def build_inject(self, text):
                calls.append(("inject", text))
                return "inject"
            def build_call(self, rel, arg):
                calls.append((rel, arg))
                return "resubmit"
            def guarded(self, rel):
                calls.append(("guarded", rel))
                return "guarded"

        class _View:
            def get_uri(self):
                return "https://muse.ai/chat"

        class _Session:
            view = _View()

        orig_schedule = pane_mod.SEND_TARGET_WAIT_SCHEDULE
        orig_confirm = pane_mod.CONFIRM_WAIT_SECONDS
        pane_mod.SEND_TARGET_WAIT_SCHEDULE = wait_schedule
        pane_mod.CONFIRM_WAIT_SECONDS = 0.0

        def restore():
            pane_mod.SEND_TARGET_WAIT_SCHEDULE = orig_schedule
            pane_mod.CONFIRM_WAIT_SECONDS = orig_confirm
        self.addCleanup(restore)

        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        pane = PaneController(PANE_CONFIGS[1], _Session(), _Bundle(), loop)
        answers = iter(eval_answers)

        async def fake_eval(js):
            return next(answers)
        pane.evaluate_to_string = fake_eval
        return pane, loop, calls

    def test_input_mismatch_normalized(self) -> None:
        pane, loop, calls = self._pane([
            '{"ok":true,"sendExecuted":false,"reason":"no-send-target",'
            '"inputSelector":"textarea","candidates":1}',
            '{"ok":false,"reason":"input-mismatch"}',
        ])
        result = loop.run_until_complete(pane._perform_inject("文", False))
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "send-not-executed")
        # input-mismatch は即打ち切り（残りのポーリングを回さない）
        resub_calls = [c for c in calls if c[0] == "resubmit.js"]
        self.assertEqual(len(resub_calls), 1)

    def test_evaluate_failed_kept(self) -> None:
        pane, loop, calls = self._pane([
            '{"ok":true,"sendExecuted":false,"reason":"no-send-target",'
            '"inputSelector":"textarea","candidates":1}',
            '{"ok":false,"reason":"evaluate-failed"}',
        ])
        result = loop.run_until_complete(pane._perform_inject("文", False))
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "evaluate-failed")
        resub_calls = [c for c in calls if c[0] == "resubmit.js"]
        self.assertEqual(len(resub_calls), 1)

    def test_delayed_button_found_by_polling_long_multiline(self) -> None:
        """長文・改行送信で送信ボタン出現が遅れても、buttonOnly ポーリングで拾う。"""
        long_text = ("長文遅延出現テストの本文です。" * 15) + "\n2行目の検証テキスト。"
        self.assertGreater(len(long_text), 200)
        pane, loop, calls = self._pane([
            '{"ok":true,"sendExecuted":false,"reason":"no-send-target",'
            '"inputSelector":"textarea","candidates":1}',
            '{"ok":false,"reason":"no-send-target"}',
            '{"ok":false,"reason":"no-send-target"}',
            '{"ok":true,"sendMethod":"button"}',
            '{"present":true,"empty":true}',
        ])
        result = loop.run_until_complete(pane._perform_inject(long_text, False))
        self.assertTrue(result.ok, result)
        self.assertEqual(result.send_method, "button")
        resub_calls = [arg for rel, arg in calls if rel == "resubmit.js"]
        self.assertEqual(len(resub_calls), 3)
        self.assertTrue(all(isinstance(a, dict) and a.get("buttonOnly") is True
                            and a.get("needle") == long_text for a in resub_calls))

    def test_final_poll_allows_enter_fallback(self) -> None:
        """全中間ポーリングで見つからない場合、最終試行だけ Enter フォールバックを許す。"""
        pane, loop, calls = self._pane([
            '{"ok":true,"sendExecuted":false,"reason":"no-send-target",'
            '"inputSelector":"textarea","candidates":1}',
            '{"ok":false,"reason":"no-send-target"}',
            '{"ok":false,"reason":"no-send-target"}',
            '{"ok":false,"reason":"no-send-target"}',
            '{"ok":true,"sendMethod":"enter"}',
            '{"present":true,"empty":true}',
        ])
        result = loop.run_until_complete(pane._perform_inject("Enter送信UI向け", False))
        self.assertTrue(result.ok, result)
        self.assertEqual(result.send_method, "enter")
        resub_calls = [arg for rel, arg in calls if rel == "resubmit.js"]
        self.assertEqual(len(resub_calls), 4)
        self.assertTrue(all(isinstance(a, dict) and a.get("buttonOnly") is True
                            for a in resub_calls[:-1]))
        self.assertEqual(resub_calls[-1], "Enter送信UI向け")

    def test_cancel_during_polling_sleep_normalizes_to_send_not_executed(self) -> None:
        """P2 回帰: テキスト書き込み後のポーリング sleep 中にキャンセルされても
        未書き込み扱い（cancelled）にせず send-not-executed に正規化する。"""
        from multimuse.core.delivery import wrote_or_possibly_sent

        pane, loop, _calls = self._pane([
            '{"ok":true,"sendExecuted":false,"reason":"no-send-target",'
            '"inputSelector":"textarea","candidates":1}',
        ], wait_schedule=(10.0,))

        async def run():
            task = asyncio.create_task(pane._perform_inject("キャンセル文", False))
            await asyncio.sleep(0.01)
            task.cancel()
            return await task

        result = loop.run_until_complete(run())
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "send-not-executed")
        self.assertTrue(wrote_or_possibly_sent(result))

    def test_cancel_during_polling_eval_normalizes_to_send_not_executed(self) -> None:
        """P2 回帰: ポーリング中の evaluate_to_string で CancelledError が起きても
        sleep 中と同様に send-not-executed に正規化する。"""
        from multimuse.core.delivery import wrote_or_possibly_sent

        pane, loop, _calls = self._pane([])
        step = {"n": 0}

        async def fake_eval(js):
            step["n"] += 1
            if step["n"] == 1:
                return ('{"ok":true,"sendExecuted":false,"reason":"no-send-target",'
                        '"inputSelector":"textarea","candidates":1}')
            raise asyncio.CancelledError()

        pane.evaluate_to_string = fake_eval
        result = loop.run_until_complete(pane._perform_inject("評価キャンセル", False))
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "send-not-executed")
        self.assertTrue(wrote_or_possibly_sent(result))

    def test_cancel_during_confirm_wait_normalizes_to_send_not_confirmed(self) -> None:
        """P2 回帰: 送信操作実行後のクリア待ち中にキャンセルされても、送信済み状態と
        整合するよう send-not-confirmed（wrote_or_possibly_sent=True）を返す。"""
        from multimuse.core.delivery import wrote_or_possibly_sent
        from multimuse.web import pane as pane_mod

        pane, loop, _calls = self._pane([
            '{"ok":true,"sendExecuted":false,"reason":"no-send-target",'
            '"inputSelector":"textarea","candidates":1}',
            '{"ok":true,"sendMethod":"button"}',
        ])
        pane_mod.CONFIRM_WAIT_SECONDS = 10.0

        async def run():
            task = asyncio.create_task(pane._perform_inject("送信後キャンセル", False))
            await asyncio.sleep(0.01)
            task.cancel()
            return await task

        result = loop.run_until_complete(run())
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "send-not-confirmed")
        self.assertEqual(result.send_method, "button")
        self.assertTrue(wrote_or_possibly_sent(result))

    def test_page_navigation_during_polling_stops_immediately(self) -> None:
        """ポーリング中に muse.ai から離脱した場合は即打ち切り send-not-executed を返す。"""
        from multimuse.core import link_policy

        pane, loop, calls = self._pane([
            '{"ok":true,"sendExecuted":false,"reason":"no-send-target",'
            '"inputSelector":"textarea","candidates":1}',
        ])
        checks = iter([link_policy.MusePageCheck.MUSE, link_policy.MusePageCheck.NOT_MUSE])

        async def fake_check():
            return next(checks)

        pane._muse_page_check = fake_check
        result = loop.run_until_complete(pane._perform_inject("離脱テスト", False))
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "send-not-executed")
        resub_calls = [c for c in calls if c[0] == "resubmit.js"]
        self.assertEqual(len(resub_calls), 0)

    def test_all_polls_no_send_target_returns_send_not_executed(self) -> None:
        """disabled 送信ボタン等で全試行が no-send-target なら send-not-executed を返す。"""
        pane, loop, calls = self._pane([
            '{"ok":true,"sendExecuted":false,"reason":"no-send-target",'
            '"inputSelector":"textarea","candidates":1}',
            '{"ok":false,"reason":"no-send-target"}',
            '{"ok":false,"reason":"no-send-target"}',
            '{"ok":false,"reason":"no-send-target"}',
            '{"ok":false,"reason":"no-send-target"}',
        ])
        result = loop.run_until_complete(pane._perform_inject("disabled送信UI", False))
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "send-not-executed")
        resub_calls = [c for c in calls if c[0] == "resubmit.js"]
        self.assertEqual(len(resub_calls), 4)


if __name__ == "__main__":
    unittest.main()
