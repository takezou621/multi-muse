"""ダイアログ類: 履歴 / プリセット編集 / タスク結果（クォーラム） / ナッジ設定。"""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from ..core import quorum
from ..core.history import HistoryRecord
from ..core.nudge import NudgeConfig
from ..core.tasks import PaneTaskStatus, TaskRecord, display_signature
from ..panes import PaneID
from ..stores import PresetStore
from ..web.pane import PaneController

_TIME_FMT = "%m/%d %H:%M:%S"


REFRESH_SECONDS = 2


def _make_dialog(title: str, parent: Optional[Gtk.Window], width: int,
                 height: int) -> Gtk.Dialog:
    dialog = Gtk.Dialog(title=title, transient_for=parent, modal=False)
    dialog.set_default_size(width, height)
    return dialog


def _refresh_while_open(dialog: Gtk.Dialog, signature: Callable[[], object],
                        render: Callable[[], None]) -> None:
    """REFRESH_SECONDS ごとに signature() を見て、変わったときだけ render() する。
    タイマーは dialog の destroy で必ず外す（response 以外の閉じ方でも漏れない）。"""
    last = {"sig": signature()}
    render()

    def tick() -> bool:
        sig = signature()
        if sig != last["sig"]:
            last["sig"] = sig
            render()
        return True

    timer = GLib.timeout_add_seconds(REFRESH_SECONDS, tick)
    dialog.connect("destroy", lambda *_: GLib.source_remove(timer))
    dialog.connect("response", lambda *_: dialog.destroy())


# ---- 履歴 ----

def show_history_dialog(parent: Gtk.Window, stores) -> Gtk.Dialog:
    dialog = _make_dialog("ローカル履歴", parent, 940, 560)
    box = dialog.get_content_area()
    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    header.pack_start(Gtk.Label(label=f"保存先: {stores.history.file}"
                                     f"（外部サービスなし・破損行 {stores.history.skipped_lines} 件無視）"),
                      False, False, 0)
    header.pack_start(Gtk.Label(), True, True, 0)
    export = Gtk.Button(label="Markdown エクスポート…")
    export.connect("clicked", lambda *_: _export_markdown(dialog, stores))
    header.pack_start(export, False, False, 0)
    box.pack_start(header, False, False, 6)

    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
    scroll.add(list_box)
    box.pack_start(scroll, True, True, 0)

    def render() -> None:
        for child in list_box.get_children():
            list_box.remove(child)
        for record in reversed(stores.history.records):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            time_label = Gtk.Label(label=record.timestamp.strftime(_TIME_FMT))
            time_label.get_style_context().add_class("dim-label")
            row.pack_start(time_label, False, False, 0)
            kind = Gtk.Label(label=record.kind_name())
            kind.set_size_request(84, -1)
            row.pack_start(kind, False, False, 0)
            summary = Gtk.Label(label=record.summary())
            summary.set_halign(Gtk.Align.START)
            summary.set_hexpand(True)
            summary.set_ellipsize(Pango.EllipsizeMode.END)
            summary.set_tooltip_text(record.summary())
            row.pack_start(summary, True, True, 0)
            list_box.pack_start(row, False, False, 1)
        if not stores.history.records:
            list_box.pack_start(Gtk.Label(label="履歴はまだありません。"), False, False, 12)
        list_box.show_all()

    _refresh_while_open(dialog, lambda: stores.history.revision, render)
    dialog.show_all()
    return dialog


def _export_markdown(dialog: Gtk.Window, stores) -> None:
    chooser = Gtk.FileChooserDialog(
        title="Markdown エクスポート", transient_for=dialog,
        action=Gtk.FileChooserAction.SAVE)
    chooser.add_buttons("キャンセル", Gtk.ResponseType.CANCEL,
                        "保存", Gtk.ResponseType.OK)
    chooser.set_current_name("multimuse-history.md")
    chooser.set_do_overwrite_confirmation(True)   # 既存ファイルの上書きは確認する
    if chooser.run() == Gtk.ResponseType.OK:
        path = chooser.get_filename()
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(stores.history.markdown_for_export())
            print(f"EXPORTED {path}")
        except OSError as e:
            print(f"エクスポート失敗: {e}")
    chooser.destroy()


# ---- プリセット編集 ----

def show_preset_editor(parent: Gtk.Window, preset_store: PresetStore) -> Gtk.Dialog:
    """編集は作業コピーに対して行い、「保存して閉じる」でだけストアへ反映する
    （キャンセル・ウィンドウを閉じた場合はメモリ上の定型文も元のまま）。"""
    working = PresetStore.detached_copy(preset_store)
    dialog = _make_dialog("プリセット編集", parent, 560, 480)
    box = dialog.get_content_area()
    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    header.pack_start(Gtk.Label(label="クリック送信・自動催促で使う文言。"
                                      f"{preset_store.path} に保存されます。"), False, False, 0)
    header.pack_start(Gtk.Label(), True, True, 0)
    add = Gtk.Button(label="追加")
    add.connect("clicked", lambda *_: (working.add(), _rerender()))
    header.pack_start(add, False, False, 0)
    box.pack_start(header, False, False, 6)

    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    scroll.add(rows_box)
    box.pack_start(scroll, True, True, 0)

    def _rerender() -> None:
        for child in rows_box.get_children():
            rows_box.remove(child)
        for index, preset in enumerate(working.presets):
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_view = Gtk.TextView()
            text_view.get_buffer().set_text(preset.text)
            text_view.set_size_request(-1, 52)
            text_view.get_buffer().connect(
                "changed", lambda buf, i=index:
                setattr(working.presets[i],
                        "text", buf.get_text(buf.get_start_iter(),
                                             buf.get_end_iter(), False)))
            row.pack_start(text_view, True, True, 0)
            footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            short = Gtk.Label(label=preset.short_label)
            short.get_style_context().add_class("dim-label")
            footer.pack_start(short, False, False, 0)
            footer.pack_start(Gtk.Label(), True, True, 0)
            remove = Gtk.Button(label="削除")
            remove.connect("clicked", lambda _b, i=index:
                           (working.remove_at(i), _rerender()))
            footer.pack_start(remove, False, False, 0)
            row.pack_start(footer, False, False, 0)
            rows_box.pack_start(row, True, True, 2)
        rows_box.show_all()

    _rerender()
    dialog.add_button("キャンセル", Gtk.ResponseType.CANCEL)
    dialog.add_button("保存して閉じる", Gtk.ResponseType.OK)

    def on_response(_d, resp) -> None:
        if resp == Gtk.ResponseType.OK:
            preset_store.replace_all(working.presets)
            try:
                preset_store.save()
            except OSError as e:
                print(f"プリセット保存失敗: {e}")
        dialog.destroy()

    dialog.connect("response", on_response)
    dialog.show_all()
    return dialog


# ---- タスク結果（クォーラム比較つき） ----

def _task_row(record: TaskRecord) -> Gtk.Widget:
    frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    header.pack_start(Gtk.Label(label=record.sent_at.strftime(_TIME_FMT)), False, False, 0)
    text_label = Gtk.Label(label=record.text)
    text_label.set_ellipsize(Pango.EllipsizeMode.END)
    text_label.set_hexpand(True)
    text_label.set_halign(Gtk.Align.START)
    header.pack_start(text_label, True, True, 0)
    done, failed, pending = record.status_counts
    header.pack_start(Gtk.Label(label=f"完了 {done} / 失敗 {failed} / 待ち {pending}"),
                      False, False, 0)
    frame.pack_start(header, False, False, 0)

    columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    answers: dict[PaneID, str] = {}
    for entry in record.entries:
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        status_text = {
            PaneTaskStatus.PENDING: "待ち",
            PaneTaskStatus.DONE: "完了（推定）" if entry.via_fallback else "完了",
            PaneTaskStatus.FAILED: "失敗",
            PaneTaskStatus.TIMEOUT: "タイムアウト",
        }[entry.status]
        color = {
            PaneTaskStatus.PENDING: "#f57900",
            PaneTaskStatus.DONE: "#4e9a06",
            PaneTaskStatus.FAILED: "#cc0000",
            PaneTaskStatus.TIMEOUT: "#888a85",
        }[entry.status]
        head = Gtk.Label()
        head.set_markup(f'<span color="{color}">●</span>'
                        f'<span size="9000"> {entry.pane.label} {status_text}</span>')
        head.set_halign(Gtk.Align.START)
        column.pack_start(head, False, False, 0)
        answer_scroll = Gtk.ScrolledWindow()
        answer_scroll.set_min_content_height(180)
        answer_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        answer = Gtk.Label(label=entry.answer or
                           ("回答待ち…" if entry.status == PaneTaskStatus.PENDING else "回答なし"))
        answer.set_halign(Gtk.Align.START)
        answer.set_valign(Gtk.Align.START)
        answer.set_line_wrap(True)
        answer_scroll.add(answer)
        column.pack_start(answer_scroll, True, True, 0)
        columns.pack_start(column, True, True, 0)
        if entry.status == PaneTaskStatus.DONE and entry.answer:
            answers[entry.pane] = entry.answer
    frame.pack_start(columns, True, True, 0)

    result = quorum.compare_answers(answers)
    quorum_label = Gtk.Label()
    quorum_label.set_halign(Gtk.Align.START)
    quorum_label.set_line_wrap(True)
    quorum_label.set_markup(
        f'<span size="9000">クォーラム: {result.summary}'
        f'（文字列類似度による目安で、内容の正しさは判定しません）</span>')
    frame.pack_start(quorum_label, False, False, 0)
    return frame


def show_results_dialog(parent: Gtk.Window, task_store) -> Gtk.Dialog:
    dialog = _make_dialog("タスク結果", parent, 1180, 660)
    box = dialog.get_content_area()
    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    header.pack_start(Gtk.Label(label="送信ごとに各ペインの回答を収集します（タイムアウト 10 分）"),
                      False, False, 0)
    header.pack_start(Gtk.Label(), True, True, 0)
    header.pack_start(Gtk.Label(label="完了すると自動で回答を取得します。"), False, False, 0)
    box.pack_start(header, False, False, 6)

    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    scroll.add(rows_box)
    box.pack_start(scroll, True, True, 0)

    def render() -> None:
        for child in rows_box.get_children():
            rows_box.remove(child)
        for record in task_store.records:
            rows_box.pack_start(_task_row(record), False, False, 0)
        if not task_store.records:
            rows_box.pack_start(Gtk.Label(
                label="タスクはまだありません。ブロードキャストバーで"
                      "「タスクとして記録」を有効にして送信してください。"), False, False, 12)
        rows_box.show_all()

    _refresh_while_open(dialog, lambda: display_signature(task_store.records), render)
    dialog.show_all()
    return dialog


# ---- ナッジ設定 ----

def show_nudge_dialog(parent: Gtk.Window, pane: PaneController, preset_labels: list[str],
                      on_start: Callable[[NudgeConfig], None],
                      on_stop: Callable[[], None]) -> Gtk.Dialog:
    dialog = _make_dialog(f"{pane.config.label} 自動催促", parent, 300, 280)
    box = dialog.get_content_area()
    box.set_spacing(8)
    box.set_margin_start(12)
    box.set_margin_end(12)
    box.set_margin_top(12)

    box.pack_start(Gtk.Label(label="ペインが待機中のときに選択した定型文を定期送信します。"
                                   "生成が始まると自動停止します。"), False, False, 0)

    interval = Gtk.SpinButton.new_with_range(1, 60, 1)
    interval.set_value(pane.nudge.config.interval_minutes)
    max_count = Gtk.SpinButton.new_with_range(1, 10, 1)
    max_count.set_value(pane.nudge.config.max_count)

    row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    row1.pack_start(Gtk.Label(label="間隔（分）"), False, False, 0)
    row1.pack_start(interval, False, False, 0)
    box.pack_start(row1, False, False, 0)
    row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    row2.pack_start(Gtk.Label(label="最大回数（上限必須）"), False, False, 0)
    row2.pack_start(max_count, False, False, 0)
    box.pack_start(row2, False, False, 0)

    preset_combo = Gtk.ComboBoxText()
    for label in preset_labels:
        preset_combo.append_text(label)
    preset_combo.set_active(min(pane.nudge.config.preset_index,
                                max(0, len(preset_labels) - 1)))
    row3 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    row3.pack_start(Gtk.Label(label="定型文"), False, False, 0)
    row3.pack_start(preset_combo, True, True, 0)
    box.pack_start(row3, False, False, 0)

    status = Gtk.Label(label="")
    box.pack_start(status, False, False, 0)

    def refresh_status() -> None:
        if pane.nudge_active:
            status.set_markup(f'<span color="#f57900">'
                              f'実行中: 残り {pane.nudge.remaining} 回 / '
                              f'送信済み {pane.nudge.sent_count} 回</span>')
        elif pane.nudge.stop_reason:
            status.set_text(f"停止: {pane.nudge.stop_reason}")

    refresh_status()

    def start_clicked(*_args) -> None:
        if not preset_labels:
            return
        config = NudgeConfig(interval.get_value_as_int(), max_count.get_value_as_int(),
                             preset_combo.get_active())
        on_start(config)
        dialog.destroy()

    def stop_clicked(*_args) -> None:
        pane.nudge.stop("手動停止")
        pane.nudge_active = False
        on_stop()
        dialog.destroy()

    buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    if pane.nudge_active:
        stop_btn = Gtk.Button(label="停止")
        stop_btn.connect("clicked", stop_clicked)
        buttons.pack_start(stop_btn, False, False, 0)
    else:
        start_btn = Gtk.Button(label="開始")
        start_btn.get_style_context().add_class("suggested-action")
        start_btn.set_sensitive(bool(preset_labels))
        start_btn.connect("clicked", start_clicked)
        buttons.pack_start(start_btn, False, False, 0)
    box.pack_start(buttons, False, False, 0)
    dialog.show_all()
    return dialog


# ---- 異常レポート ----

def show_crash_reports_dialog(parent: Gtk.Window, reports_dir, notifier,
                              set_clipboard=None) -> Gtk.Dialog:
    """異常レポート（crash-reports/ の .md）の一覧とコピー。

    set_clipboard（AppWindow._set_clipboard 等）を渡すと GTK のクリップボードに
    加えて wl-copy のフォールバックも使う（Wayland でダイアログやアプリ終了後も
    貼り付けられるように）。
    """
    dialog = _make_dialog("異常レポート", parent, 760, 420)
    box = dialog.get_content_area()
    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    header.pack_start(Gtk.Label(label=f"保存先: {reports_dir}"), False, False, 0)
    header.pack_start(Gtk.Label(), True, True, 0)
    copy_btn = Gtk.Button(label="最新のレポートをコピー")
    header.pack_start(copy_btn, False, False, 0)
    box.pack_start(header, False, False, 6)

    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
    scroll.add(list_box)
    box.pack_start(scroll, True, True, 0)

    def entries() -> list:
        try:
            return sorted(reports_dir.glob("*.md"), reverse=True)
        except Exception:
            return []

    def render() -> None:
        for child in list_box.get_children():
            list_box.remove(child)
        files = entries()
        # レポートが無いときはコピー・表示の各ボタンを無効化する
        copy_btn.set_sensitive(bool(files))
        for path in files[:50]:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name = Gtk.Label(label=path.name)
            name.set_halign(Gtk.Align.START)
            name.set_hexpand(True)
            name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            row.pack_start(name, True, True, 0)
            view_btn = Gtk.Button(label="内容")
            view_btn.connect("clicked", lambda _b, p=path: _show_report_text(dialog, p))
            row.pack_start(view_btn, False, False, 0)
            list_box.pack_start(row, False, False, 1)
        if not files:
            list_box.pack_start(Gtk.Label(label="異常レポートはありません。"),
                                False, False, 12)
        list_box.show_all()

    copy_btn.connect("clicked",
                     lambda *_: _copy_latest(dialog, entries(), notifier,
                                             set_clipboard))
    render()
    dialog.connect("response", lambda *_: dialog.destroy())
    dialog.show_all()
    return dialog


def _copy_latest(dialog: Gtk.Window, files: list, notifier,
                 set_clipboard=None) -> None:
    """最新のレポート本文をクリップボードへコピーする（通知で完了を知らせる）。

    set_clipboard があればそれ経由（GTK + wl-copy フォールバック）、
    なければ Gtk.Clipboard のみでコピーする。
    """
    if not files:
        return
    try:
        text = files[0].read_text(encoding="utf-8")
    except OSError as e:
        print(f"crash-report: 読み込み失敗: {e}")
        return
    if set_clipboard is not None:
        set_clipboard(text)
    else:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, Gtk as _Gtk
        clipboard = _Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(text, -1)
        clipboard.store()
    notifier.send("multi-muse 異常レポート", "最新の異常レポートをコピーしました")


def _show_report_text(parent: Gtk.Window, path) -> None:
    """レポート本文を 1 件ダイアログで見る。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        text = f"読み込み失敗: {e}"
    dialog = Gtk.Dialog(title=path.name, transient_for=parent, modal=False)
    dialog.set_default_size(720, 480)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    label = Gtk.Label(label=text)
    label.set_halign(Gtk.Align.START)
    label.set_valign(Gtk.Align.START)
    label.set_selectable(True)
    scroll.add(label)
    dialog.get_content_area().pack_start(scroll, True, True, 0)
    dialog.connect("response", lambda *_: dialog.destroy())
    dialog.show_all()
