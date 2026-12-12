"""セッション分離と永続化の自己テスト（設計 §7 L3）。

127.0.0.1 のローカル HTTP サーバだけで実証する（muse.ai には一度もアクセスしない）:
- write: 各ペインが /set?pane=N で自分だけの Cookie（mm=pN）を受け取る。
  localStorage は /write-local で JS から書く。2 秒待って flush してから終了。
- read: 別プロセスで /echo?pane=N を読み、各ペインが自分の Cookie だけを受け取ったこと
  （他ペインの値が混ざらない・空でない）を検証する。localStorage と cookies.sqlite x4 も。
"""

from __future__ import annotations

import asyncio
import json
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

WRITE_LOCAL_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<script>
document.addEventListener('DOMContentLoaded', function() {{
  localStorage.setItem('mm', '{value}');
  window.__ls = 'written';
}});
</script></head><body>local</body></html>"""

_PANES = (1, 2, 3, 4)
# 各相が最後まで走ったときに揃うべき検査項目（件数照合で途中中断を FAIL にする）
EXPECTED_RESULT_KEYS: dict[str, frozenset[str]] = {
    "write": frozenset(f"{k}-p{n}" for n in _PANES
                       for k in ("localstorage-write", "cookie-js", "cookiemgr")),
    "read": frozenset([f"{k}-p{n}" for n in _PANES
                       for k in ("echo-cookie", "doc-cookie", "localstorage-persist")]
                      + ["cookies-sqlite-x4"]),
}

ECHO_PAGE = b"<!doctype html><html><head><meta charset='utf-8'></head><body>echo</body></html>"


class _Handler(BaseHTTPRequestHandler):
    received: dict[int, str] = {}

    def _send(self, body: bytes, cookie: Optional[str] = None) -> None:
        self.send_response(200)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        pane = -1
        if "pane=" in self.path:
            try:
                pane = int(self.path.split("pane=")[1].split("&")[0])
            except ValueError:
                pane = -1
        if pane not in (1, 2, 3, 4):
            self.send_response(404)
            self.end_headers()
            return
        if path == "/set":
            self._send(b"<!doctype html><html><head><meta charset='utf-8'></head><body>set</body></html>",
                       cookie=f"mm=p{pane}; Path=/; Max-Age=86400")
        elif path == "/write-local":
            body = WRITE_LOCAL_PAGE.format(value=f"p{pane}").encode()
            self._send(body)
        elif path == "/echo":
            _Handler.received[pane] = self.headers.get("Cookie", "")
            self._send(ECHO_PAGE)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args) -> None:  # 静かにする
        pass


def start_server(record_dir) -> tuple[ThreadingHTTPServer, int]:
    """ローカルサーバを起こす。write 相は空きポートを選んで記録し、read 相は同じ
    ポートを再利用する（localStorage が origin 単位のため、プロセスをまたいで
    永続を検証するには同じポート＝同じ origin が必要）。"""
    port_file = record_dir / "isolation-port.txt"
    port = 0
    if port_file.exists():
        try:
            port = int(port_file.read_text(encoding="utf-8").strip())
        except ValueError:
            port = 0
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    actual = server.server_address[1]
    if port == 0:
        port_file.parent.mkdir(parents=True, exist_ok=True)
        port_file.write_text(str(actual) + "\n", encoding="utf-8")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, actual


class _Harness:
    """4 ペイン分の独立セッションをオフスクリーンで動かす最小構成。"""

    def __init__(self, loop: asyncio.AbstractEventLoop, paths):
        from gi.repository import Gtk
        from ..panes import PANE_CONFIGS
        from ..web.jsbridge import JSBundle
        from ..web.pane import PaneController
        from ..web.session import create_session

        self.window = Gtk.OffscreenWindow()
        self.window.set_default_size(1024, 768)
        grid = Gtk.Grid()
        self.window.add(grid)
        self.bundle = JSBundle(Path(__file__).resolve().parent.parent / "js")
        self.sessions = [create_session(c.id.value, paths.pane_data_dir(c.dir_name),
                                        paths.pane_cache_dir(c.dir_name))
                         for c in PANE_CONFIGS]
        self.panes = [PaneController(c, s, self.bundle, loop)
                      for c, s in zip(PANE_CONFIGS, self.sessions)]
        for index, pane in enumerate(self.panes):
            pane.view.set_size_request(300, 200)
            grid.attach(pane.view, index % 2, index // 2, 1, 1)
        self.window.show_all()

    def load_all(self, template: str) -> None:
        for pane in self.panes:
            pane.load_url(template.format(n=pane.config.id.value))


async def _wait_js(pane, predicate_js: str, expected: str,
                   timeout: float = 10.0) -> tuple[bool, Optional[str]]:
    """JS の結果が expected に一致するまでポーリングする。"""
    deadline = asyncio.get_event_loop().time() + timeout
    last: Optional[str] = None
    while asyncio.get_event_loop().time() < deadline:
        value = await pane.evaluate_to_string(predicate_js)
        last = value
        if value == expected:
            return True, value
        await asyncio.sleep(0.25)
    return False, last


async def _check_cookie_manager(session, pane_value: int, base_uri: str) -> bool:
    done = asyncio.Event()
    got: dict[str, str] = {}

    def on_cookies(cm, result) -> None:
        try:
            for cookie in cm.get_cookies_finish(result):
                got[cookie.get_name()] = cookie.get_value()
        except Exception:
            pass
        finally:
            done.set()

    cm = session.context.get_cookie_manager()
    cm.get_cookies(base_uri, None, on_cookies)
    try:
        await asyncio.wait_for(done.wait(), timeout=10)
    except asyncio.TimeoutError:
        return False
    return got.get("mm") == f"p{pane_value}"


def run_isolation(loop, paths, mode: str) -> int:
    """Gtk.Application.run() で GLibEventLoop を駆動する（S3c 検証済みパターン）。"""
    import gi
    gi.require_version("GLib", "2.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    server, port = start_server(paths.data)
    base = f"http://127.0.0.1:{port}"
    results: dict[str, bool] = {}
    failures: list[str] = []
    holder: dict[str, object] = {}

    app = Gtk.Application(application_id="com.multimuse.app.test.isolation")

    async def write_phase(app) -> None:
        harness: _Harness = holder["harness"]
        # 1) localStorage を各ペインの origin に書く
        harness.load_all(base + "/write-local?pane={n}")
        for pane in harness.panes:
            n = pane.config.id.value
            ok, value = await _wait_js(pane, "localStorage.getItem('mm') || ''", f"p{n}")
            results[f"localstorage-write-p{n}"] = ok
            if not ok:
                failures.append(f"p{n}: ls write={value!r}")
        # 2) Cookie を各ペインが自分だけ受け取る
        harness.load_all(base + "/set?pane={n}")
        for pane in harness.panes:
            n = pane.config.id.value
            expected = f"mm=p{n}"
            ok, value = await _wait_js(pane, "document.cookie", expected)
            results[f"cookie-js-p{n}"] = ok
            if not ok:
                failures.append(f"p{n}: cookie={value!r}")
        # 3) CookieManager でも確認
        for session, pane in zip(harness.sessions, harness.panes):
            ok = await _check_cookie_manager(session, pane.config.id.value, base + "/")
            results[f"cookiemgr-p{pane.config.id.value}"] = ok
        # 4) flush を待ってから正常終了
        await asyncio.sleep(2.0)
        print("SELFTEST write: " + json.dumps(results, ensure_ascii=False))
        app.quit()

    async def read_phase(app) -> None:
        harness: _Harness = holder["harness"]
        _Handler.received.clear()
        harness.load_all(base + "/echo?pane={n}")
        await asyncio.sleep(3.0)
        for pane in harness.panes:
            n = pane.config.id.value
            expected = f"mm=p{n}"
            received = _Handler.received.get(n, "")
            ok = received == expected
            results[f"echo-cookie-p{n}"] = ok
            if not ok:
                failures.append(f"p{n}: received={received!r} expected={expected!r}")
            value = await pane.evaluate_to_string("document.cookie")
            results[f"doc-cookie-p{n}"] = (value == expected)
            if value != expected:
                failures.append(f"p{n}: doc.cookie={value!r}")
            ls = await pane.evaluate_to_string("localStorage.getItem('mm') || ''")
            results[f"localstorage-persist-p{n}"] = (ls == f"p{n}")
            if ls != f"p{n}":
                failures.append(f"p{n}: ls={ls!r}")
        sqlite_ok = all((paths.pane_data_dir(f"p{n}") / "cookies.sqlite").exists()
                        for n in (1, 2, 3, 4))
        results["cookies-sqlite-x4"] = sqlite_ok
        print("SELFTEST read: " + json.dumps(results, ensure_ascii=False))
        print("SELFTEST received: " + json.dumps(_Handler.received))
        app.quit()

    state = {"completed": False, "error": None}

    async def guarded(phase_fn, a) -> None:
        """例外で途中終了したら FAIL にする（results が部分的に全 True でも PASS にしない）。"""
        try:
            await phase_fn(a)
            state["completed"] = True
        except Exception:
            state["error"] = traceback.format_exc()
            print("SELFTEST EXCEPTION (FAIL):\n" + state["error"])
            a.quit()

    def activate(a) -> None:
        a.hold()   # OffscreenWindow はアプリのウィンドウとして数えられないため明示保持
        try:
            holder["harness"] = _Harness(loop, paths)
        except Exception:
            state["error"] = traceback.format_exc()
            print("SELFTEST EXCEPTION (FAIL):\n" + state["error"])
            a.quit()
            return
        holder["task"] = loop.create_task(
            guarded(write_phase if mode == "write" else read_phase, a))
        GLib.timeout_add(60000, lambda: (print("SELFTEST TIMEOUT (FAIL)"),
                                         a.quit(), False)[2])

    app.connect("activate", activate)
    app.run(None)
    server.shutdown()

    expected = EXPECTED_RESULT_KEYS[mode]
    ok = (state["completed"] and state["error"] is None
          and set(results) == expected and all(results.values()))
    if set(results) != expected:
        failures.append(f"チェック項目の不一致: 不足={sorted(expected - set(results))} "
                        f"余分={sorted(set(results) - expected)}")
    print(f"SELFTEST isolation-{mode} SUMMARY {'PASS' if ok else 'FAIL'} "
          + json.dumps(failures, ensure_ascii=False))
    return 0 if ok else 1
