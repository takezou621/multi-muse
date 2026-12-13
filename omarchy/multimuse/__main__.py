"""エントリポイント（__main__.py）。

使い方:
  python3 -m multimuse                       # アプリ本体を起動
  MULTIMUSE_DATA_DIR=... python3 -m multimuse --selftest-js
  MULTIMUSE_DATA_DIR=... python3 -m multimuse --selftest-delivery
  MULTIMUSE_DATA_DIR=... python3 -m multimuse --selftest-isolation write|read
  MULTIMUSE_DATA_DIR=... python3 -m multimuse --smoke-seconds 5
  MULTIMUSE_DATA_DIR=... python3 -m multimuse --snapshot /tmp/x/shot.png
  python3 -m multimuse --version             # 版と読み込んだパッケージの場所

- asyncio は GLibEventLoop（PyGObject の統合）で Gtk.Application.run() と同一ループ。
  Python 3.16 で削除される deprecated な policy API を使わない経路（S3c 検証済み）を使い、
  古い PyGObject では policy にフォールバックする。
- selftest / smoke / snapshot は MULTIMUSE_DATA_DIR 未設定なら即終了（実データ保護）。
- SIGTERM で app.quit()（flush 喪失防止、設計 R8）。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
from pathlib import Path


def install_asyncio_loop():
    """GLib と統合された asyncio ループを返す（GTK メインループで駆動される）。"""
    import gi
    gi.require_version("GLib", "2.0")
    from gi.repository import GLib
    try:
        # 推奨経路: policy API（Python 3.16 で削除予定）を使わない。
        # PyGObject 3.58 の MainLoop.run 内部もこの登録簿を使う。
        from gi.events import GLibEventLoopPolicy
        ctx = GLib.MainContext.get_thread_default()
        if ctx is None:
            ctx = GLib.MainContext.default()
        loop = GLibEventLoopPolicy._get_event_loop_for_context(ctx, force_implicit=True)
        if loop is not None:
            return loop
    except Exception:
        pass
    # フォールバック: deprecated だが古い PyGObject ではこれだけが動く
    from gi.events import GLibEventLoopPolicy
    asyncio.set_event_loop_policy(GLibEventLoopPolicy())
    return asyncio.get_event_loop()


def js_dir() -> Path:
    return Path(__file__).resolve().parent / "js"


def build_app(loop, paths, *, test_mode: bool, offscreen: bool = False):
    """Gtk.Application とウィンドウを作る。

    offscreen=True（--snapshot 用）: ウィンドウの中身を Gtk.OffscreenWindow に
    載せ替え、画面には何も出さない。"""
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, Gtk
    from .notify import Notifier
    from .stores import AppStores
    from .web.jsbridge import JSBundle
    from .web.pane import PaneController
    from .web.session import create_session
    from .panes import PANE_CONFIGS
    from .ui.window import AppWindow

    stores = AppStores(paths)
    bundle = JSBundle(js_dir())
    if not bundle.ok:
        print("JS 不整合: tools/extract_js.py を再実行してください "
              f"(mismatch={bundle.mismatched})", file=sys.stderr)

    accept_policy = str(stores.settings.get("cookie_accept_policy", "no-third-party"))
    safari_compat = bool(stores.settings.get("user_agent_safari_compat", False))
    sessions = [create_session(c.id.value, paths.pane_data_dir(c.dir_name),
                               paths.pane_cache_dir(c.dir_name),
                               accept_policy=accept_policy,
                               safari_compat_ua=safari_compat)
                for c in PANE_CONFIGS]
    panes = [PaneController(config, session, bundle, loop)
             for config, session in zip(PANE_CONFIGS, sessions)]

    app_id = "com.multimuse.app" + (".test" if test_mode else "")
    app = Gtk.Application(application_id=app_id,
                          flags=Gio.ApplicationFlags.FLAGS_NONE)
    window_holder: dict[str, object] = {}

    def activate(_app) -> None:
        if window_holder.get("window") is not None:
            return
        window = AppWindow(app, loop=loop, paths=paths, stores=stores,
                           bundle=bundle, notifier=Notifier(),
                           sessions=sessions, panes=panes,
                           application_id_suffix=".test" if test_mode else "")
        if not bundle.ok:
            print("WARNING: JS 不整合のため注入・抽出は失敗します", file=sys.stderr)
        if offscreen:
            _app.hold()   # 表示しないウィンドウでもアプリを保持する（quit で解放）
            root = window.get_child()
            window.remove(root)
            off = Gtk.OffscreenWindow()
            off.set_default_size(*window.get_default_size())
            off.add(root)
            off.show_all()
            window_holder["offscreen"] = off
        else:
            window.show_all()
        for pane in panes:
            pane.go_home()
        window_holder["window"] = window
        window_holder["panes"] = panes

    app.connect("activate", activate)
    return app, window_holder, stores


def run_gui(loop, paths, test_mode: bool) -> int:
    # 未捕捉例外（メイン + スレッド）を異常レポートへ。既存ハンドラは温存して連鎖。
    from . import __version__
    from .crash_reports import default_manager, install_excepthooks
    install_excepthooks(default_manager(paths.crash_reports_dir, __version__))

    app, holder, _stores = build_app(loop, paths, test_mode=test_mode)
    stop_control = start_control_server(app, holder, loop, paths)

    def on_sigterm(_signum, _frame) -> None:
        import gi
        gi.require_version("GLib", "2.0")
        from gi.repository import GLib
        GLib.idle_add(lambda: (app.quit(), False)[1])

    signal.signal(signal.SIGTERM, on_sigterm)
    signal.signal(signal.SIGINT, on_sigterm)
    try:
        return app.run(None)
    finally:
        stop_control()


def start_control_server(app, holder, loop, paths):
    """ウィンドウ（Coordinator）ができたら制御 API の Unix ソケットを開く。
    返り値は停止関数（冪等）。app の shutdown でもソケットとトークンを消す。
    開けなくてもアプリ本体は動かす。"""
    from .control.server import ControlServer
    from .control.service import ControlService
    from .paths import resolve_control_paths

    servers: list[ControlServer] = []
    relays: list = []

    async def start(server: ControlServer) -> None:
        try:
            started = await server.start()
        except Exception as e:
            print(f"control: 制御 API を開始できません（アプリは継続）: {e!r}", file=sys.stderr)
            return
        # any-to-any 中継は制御ソケットを取れた（= 唯一の稼働インスタンス）ときだけ動かす
        if started and server in servers:
            try:
                from .control.relay_worker import start_relay
                handle = start_relay(server.service, paths.state,
                                     test_override=paths.test_override)
            except Exception as e:
                print(f"relay: 中継を開始できません（アプリは継続）: {e!r}", file=sys.stderr)
                return
            if handle is not None:
                relays.append(handle)

    def on_activate(_app) -> None:
        # build_app の activate（ウィンドウ作成）の後に走る。再 activate では開き直さない
        if holder.get("window") is None or servers:
            return
        try:
            server = ControlServer(resolve_control_paths(), ControlService(
                holder["window"].coordinator, profile=paths.profile))
        except (Exception, SystemExit) as e:   # パス解決の SystemExit でもアプリは止めない
            print(f"control: 制御 API を開始できません（アプリは継続）: {e!r}", file=sys.stderr)
            return
        servers.append(server)
        loop.create_task(start(server))

    def stop() -> None:
        while relays:
            worker, task = relays.pop()
            worker.stop()   # 処理中の中継要求も止める
            task.cancel()
        while servers:
            servers.pop().stop()

    app.connect("activate", on_activate)
    app.connect("shutdown", lambda _app: stop())
    return stop


def run_smoke(loop, paths, seconds: float) -> int:
    """GUI 起動スモーク: 数秒動作して自ら終了する（スクリーンショットは撮らない）。"""
    import gi
    gi.require_version("GLib", "2.0")
    from gi.repository import GLib
    app, holder, _stores = build_app(loop, paths, test_mode=True)

    def report() -> bool:
        window = holder.get("window")
        realized = window is not None and window.get_window() is not None
        print(f"SMOKE: {'PASS' if realized else 'FAIL'} "
              f"({seconds:.0f}s 経過で終了, realized={realized})")
        app.quit()
        return False

    GLib.timeout_add(int(seconds * 1000), report)
    code = app.run(None)
    window = holder.get("window")
    realized = window is not None and window.get_window() is not None
    print(f"SMOKE: exit={code} realized={realized}")
    return 0 if realized else 1


SNAPSHOT_SETTLE_SECONDS = 12.0
SNAPSHOT_TIMEOUT_SECONDS = 45.0


def run_snapshot(loop, paths, png_path: Path) -> int:
    """4 ペインを読み込んだウィンドウ全体を PNG に保存して終了する（証跡用）。

    ディスプレイ未接続で grim が黒画面になる環境の代替。ウィンドウは画面に出さず
    Gtk.OffscreenWindow に載せ替えて描画する（ログイン操作はしない）。
    """
    import gi
    gi.require_version("GLib", "2.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib
    from .selftest.snapshot import save_offscreen_png

    app, holder, _stores = build_app(loop, paths, test_mode=True, offscreen=True)
    outcome: dict[str, object] = {"ok": False, "detail": "未実行"}

    async def do_capture() -> None:
        try:
            outcome.update(await save_offscreen_png(
                holder.get("offscreen"), holder.get("panes") or [], png_path))
        except Exception as e:   # 失敗しても必ず終了する
            outcome.update(ok=False, detail=f"例外: {e!r}")
        finally:
            app.quit()

    def capture() -> bool:
        loop.create_task(do_capture())
        return False

    def give_up() -> bool:
        outcome.update(ok=False, detail="タイムアウト")
        app.quit()
        return False

    def on_activate(_app) -> None:
        GLib.timeout_add(int(SNAPSHOT_SETTLE_SECONDS * 1000), capture)
        GLib.timeout_add(int(SNAPSHOT_TIMEOUT_SECONDS * 1000), give_up)

    app.connect("activate", on_activate)
    app.run(None)
    print(f"SNAPSHOT: {'PASS' if outcome.get('ok') else 'FAIL'} "
          f"path={png_path} {outcome.get('detail', '')}")
    return 0 if outcome.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="multimuse")
    parser.add_argument("--selftest-isolation", choices=["write", "read"],
                        help="セッション分離と永続化の自己テスト（テスト用データ必須）")
    parser.add_argument("--selftest-js", action="store_true",
                        help="モック HTML で注入/プローブ/抽出を検証（テスト用データ必須）")
    parser.add_argument("--selftest-delivery", action="store_true",
                        help="モックで到達確認ループの時間計測を検証（テスト用データ必須）")
    parser.add_argument("--smoke-seconds", type=float, default=None,
                        help="GUI 起動スモーク（指定秒後に自ら終了）")
    parser.add_argument("--snapshot", metavar="PNG", default=None,
                        help="4 ペインを読み込んだウィンドウ全体を PNG に保存して終了"
                             "（オフスクリーン描画・テスト用データ必須）")
    parser.add_argument("--version", action="store_true",
                        help="版と読み込んだパッケージの場所を表示")
    args = parser.parse_args(argv)

    if args.version:
        from . import __version__
        print(f"multimuse {__version__} ({Path(__file__).resolve().parent})")
        return 0

    test_mode = bool(args.selftest_isolation or args.selftest_js or args.selftest_delivery
                     or args.smoke_seconds is not None or args.snapshot)
    if test_mode:
        # テスト実行では既定で異常レポート送信を無効化する（実 Issue の誤送信防止）。
        # 送信経路を検証するときは MULTIMUSE_GH_BIN を設定するか、
        # MULTIMUSE_CRASH_REPORT で明示的に有効化する。
        if ("MULTIMUSE_CRASH_REPORT" not in os.environ
                and not os.environ.get("MULTIMUSE_GH_BIN")):
            os.environ["MULTIMUSE_CRASH_REPORT"] = "off"
    from .paths import ensure_dirs, guard_output_path, guard_test_paths, resolve_paths
    paths = resolve_paths()
    if test_mode:
        guard_test_paths(paths)
    snapshot_png = guard_output_path(Path(args.snapshot)) if args.snapshot else None
    ensure_dirs(paths)

    loop = install_asyncio_loop()

    if args.selftest_isolation:
        from .selftest.isolation import run_isolation
        return run_isolation(loop, paths, args.selftest_isolation)
    if args.selftest_js:
        from .selftest.js_mock import run_js_selftest
        return run_js_selftest(loop, paths)
    if args.selftest_delivery:
        from .selftest.delivery_timing import run_delivery_selftest
        return run_delivery_selftest(loop, paths)
    if args.smoke_seconds is not None:
        return run_smoke(loop, paths, args.smoke_seconds)
    if snapshot_png is not None:
        return run_snapshot(loop, paths, snapshot_png)
    return run_gui(loop, paths, test_mode=False)


if __name__ == "__main__":
    sys.exit(main())
