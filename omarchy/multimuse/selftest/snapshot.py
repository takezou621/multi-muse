"""--snapshot: オフスクリーン描画したウィンドウ全体を PNG に保存する（証跡用）。

1. Gtk.OffscreenWindow.get_pixbuf() で GTK 部分（ラベルバー・一斉送信バー等）を描く。
2. WebView は合成描画のため 1 に写らないことがあるので、各ペインの
   WebView.get_snapshot()（WebKit 自身の描画）を自分の位置に重ねる。
3. 各ペインのスナップショットが取れたか・単色（空白）でないかを detail に正直に書く。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

SNAPSHOT_TIMEOUT_SECONDS = 10.0


async def _webview_snapshot(view, loop: asyncio.AbstractEventLoop):
    """WebView.get_snapshot を Future に変える。失敗時は None。"""
    import gi
    gi.require_version("WebKit2", "4.1")
    from gi.repository import WebKit2

    future: asyncio.Future = loop.create_future()

    def on_done(v, result) -> None:
        if future.done():
            return
        try:
            future.set_result(v.get_snapshot_finish(result))
        except Exception:
            future.set_result(None)

    view.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.NONE,
                      None, on_done)
    try:
        return await asyncio.wait_for(future, SNAPSHOT_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return None


def _is_uniform(surface) -> bool | None:
    """cairo ImageSurface がほぼ単色（= 何も描かれていない）か。判定不能なら None。"""
    try:
        surface.flush()
        data = bytes(surface.get_data())
    except Exception:
        return None
    if not data:
        return True
    step = max(4, (len(data) // 4096) // 4 * 4)
    samples = {data[i:i + 4] for i in range(0, len(data) - 3, step)}
    return len(samples) <= 2


async def save_offscreen_png(offscreen, panes, png_path: Path) -> dict:
    """offscreen の中身 + 各ペインの WebView スナップショットを png_path に保存する。"""
    import cairo
    import gi
    gi.require_foreign("cairo")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk

    if offscreen is None:
        return {"ok": False, "detail": "オフスクリーンウィンドウがありません"}
    loop = asyncio.get_event_loop()
    pixbuf = offscreen.get_pixbuf()
    if pixbuf is None:
        return {"ok": False, "detail": "オフスクリーン描画を取得できません"}
    width, height = pixbuf.get_width(), pixbuf.get_height()
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    cr = cairo.Context(surface)
    Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
    cr.paint()

    notes: list[str] = []
    drawn = 0
    for pane in panes:
        label = pane.config.label
        snap = await _webview_snapshot(pane.view, loop)
        if snap is None:
            notes.append(f"{label}=snapshot失敗")
            continue
        coords = pane.view.translate_coordinates(offscreen, 0, 0)
        if not coords:
            notes.append(f"{label}=位置不明")
            continue
        x, y = coords[0], coords[1]
        blank = _is_uniform(snap)
        cr.save()
        cr.set_source_surface(snap, x, y)
        cr.paint()
        cr.restore()
        drawn += 1
        verdict = {True: "空白(単色)", False: "描画あり", None: "判定不能"}[blank]
        notes.append(f"{label}={verdict}"
                     f"@{pane.view.get_uri() or '-'}")

    png_path.parent.mkdir(parents=True, exist_ok=True)
    surface.write_to_png(str(png_path))
    ok = png_path.exists() and png_path.stat().st_size > 0
    detail = f"{width}x{height} webview={drawn}/{len(panes)} " + " ".join(notes)
    return {"ok": ok, "detail": detail}
