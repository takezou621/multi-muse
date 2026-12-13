"""到達確認の時間計測セルフテスト（設計 §7.2）。

本番と同じ DeliveryTiming で、4 ペインに 4 シナリオずつ 3 バッチで並列実行する。
各シナリオで送信開始を t0 とし、t_appear / t_react / t_final / t_notified と
PASS|FAIL を出力する。

- 通知の記録: MULTIMUSE_NOTIFY_CMD に一時ファイルへ追記するコマンドを指定する
  （時刻も記録し、未達通知が t0 から 60 秒以内に届いたことをバッチごとに判定する）。
- 合否: 全シナリオで t_final（未達の通知まで）≤ 60 秒、delivered 系で t_react ≤ 20 秒、
  各モードの表どおり。SUMMARY 行と期待件数（全シナリオ + 配線検証 2 件）を照合する。
- 3 バッチ目はシナリオ数だけを start する（空きペインに delivery を積まない）。
- coordinator 配線の検証（on_finish / on_publish、履歴への delivery 記録）も行う。
- MULTIMUSE_DATA_DIR が必須（__main__ の test_mode 経由で保証される）。
"""

from __future__ import annotations

import asyncio
import os
import time
import traceback
from pathlib import Path

from ..core.delivery import DeliveryIssue, DeliveryPhase
from .js_mock import _Checks

JS_DIR = Path(__file__).resolve().parent.parent / "js"

SCENARIO_BATCHES = [
    ["normal", "drop-first", "ignore-first-click", "late-render"],
    ["no-render", "late-composer", "silent", "no-submit"],
    ["approval", "login"],
]
SCENARIO_COUNT = 10
# coordinator 配線の検証（on_finish / on_publish / 履歴記録）のチェック数
WIRING_CHECKS = 2
SELFTEST_TEXT = "【multi-muse 到達確認セルフテスト】このメッセージには「OK」とだけ返答してください。"
READY_TIMEOUT_SECONDS = 15.0
BATCH_FINISH_GRACE_SECONDS = 8.0


def _load_fixture(rel: str) -> str:
    return (JS_DIR / "fixtures" / rel).read_text(encoding="utf-8").split("\n", 1)[1]


def _judge(mode: str, snapshot, send_count: int, notified: bool,
           t_notified: float = None) -> bool:
    """設計 §7.2 の合否基準。snapshot は DeliverySnapshot。
    未達系は通知そのものに加え、通知が 60 秒以内に届いたことも要求する。"""
    if snapshot is None:
        return False
    t_appear = snapshot.t_appear if snapshot.t_appear is not None else 99.0
    t_react = snapshot.t_react if snapshot.t_react is not None else 99.0
    notified_ok = notified and (t_notified is None or t_notified <= 60.0)
    if mode == "normal":
        return (snapshot.phase == DeliveryPhase.DELIVERED and snapshot.attempts == 1
                and send_count == 1 and t_appear <= 3 and t_react <= 5)
    if mode == "drop-first":
        return (snapshot.phase == DeliveryPhase.DELIVERED and snapshot.attempts == 2
                and send_count == 2 and t_react <= 20)
    if mode == "ignore-first-click":
        return (snapshot.phase == DeliveryPhase.DELIVERED and snapshot.attempts == 1
                and snapshot.resubmits == 1 and send_count == 1 and t_react <= 10)
    if mode == "late-render":
        return (snapshot.phase == DeliveryPhase.DELIVERED and snapshot.attempts == 1
                and 6 <= t_appear <= 8)
    if mode == "no-render":
        return (snapshot.phase == DeliveryPhase.DELIVERED and snapshot.attempts == 1
                and not snapshot.appearance_verified)
    if mode == "late-composer":
        return snapshot.phase == DeliveryPhase.DELIVERED and t_react <= 16
    if mode == "silent":
        return (snapshot.phase == DeliveryPhase.UNDELIVERED
                and snapshot.issue == DeliveryIssue.NO_REACTION and snapshot.attempts == 1
                and snapshot.elapsed <= 56 and notified_ok)
    if mode == "no-submit":
        return (snapshot.phase == DeliveryPhase.UNDELIVERED
                and snapshot.issue in (DeliveryIssue.SEND_NOT_CONFIRMED,
                                       DeliveryIssue.SEND_BUTTON_MISSING)
                and send_count == 0 and snapshot.elapsed <= 56 and notified_ok)
    if mode == "approval":
        return (snapshot.phase == DeliveryPhase.UNDELIVERED
                and snapshot.issue == DeliveryIssue.APPROVAL_WAITING and snapshot.attempts == 0
                and snapshot.elapsed <= 56 and notified_ok)
    if mode == "login":
        return (snapshot.phase == DeliveryPhase.UNDELIVERED
                and snapshot.issue == DeliveryIssue.LOGGED_OUT and snapshot.attempts == 0
                and snapshot.elapsed <= 56 and notified_ok)
    return False


def _read_notifications(path: Path) -> list[tuple[str, float]]:
    """通知ファイルを (タイトル, epoch 秒) の列で読む（L1: 通知時刻の測定用）。"""
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
    except (OSError, FileNotFoundError):
        return []
    out = []
    for line in lines:
        if not line.strip():
            continue
        parts = line.split("\t")
        title = parts[0]
        try:
            ts = float(parts[2]) if len(parts) > 2 else 0.0
        except ValueError:
            ts = 0.0
        out.append((title, ts))
    return out


def run_delivery_selftest(loop, paths) -> int:
    import gi
    gi.require_version("GLib", "2.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    from ..coordinator import Coordinator
    from ..core.delivery import DeliveryOrigin, STANDARD_TIMING
    from ..notify import Notifier
    from ..panes import PANE_CONFIGS
    from ..stores import AppStores
    from ..web.jsbridge import JSBundle
    from ..web.pane import PaneController
    from ..web.session import create_session

    # 通知を一時ファイルへ追記するコマンドに差し替える（Notifier は送信時に env を読む）。
    # 3 列目に通知の時刻（epoch 秒）を記録して t_notified を測る。
    notify_file = paths.data / "selftest-delivery-notify.log"
    os.environ["MMNOTIFYFILE"] = str(notify_file)
    os.environ["MULTIMUSE_NOTIFY_CMD"] = (
        'sh -c \'printf "%s\\t%s\\t%s\\n" "$1" "$2" "$(date +%s.%N)" >> "$MMNOTIFYFILE"\'')

    checks = _Checks()
    holder: dict[str, object] = {}
    app = Gtk.Application(application_id="com.multimuse.app.test.delivery")

    async def wait_ready(panes, batch) -> bool:
        from ..core.state import decode_signals
        deadline = time.monotonic() + READY_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            all_ready = True
            for index, mode in enumerate(batch):
                pane = panes[index]
                signals = await pane.probe_signals()
                if signals is None or "mock-delivery" not in signals.url:
                    all_ready = False
                    break
                if mode == "approval" and not signals.approval_dialog:
                    all_ready = False
                    break
                if mode == "login" and not signals.login_form:
                    all_ready = False
                    break
                if mode in ("approval", "login", "late-composer"):
                    continue   # late-composer は初期は入力欄なし
                if not signals.chat_input_present:
                    all_ready = False
                    break
            if all_ready:
                return True
            await asyncio.sleep(0.25)
        return False

    async def body() -> None:
        bundle = JSBundle(JS_DIR)
        sessions = [create_session(f"p{i + 1}", paths.pane_data_dir(f"p{i + 1}"),
                                   paths.pane_cache_dir(f"p{i + 1}"))
                    for i in range(4)]
        panes = [PaneController(config, session, bundle, loop)
                 for config, session in zip(PANE_CONFIGS, sessions)]
        holder["panes"] = panes

        grid = Gtk.Grid()
        for index, pane in enumerate(panes):
            pane.view.set_size_request(480, 360)
            grid.attach(pane.view, index % 2, index // 2, 1, 1)
        offscreen = holder["offscreen"]
        offscreen.add(grid)
        offscreen.show_all()

        stores = AppStores(paths)
        coordinator = Coordinator(panes, stores, Notifier(), loop)
        coordinator.start()
        holder["coordinator"] = coordinator

        # L3: 本番と同じ coordinator 配線（終端処理と UI への publish）が効いていること
        checks.check("delivery-coordinator-wiring",
                     coordinator.deliveries.on_finish is not None
                     and coordinator.deliveries.on_publish is not None,
                     "on_finish / on_publish が未配線")

        for batch in SCENARIO_BATCHES:
            # L1: バッチ開始時点までの通知行は前のバッチのもの。このバッチでは
            # その後ろに増えた行だけを見る
            prior_count = len(_read_notifications(notify_file))
            for index, mode in enumerate(batch):
                if mode == "login":
                    panes[index].load_html(_load_fixture("login_variant.html"),
                                           "https://muse.ai/mock-delivery-login")
                else:
                    panes[index].load_html(_load_fixture("delivery_variant.html"),
                                           f"https://muse.ai/mock-delivery?mode={mode}")
            if not await wait_ready(panes, batch):
                for mode in batch:
                    checks.check(f"delivery-{mode}", False, "モックが準備できません")
                continue
            # 本番と同じ入口（DeliveryRunner）で delivery を開始する（L2: バッチの
            # シナリオ数だけを start する。3 バッチ目で空きペインに start しない）
            batch_start = time.time()
            for index, _mode in enumerate(batch):
                coordinator.deliveries.start(panes[index], SELFTEST_TEXT,
                                             DeliveryOrigin.BROADCAST,
                                             require_empty_input=False)
            finish_deadline = time.monotonic() + STANDARD_TIMING.deadline + BATCH_FINISH_GRACE_SECONDS
            notified_at: dict[int, float] = {}
            while time.monotonic() < finish_deadline:
                # このバッチで新しく出た未達通知の発生時刻（t0 からの経過秒）を記録する
                current = _read_notifications(notify_file)
                for index, _mode in enumerate(batch):
                    if index in notified_at:
                        continue
                    label = f"{panes[index].config.label} 未達"
                    for title, ts in current[prior_count:]:
                        if title == label and ts >= batch_start:
                            notified_at[index] = max(ts - batch_start, 0.0)
                            break
                if all(not coordinator.deliveries.deliveries[panes[i].config.id].phase.is_running
                       for i, _ in enumerate(batch)):
                    break
                await asyncio.sleep(0.5)
            for index, mode in enumerate(batch):
                pane = panes[index]
                snapshot = coordinator.deliveries.deliveries.get(pane.config.id)
                send_raw = await pane.evaluate_to_string("String(window.__sendCount || 0)")
                send_count = int(send_raw) if (send_raw or "").isdigit() else 0
                t_notified = notified_at.get(index)
                notified = t_notified is not None
                outcome = ("delivered" if snapshot and snapshot.phase.value == "delivered"
                           else "undelivered" if snapshot and snapshot.phase.value == "undelivered"
                           else "timeout")
                ok = _judge(mode, snapshot, send_count, notified, t_notified)
                issue = snapshot.issue.value if snapshot and snapshot.issue else "-"
                fmt = lambda v: "-" if v is None else f"{v:.1f}"
                print(f"SELFTEST-DELIVERY {mode} outcome={outcome} issue={issue} "
                      f"attempts={snapshot.attempts if snapshot else -1} "
                      f"resubmits={snapshot.resubmits if snapshot else -1} "
                      f"sendCount={send_count} "
                      f"t_appear={fmt(snapshot.t_appear) if snapshot else '-'} "
                      f"t_react={fmt(snapshot.t_react) if snapshot else '-'} "
                      f"t_final={fmt(snapshot.elapsed) if snapshot else '-'} "
                      f"t_notified={fmt(t_notified)} "
                      f"notified={notified} {'PASS' if ok else 'FAIL'}")
                checks.check(f"delivery-{mode}", ok,
                             f"got {snapshot}")

        # L3: 終端処理が coordinator 経由で履歴に記録されていること
        delivery_records = sum(1 for r in stores.history.records
                               if getattr(r, "kind", None) == "delivery")
        checks.check("delivery-coordinator-history",
                     delivery_records >= SCENARIO_COUNT,
                     f"delivery 履歴が {delivery_records} 件（期待 {SCENARIO_COUNT} 件以上）")

    async def phase(a) -> None:
        try:
            await body()
            checks.completed = True
        except Exception:
            checks.error = traceback.format_exc()
            print("SELFTEST-DELIVERY EXCEPTION (FAIL):\n" + checks.error)
        finally:
            print(f"SELFTEST-DELIVERY SUMMARY pass={checks.passed} fail={checks.failed} "
                  f"total={checks.total} expected={SCENARIO_COUNT + WIRING_CHECKS} "
                  f"completed={checks.completed}")
            a.quit()

    def activate(a) -> None:
        a.hold()   # OffscreenWindow はアプリのウィンドウとして数えられないため明示保持
        offscreen = Gtk.OffscreenWindow()
        offscreen.set_default_size(1024, 768)
        holder["offscreen"] = offscreen
        holder["task"] = loop.create_task(phase(a))
        GLib.timeout_add(300_000, lambda: (print("SELFTEST-DELIVERY TIMEOUT (FAIL)"),
                                           a.quit(), False)[2])

    app.connect("activate", activate)
    app.run(None)
    ok = checks.verdict(SCENARIO_COUNT + WIRING_CHECKS)
    print(f"SELFTEST-DELIVERY RESULT {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1
