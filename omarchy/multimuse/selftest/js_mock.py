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
import json as _json
import traceback
from pathlib import Path

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "js" / "fixtures"
NEGATIVE_FIXTURES_DIR = Path(__file__).resolve().parent.parent.parent / "tests" / "fixtures"

MOCK_TEXT = "セルフテスト送信メッセージ"

# phase() が最後まで走ったときのチェック数。途中で例外・タイムアウトが起きると
# 件数が足りなくなるので、fail=0 でも PASS にしない。
# 設計 §6.9 の 28 に、delivery probe の host ガード負例 1 件と userTotal
# （強い階層のユーザー発言総数、blind 判定の基準）の検証 1 件、合成 GTK 入力
# イベント（クリックでフォーカス、キーで文字入力）の検証 1 件、React 型
# コンポーザ・診断・clear-draft・長文改行送信の 4 件を足して 35。
EXPECTED_CHECKS = 35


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


def _gtk_time_ms() -> int:
    import gi
    gi.require_version("GLib", "2.0")
    from gi.repository import GLib
    return int(GLib.get_monotonic_time() / 1000)


def _synthesize_click(gdk_window, x: float, y: float) -> None:
    """入力欄の位置に button-press / button-release を送る（フォーカスを取らせる）。"""
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, Gtk
    for event_type in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.BUTTON_RELEASE):
        try:
            event = Gdk.EventButton(event_type)
        except TypeError:
            event = Gdk.EventButton()
            event.type = event_type
        event.window = gdk_window
        event.send_event = True
        event.time = _gtk_time_ms()
        event.x = float(x)
        event.y = float(y)
        event.button = 1
        Gtk.main_do_event(event)


def _synthesize_key(gdk_window, char: str) -> None:
    """key-press / key-release を送る（ページ側で文字入力になるか）。"""
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, Gtk
    keyval = Gdk.keyval_from_name(char) or Gdk.unicode_to_keyval(ord(char))
    for event_type in (Gdk.EventType.KEY_PRESS, Gdk.EventType.KEY_RELEASE):
        try:
            event = Gdk.EventKey(event_type)
        except TypeError:
            event = Gdk.EventKey()
            event.type = event_type
        event.window = gdk_window
        event.send_event = True
        event.time = _gtk_time_ms()
        event.keyval = keyval
        event.state = 0
        try:
            event.string = char      # 実装によっては読み取り専用（その場合は keyval から合成）
            event.length = len(char.encode("utf-8"))
        except TypeError:
            pass
        Gtk.main_do_event(event)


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

        # ---- 到達確認（delivery probe / resubmit、設計 §7.1 L2）----
        pane.load_html(_load("delivery_variant.html"), "https://muse.ai/mock-delivery?mode=normal")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present
                                 and "mock-delivery" in s.url)
        checks.check("delivery-mock-loaded", ok, "delivery モックが読めません")
        probe = await pane.probe_delivery(MOCK_TEXT)
        checks.check("delivery-probe-before",
                     probe is not None and probe.ok and probe.user_matches == 0
                     and probe.assistant_count == 0, f"got {probe}")
        inject_result = await pane.inject_text(MOCK_TEXT)
        found = False
        probe = None
        for _ in range(24):
            probe = await pane.probe_delivery(MOCK_TEXT)
            if probe is not None and probe.ok and probe.user_matches == 1:
                found = True
                break
            await asyncio.sleep(0.25)
        checks.check("delivery-probe-user-appears",
                     inject_result.ok and found, f"got {probe}")
        # 返答（送信文を含む MOCK_REPLY）が揃った後もアシスタントは
        # user_matches / loose_matches に数えない（アシスタント要素そのものも
        # 弱い階層から除外する）
        probe = None
        for _ in range(24):
            probe = await pane.probe_delivery(MOCK_TEXT)
            if probe is not None and probe.ok and probe.assistant_count == 1:
                break
            await asyncio.sleep(0.25)
        checks.check("delivery-probe-echo-not-counted",
                     probe is not None and probe.ok and probe.user_matches == 1
                     and probe.loose_matches == 0
                     and probe.assistant_count == 1, f"got {probe}")
        # userTotal（強い階層セレクタが捉えたユーザー発言の総数、needle と無関係）。
        # 検出器の blind 判定の基準になる値（detectorBlind の絞り込み、N2）
        checks.check("delivery-probe-user-total",
                     probe is not None and probe.ok and probe.user_total == 1,
                     f"got userTotal={probe.user_total if probe else None}")
        # 入力欄に注入済みのテキストが残っているとき input_has_needle
        await pane.evaluate_to_string(
            "document.getElementById('input').value="
            + _json.dumps(MOCK_TEXT, ensure_ascii=False) + "; 'ok'")
        probe = await pane.probe_delivery(MOCK_TEXT)
        checks.check("delivery-probe-input-needle",
                     probe is not None and probe.ok and probe.input_present
                     and not probe.input_empty and probe.input_has_needle, f"got {probe}")
        # blockquote で描画された転送文に弱い階層で一致する
        bq_html = ('<!doctype html><html lang="ja"><body>'
                   '<div id="chat"><blockquote><p>【転送】1号 の回答:'
                   + MOCK_TEXT + '（以上、1号 から転送）</p></blockquote></div>'
                   '<div id="composer"><textarea id="input"></textarea>'
                   '<button aria-label="送信">送信</button></div></body></html>')
        pane.load_html(bq_html, "https://muse.ai/mock-bq")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present and "mock-bq" in s.url)
        probe = None
        for _ in range(16):
            probe = await pane.probe_delivery(MOCK_TEXT)
            if probe is not None and probe.ok and probe.loose_matches >= 1:
                break
            await asyncio.sleep(0.25)
        checks.check("delivery-probe-blockquote",
                     ok and probe is not None and probe.ok and probe.user_matches == 0
                     and probe.loose_matches >= 1 and probe.tier == "loose", f"got {probe}")
        # 短い needle は要素全体の指紋と完全一致したときだけ数える
        short_html = ('<!doctype html><html lang="ja"><body>'
                      '<div id="chat">'
                      '<div class="user-message">続けてください</div>'
                      '<div class="user-message">続けて</div>'
                      '</div>'
                      '<div id="composer"><textarea id="input"></textarea>'
                      '<button aria-label="送信">送信</button></div></body></html>')
        pane.load_html(short_html, "https://muse.ai/mock-short")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present and "mock-short" in s.url)
        probe = None
        for _ in range(16):
            probe = await pane.probe_delivery("続けて")
            if probe is not None and probe.ok:
                break
            await asyncio.sleep(0.25)
        checks.check("delivery-probe-short-needle",
                     ok and probe is not None and probe.ok and probe.user_matches == 1
                     and probe.loose_matches == 0, f"got {probe}")
        # resubmit: 一致する入力欄ならクリックだけで送信し、不一致なら何もしない
        pane.load_html(_load("delivery_variant.html"), "https://muse.ai/mock-resubmit")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present
                                 and "mock-resubmit" in s.url)
        await pane.evaluate_to_string(
            "document.getElementById('input').value="
            + _json.dumps(MOCK_TEXT, ensure_ascii=False) + "; 'ok'")
        outcome = await pane.resubmit(MOCK_TEXT)
        await asyncio.sleep(0.7)
        count = await pane.evaluate_to_string("String(window.__sendCount || 0)")
        await pane.evaluate_to_string("document.getElementById('input').value='別の文章'; 'ok'")
        outcome2 = await pane.resubmit(MOCK_TEXT)
        count2 = await pane.evaluate_to_string("String(window.__sendCount || 0)")
        checks.check("resubmit-click-and-mismatch",
                     ok and outcome.ok and outcome.send_method == "button"
                     and count == "1"
                     and (not outcome2.ok) and outcome2.reason == "input-mismatch"
                     and count2 == "1",
                     f"got {outcome}/{count} {outcome2}/{count2}")

        # React 型コンポーザ: 空欄時は送信ボタンが無く、実編集（execCommand）で
        # 状態が更新されて非同期に現れる送信ボタンを resubmit 経路で押す
        pane.load_html(_load("react_variant.html"), "https://muse.ai/mock-react")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present
                                 and "mock-react" in s.url)
        result = await pane.inject_text(MOCK_TEXT)
        sent = await pane.evaluate_to_string("window.__lastSent || ''")
        checks.check("react-composer-inject",
                     ok and result.ok and sent == MOCK_TEXT,
                     f"got {result.reason} sent={sent!r}")
        # 診断: 本文を含まず入力種別と近傍ボタンだけを返す
        diag = await pane.diagnose()
        diag_text = _json.dumps(diag, ensure_ascii=False)
        checks.check("diagnose-no-body",
                     bool(diag and diag.get("ok")
                          and diag["inputs"][0]["tag"] == "textarea"
                          and any(b.get("ariaLabel") == "Dictate a message"
                                  for b in diag["buttons"])
                          and MOCK_TEXT not in diag_text),
                     f"got {diag_text[:200]}")
        # clear-draft: 実編集で React 状態を埋め（送信ボタン出現）、完全一致の
        # ときだけ消して状態もクリアする（送信ボタンが消える）。不一致は残す。
        await pane.evaluate_to_string(
            "var t=document.getElementById('input'); t.focus();"
            "document.execCommand('insertText', false, 'ユーザーの下書き'); 'ok'")
        await asyncio.sleep(0.2)
        outcome = await pane.clear_draft(MOCK_TEXT)
        kept = await pane.evaluate_to_string("document.getElementById('input').value")
        outcome2 = await pane.clear_draft("ユーザーの下書き")
        await asyncio.sleep(0.2)
        cleared = await pane.evaluate_to_string(
            "document.getElementById('input').value + '|' +"
            " document.getElementById('send').style.display + '|' +"
            " String(window.__sendCount)")
        checks.check("clear-draft-exact-only",
                     (not outcome.ok) and outcome.reason == "input-mismatch"
                     and kept == "ユーザーの下書き"
                     and outcome2.ok and cleared == "|none|1",
                     f"got {outcome}/{kept!r} {outcome2}/{cleared!r}")
        # 長文・改行送信（200 字超）: textarea が伸びてツールバーが下 72px へ移り、
        # 送信ボタン出現も 550ms 遅れるレイアウト切替でも確実に送信でき、
        # Attach/Dictate/Send feedback/サイドバー Send を誤クリックしない。
        long_text = (
            "【転送】1号 の回答（長文・改行セルフテスト）:\n"
            "> これは200字を超える長文と複数改行を含むメッセージの送信検証です。"
            "textarea が縦に伸びてツールバーが下へ移り、送信ボタン出現が遅れるケースでも"
            "コンポーザ内の送信ボタンを見失わず押せることを確認します。\n"
            "> 二行目の追加テキスト（ABCDE-12345）として十分な文字数を補い、"
            "実機の長文レイアウト切替と遅延レンダリングの双方を再現します。\n"
            "（以上、1号 から転送）"
        )
        long_result = await pane.inject_text(long_text)
        long_sent = await pane.evaluate_to_string("window.__lastSent || ''")
        wrong_click = await pane.evaluate_to_string("window.__wrongClick || ''")
        send_count = await pane.evaluate_to_string("String(window.__sendCount || 0)")
        checks.check("react-composer-long-multiline",
                     ok and len(long_text) > 200 and long_result.ok
                     and long_result.send_method == "button"
                     and long_sent == long_text and wrong_click == ""
                     and send_count == "2",
                     f"len={len(long_text)} got {long_result} wrong={wrong_click!r} count={send_count}")

        # probe（delivery）は host ガードで not-muse-host を返す
        pane.load_html(_load("delivery_variant.html"), "https://example.com/mock-external")
        await asyncio.sleep(0.8)
        probe = await pane.probe_delivery(MOCK_TEXT)
        checks.check("delivery-probe-not-muse-host",
                     probe is not None and (not probe.ok)
                     and probe.reason == "not-muse-host", f"got {probe}")

        # 合成 GTK 入力イベント（OffscreenWindow 実測用）:
        # button-press/release で入力欄にフォーカスし、key-press/release 'a' で
        # 文字が入ること（WebView が GTK の入力イベントをページへ届けているか）。
        pane.load_html(_load("standard.html"), "https://muse.ai/mock-synthetic")
        ok = await _wait_signals(pane, lambda s: s.chat_input_present
                                 and "mock-synthetic" in s.url)
        rect_json = await pane.evaluate_to_string(
            "JSON.stringify((function(){var r="
            "document.getElementById('input').getBoundingClientRect();"
            "return {x:r.x + r.width / 2, y:r.y + r.height / 2};})())")
        win = pane.view.get_window()
        synthetic_ok = False
        synthetic_detail = f"rect={rect_json!r} window={'yes' if win else 'no'}"
        if ok and win is not None and rect_json:
            try:
                coords = _json.loads(rect_json)
                _synthesize_click(win, coords.get("x", 0.0), coords.get("y", 0.0))
                await asyncio.sleep(0.4)
                _synthesize_key(win, "a")
                await asyncio.sleep(0.4)
                state_json = await pane.evaluate_to_string(
                    "JSON.stringify({active: document.activeElement ?"
                    " document.activeElement.id : '',"
                    " value: document.getElementById('input').value})")
                state = _json.loads(state_json or "{}")
                synthetic_ok = (state.get("active") == "input"
                                and "a" in (state.get("value") or ""))
                synthetic_detail += f" state={state}"
            except Exception as e:
                synthetic_detail += f" exception={e!r}"
        checks.check("synthetic-input-events", ok and synthetic_ok, synthetic_detail)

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
