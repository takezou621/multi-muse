"""モック JS 自己テスト（設計 §7 L2）。

生成済み fixtures（Swift 正本から抽出）を OffscreenWindow の WebView に
load_html(html, "https://muse.ai/mock-...") で読み、アプリが使うのと同じ
注入 / プローブ / 抽出 JS と PaneController のフローを検証する。

負例:
- example.com を base にすると inject / extract が not-muse-host になる。
- about:blank では host-unknown になる。
- 入力をクリアしないフィクスチャ（tests/fixtures/keep_input.html）で send-not-confirmed。
- 下書きがあると require_empty_input で input-not-empty。

結果は PASS/FAIL を 1 行ずつ出力し、失敗があれば非 0 で終わる。
"""

from __future__ import annotations

import asyncio
import traceback
from pathlib import Path

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "js" / "fixtures"
NEGATIVE_FIXTURES_DIR = Path(__file__).resolve().parent.parent.parent / "tests" / "fixtures"

MOCK_TEXT = "セルフテスト送信メッセージ"

# phase() が最後まで走ったときのチェック数。途中で例外・タイムアウトが起きると
# 件数が足りなくなるので、fail=0 でも PASS にしない。
EXPECTED_CHECKS = 20


class _Checks:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.completed = False
        self.error: str | None = None

    def check(self, name: str, condition: bool, detail: str = "") -> None:
        if condition:
            self.passed += 1
            print(f"SELFTEST-JS {name}: PASS")
        else:
            self.failed += 1
            print(f"SELFTEST-JS {name}: FAIL ({detail})")

    @property
    def total(self) -> int:
        return self.passed + self.failed

    def verdict(self, expected: int) -> bool:
        """全チェックが走り切り、失敗 0、件数が期待どおり、例外なし。"""
        return (self.completed and self.error is None and self.failed == 0
                and self.total == expected)


def _load(rel: str) -> str:
    return (FIXTURES_DIR / rel).read_text(encoding="utf-8").split("\n", 1)[1]


async def _wait_signals(pane, predicate, timeout: float = 8.0) -> bool:
    """プローブシグナルが条件を満たすまでポーリングする。"""
    from ..core.state import decode_signals
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        signals = await pane.probe_signals()
        if signals is not None and predicate(signals):
            return True
        await asyncio.sleep(0.25)
    return False


def run_js_selftest(loop, paths) -> int:
    import gi
    gi.require_version("GLib", "2.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    from ..core.state import PaneState
    from ..panes import PANE_CONFIGS
    from ..web.jsbridge import JSBundle
    from ..web.pane import PaneController
    from ..web.session import create_session

    checks = _Checks()
    holder: dict[str, object] = {}
    app = Gtk.Application(application_id="com.multimuse.app.test.jsmock")

    async def body() -> None:
        pane: PaneController = holder["pane"]
        results: dict[str, bool] = {}

        def wait_ready(signals) -> bool:
            return signals.chat_input_present or signals.login_form

        # 1) 標準モック → idle
        pane.load_html(_load("standard.html"), "https://muse.ai/mock-standard")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present
                                 and "mock-standard" in s.url)
        checks.check("mock-loaded", ok, "チャット入力欄が見つかりません")
        state = await pane.probe_state()
        checks.check("probe-idle", state == PaneState.IDLE, f"got {state}")

        # 2) 注入 → テキストが届き、クリア確認も通る
        result = await pane.inject_text(MOCK_TEXT)
        checks.check("inject-ok", result.ok, result.reason or "")
        sent = await pane.evaluate_to_string("window.__lastSent || ''")
        checks.check("injected-text", sent == MOCK_TEXT, f"got {sent!r}")

        # 3) 送信直後 → generating
        ok = await _wait_signals(pane, lambda s: s.stop_button)
        state = await pane.probe_state()
        checks.check("probe-generating", ok and state == PaneState.GENERATING,
                     f"got {state}")

        # 4) 生成完了後 → idle
        ok = await _wait_signals(pane, lambda s: not s.stop_button and s.chat_input_present)
        state = await pane.probe_state()
        checks.check("probe-idle-after", ok and state == PaneState.IDLE, f"got {state}")

        # 5) 抽出
        extraction = await pane.extract_latest_response()
        got = (extraction.text or extraction.reason or "nil")[:80]
        checks.check("extract",
                     extraction.ok and "MOCK_REPLY: " + MOCK_TEXT in (extraction.text or ""),
                     f"got {got}")

        # 6) 抽出の優先度
        pane.load_html(_load("priority_variant.html"), "https://muse.ai/mock-priority")
        target = "優先度検証: 高優先度セレクタの応答。"
        found = False
        for _ in range(32):
            extraction = await pane.extract_latest_response()
            if extraction.ok and extraction.text == target:
                found = True
                break
            await asyncio.sleep(0.25)
        checks.check("extract-priority", found,
                     f"got {(extraction.text or extraction.reason or 'nil')[:40]}")

        # 7) 状態トラップ → idle のまま
        pane.load_html(_load("state_trap_variant.html"), "https://muse.ai/mock-trap")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present
                                 and "mock-trap" in s.url)
        state = await pane.probe_state()
        checks.check("probe-traps-idle", ok and state == PaneState.IDLE, f"got {state}")

        # 8) 承認ダイアログ → approvalWaiting
        pane.load_html(_load("state_approval_variant.html"), "https://muse.ai/mock-approval")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present
                                 and "mock-approval" in s.url)
        state = await pane.probe_state()
        checks.check("probe-approval", ok and state == PaneState.APPROVAL_WAITING,
                     f"got {state}")

        # 9) 英語 Stop ボタン → generating
        pane.load_html(_load("state_generating_variant.html"), "https://muse.ai/mock-gen")
        ok = await _wait_signals(pane, lambda s: s.stop_button and "mock-gen" in s.url)
        state = await pane.probe_state()
        checks.check("probe-generating-en", ok and state == PaneState.GENERATING,
                     f"got {state}")

        # 10) 未ログイン風モック → loggedOut
        pane.load_html(_load("login_variant.html"), "https://muse.ai/mock-login")
        ok = await _wait_signals(pane, lambda s: s.login_form and "mock-login" in s.url)
        state = await pane.probe_state()
        checks.check("probe-loggedout", ok and state == PaneState.LOGGED_OUT,
                     f"got {state}")

        # ---- 負例: host 制限 ----
        pane.load_html(_load("standard.html"), "https://example.com/mock-external")
        await asyncio.sleep(0.8)
        result = await pane.inject_text(MOCK_TEXT)
        checks.check("inject-not-muse-host",
                     (not result.ok) and result.reason == "not-muse-host",
                     f"got {result.reason}")
        extraction = await pane.extract_latest_response()
        checks.check("extract-not-muse-host",
                     (not extraction.ok) and extraction.reason == "not-muse-host",
                     f"got {extraction.reason}")

        # ---- 負例: 遷移中（about:blank）→ host-unknown ----
        pane.load_html(_load("standard.html"), "about:blank")
        await asyncio.sleep(0.8)
        result = await pane.inject_text(MOCK_TEXT)
        checks.check("inject-host-unknown",
                     (not result.ok) and result.reason == "host-unknown",
                     f"got {result.reason}")

        # ---- 負例: 入力がクリアされない → send-not-confirmed ----
        keep = (NEGATIVE_FIXTURES_DIR / "keep_input.html").read_text(encoding="utf-8")
        pane.load_html(keep, "https://muse.ai/mock-keep-input")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present
                                 and "mock-keep-input" in s.url)
        result = await pane.inject_text(MOCK_TEXT)
        checks.check("send-not-confirmed",
                     ok and (not result.ok) and result.reason == "send-not-confirmed",
                     f"got {result.reason}")

        # ---- 負例: 下書きがあると require_empty_input → input-not-empty ----
        pane.load_html(_load("standard.html"), "https://muse.ai/mock-draft")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present
                                 and "mock-draft" in s.url)
        await pane.evaluate_to_string(
            "var t=document.getElementById('input'); t.value='下書き'; 'ok'")
        result = await pane.inject_text(MOCK_TEXT, require_empty_input=True)
        checks.check("input-not-empty",
                     ok and (not result.ok) and result.reason == "input-not-empty",
                     f"got {result.reason}")

        # ---- 負例: JS 不整合（MANIFEST なし）→ 例外で落ちず安全側に失敗 ----
        broken = JSBundle(paths.data / "selftest-missing-js")
        broken_pane = PaneController(PANE_CONFIGS[0], holder["session"], broken, loop)
        pane.load_html(_load("standard.html"), "https://muse.ai/mock-mismatch")
        await _wait_signals(pane, lambda s: s.chat_input_present
                            and "mock-mismatch" in s.url)
        result = await broken_pane.inject_text(MOCK_TEXT)
        checks.check("js-mismatch-inject",
                     (not broken.ok) and (not result.ok) and result.reason == "js-mismatch",
                     f"got {result.reason}")
        extraction = await broken_pane.extract_latest_response()
        checks.check("js-mismatch-extract",
                     (not extraction.ok) and extraction.reason == "js-mismatch",
                     f"got {extraction.reason}")
        state = await broken_pane.probe_state()
        checks.check("js-mismatch-probe-unknown", state == PaneState.UNKNOWN,
                     f"got {state}")

    async def phase(app) -> None:
        try:
            await body()
            checks.completed = True
        except Exception:
            checks.error = traceback.format_exc()
            print("SELFTEST-JS EXCEPTION (FAIL):\n" + checks.error)
        finally:
            print(f"SELFTEST-JS SUMMARY pass={checks.passed} fail={checks.failed} "
                  f"total={checks.total} expected={EXPECTED_CHECKS} "
                  f"completed={checks.completed}")
            app.quit()

    def activate(a) -> None:
        a.hold()   # OffscreenWindow はアプリのウィンドウとして数えられないため明示保持
        window = Gtk.OffscreenWindow()
        window.set_default_size(1024, 768)
        bundle = JSBundle(Path(__file__).resolve().parent.parent / "js")
        session = create_session(1, paths.pane_data_dir("p1"),
                                paths.pane_cache_dir("p1"))
        pane = PaneController(PANE_CONFIGS[0], session, bundle, loop)
        pane.view.set_size_request(800, 600)
        window.add(pane.view)
        window.show_all()
        holder["pane"] = pane
        holder["session"] = session
        holder["task"] = loop.create_task(phase(a))
        GLib.timeout_add(90000, lambda: (print("SELFTEST-JS TIMEOUT (FAIL)"),
                                         a.quit(), False)[2])

    app.connect("activate", activate)
    app.run(None)
    ok = checks.verdict(EXPECTED_CHECKS)
    print(f"SELFTEST-JS RESULT {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1
