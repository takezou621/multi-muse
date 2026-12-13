"""異常レポートの保存と送信（gi 非依存。subprocess + threading）。

- 保存: crash_reports_dir（paths.state 配下）へ .md と .json を書く
  （0600、直近 20 ペアを保持）。ディレクトリは 0700。保存先がシンボリック
  リンクなら書かない。書き込みは O_EXCL + O_NOFOLLOW の一時ファイル →
  os.replace で原子的に行う。
- 送信: gh CLI（`gh issue create --repo takezou621/multi-muse --title …
  --body-file -`）で GitHub Issue を作る。本文は stdin で渡す（送信前に
  保存済み .md が prune で消える競合を避ける）。非同期（デーモンスレッド）・
  タイムアウト 15 秒・失敗してもリトライしない。トークンをアプリに埋め込まない。
- gh 不在・未認証・送信失敗はローカル保存のみでフォールバックし、例外を外へ出さない。
  送信に失敗したら抑制の記録を元に戻す（次回の異常で再送できるようにする）。
- 無効化: MULTIMUSE_CRASH_REPORT=off で送信も保存もしない（ディレクトリも作らない）。
- gh の場所: MULTIMUSE_GH_BIN で上書き可（検証でモック gh を差し込むため）。
- 送信抑制: 同一異常（kind + ペイン）は 10 分以内に再送しない。最終送信時刻は
  crash-reports 配下の状態ファイルに永続化する（起動直後クラッシュの連投も防ぐ）。
- 未捕捉例外: 例外メッセージは含めず、スタックフレームと例外型名だけをレポートする。
  送信は同期（上限 15 秒）。失敗後は SYNC_FAIL_COOLDOWN_SECONDS の間同期送信しない
  （GTK コールバックで例外が連続しても UI が毎回フリーズしないようにするため）。
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback as tb_module
from pathlib import Path
from typing import Callable, Optional

from .core import crash_report
from .core.crash_report import CrashReport

SEND_TIMEOUT_SECONDS = 15.0
NOTIFY_SENT = "異常を検知し自動で報告しました"
NOTIFY_LOCAL = "異常を検知しローカルに保存しました"
NOTIFY_TITLE = "multi-muse 異常レポート"
# 同期送信（未捕捉例外）が失敗したあとの冷却時間。冷却中はローカル保存のみ行い、
# UI スレッドが送信のたび SEND_TIMEOUT_SECONDS フリーズする連鎖を防ぐ。
SYNC_FAIL_COOLDOWN_SECONDS = 60.0


def disabled_by_env() -> bool:
    """MULTIMUSE_CRASH_REPORT=off かどうか（大文字小文字を区別しない）。"""
    return os.environ.get("MULTIMUSE_CRASH_REPORT", "").strip().lower() == "off"


def linux_os_version() -> str:
    """/etc/os-release の PRETTY_NAME（取れなければ空文字）。"""
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return ""


class CrashReportManager:
    """保存・送信・抑制の実処理。UI からはコールバック経由で通知だけ受ける。"""

    def __init__(self, *, reports_dir: Path, app_version: str,
                 platform: str = crash_report.PLATFORM_OMARCHY,
                 os_version: str = "", engine_version: str = "",
                 notify: Optional[Callable[[str, str], None]] = None,
                 suppress_window_seconds: float = crash_report.SUPPRESS_WINDOW_SECONDS,
                 send_timeout_seconds: float = SEND_TIMEOUT_SECONDS,
                 home: Optional[str] = None):
        self.reports_dir = reports_dir
        self.app_version = app_version
        self.platform = platform
        self.os_version = os_version
        self.engine_version = engine_version
        self.notify = notify
        self.suppress_window_seconds = suppress_window_seconds
        self.send_timeout_seconds = send_timeout_seconds
        self.home = home
        self.enabled = not disabled_by_env()
        self._last_sent: dict[str, float] = {}
        self._sync_fail_at: Optional[float] = None
        self._lock = threading.Lock()
        if self.enabled:
            self._last_sent = self._load_state()

    # ---- 公開 API ----

    def set_notify(self, notify: Optional[Callable[[str, str], None]]) -> None:
        self.notify = notify

    def set_engine_version(self, version: str) -> None:
        self.engine_version = version

    def report_web_process_terminated(self, *, pane: int, reason: str = "",
                                      url: str = "",
                                      restarts: Optional[int] = None,
                                      media_disabled_reason: Optional[str] = None
                                      ) -> None:
        """Web プロセス終了。初回だけ送り、以降は 10 分抑制。"""
        self._handle(kind=crash_report.KIND_WEB_PROCESS, pane=pane,
                     reason=reason or "terminated", url=url, restarts=restarts,
                     media_disabled_reason=media_disabled_reason)

    def report_crash_loop_stopped(self, *, pane: int, url: str = "",
                                  restarts: int = 0,
                                  media_disabled_reason: Optional[str] = None
                                  ) -> None:
        """クラッシュループ上限到達。kind が別キーなので通常の抑制判定に従う。"""
        self._handle(kind=crash_report.KIND_CRASH_LOOP, pane=pane,
                     reason="crash-loop-stopped", url=url, restarts=restarts,
                     media_disabled_reason=media_disabled_reason)

    def report_uncaught_exception(self, *, exc_type=None, exc_value=None,
                                  exc_tb=None, thread_name: str = "") -> None:
        """未捕捉例外（excepthook / threading.excepthook から）。

        例外メッセージ（exc_value の本文）は会話内容やトークンを含みうるため
        レポートしない。例外型名とスタックフレーム（format_tb）だけを送る。
        """
        reason = getattr(exc_type, "__name__", None) or "exception"
        if thread_name:
            reason += f" (thread: {thread_name})"
        tb_text = "".join(tb_module.format_tb(exc_tb)) if exc_tb is not None else ""
        # excepthook 経由ではこの後プロセスが終了しうるため同期送信する
        self._handle(kind=crash_report.KIND_UNCAUGHT, pane=None, reason=reason,
                     traceback_text=tb_text, sync_send=True)

    # ---- 内部 ----

    def _handle(self, *, kind: str, pane: Optional[int], reason: Optional[str],
                url: str = "", restarts: Optional[int] = None,
                media_disabled_reason: Optional[str] = None,
                traceback_text: Optional[str] = None,
                sync_send: bool = False) -> None:
        if not self.enabled:
            return
        try:
            report = crash_report.build(
                kind=kind, occurred_at=_now_dt(), app_version=self.app_version,
                platform=self.platform, os_version=self.os_version,
                engine_version=self.engine_version, pane=pane, reason=reason,
                url=url, restarts=restarts,
                media_disabled_reason=media_disabled_reason,
                traceback_text=traceback_text, home=self.home)
        except Exception as e:   # レポート生成の失敗でアプリを落とさない
            print(f"crash-report: 生成に失敗: {e}", file=sys.stderr)
            return

        md_path: Optional[Path] = None
        now = time.time()
        prev_sent: Optional[float] = None
        do_send = False
        with self._lock:
            try:
                md_path = self._persist(report)   # 保存と prune もロック内で直列化する
            except OSError as e:
                print(f"crash-report: 保存に失敗: {e}", file=sys.stderr)
                return
            if sync_send and self._sync_fail_at is not None \
                    and now - self._sync_fail_at < SYNC_FAIL_COOLDOWN_SECONDS:
                # 前回の同期送信が失敗している: GTK コールバックの例外が連続しても
                # 送信のたびに UI が SEND_TIMEOUT_SECONDS フリーズしないように、
                # 冷却期間中はローカル保存だけして同期送信しない
                return
            do_send = crash_report.should_send(
                self._last_sent, kind, pane, now, self.suppress_window_seconds)
            if do_send:
                key = crash_report.suppression_key(kind, pane)
                prev_sent = self._last_sent.get(key)
                crash_report.mark_sent(self._last_sent, kind, pane, now)
                try:
                    self._save_state_locked()
                except OSError as e:
                    print(f"crash-report: 状態保存に失敗: {e}", file=sys.stderr)
        if not do_send or md_path is None:
            return
        if sync_send:
            self._send_thread(report, kind, pane, attempt_time=now,
                              prev_sent=prev_sent, synchronous=True)
        else:
            # デーモンスレッドで送る（15 秒で打ち切り、リトライしない）
            threading.Thread(target=self._send_thread,
                             args=(report, kind, pane, now, prev_sent),
                             daemon=True, name="crash-report-send").start()

    def _persist(self, report: CrashReport) -> Path:
        """.md と .json を書き、古いものを削除する。書けた .md のパスを返す。

        ロック内で呼ぶ（複数スレッドの同時書込・prune 競合を避ける）。
        """
        # シンボリックリンクされた保存先は追跡しない（リンク先ファイルの上書き防止）
        if self.reports_dir.is_symlink():
            raise OSError(f"crash-reports がシンボリックリンクです: {self.reports_dir}")
        self.reports_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.reports_dir.chmod(0o700)
        except OSError:
            pass
        # 同一ミリ秒の衝突を避けるため短いランダムサフィックスを付ける
        # （サフィックスは末尾なので名前順 = 時刻順の prune の前提は壊れない）
        stem = crash_report.filename_stem(report) + "-" + secrets.token_hex(2)
        md_path = self.reports_dir / f"{stem}.md"
        json_path = self.reports_dir / f"{stem}.json"
        _write_private(md_path, crash_report.markdown(report))
        _write_private(json_path, crash_report.json_text(report) + "\n")
        self._prune()
        return md_path

    def _prune(self) -> None:
        """直近 KEEP_REPORTS ペアだけ残す（.md の stem を基準に .md/.json を消す）。

        ロック内で呼ぶ。送信は本文を stdin で渡すため、送信中の .md がここで
        消えても送信は壊れない。
        """
        stems = {p.name[:-3] for p in self.reports_dir.glob("*.md")}
        for target in crash_report.prune_targets(sorted(stems)):
            for ext in (".md", ".json"):
                try:
                    (self.reports_dir / (target + ext)).unlink()
                except OSError:
                    pass

    def _state_path(self) -> Path:
        return self.reports_dir / crash_report.STATE_FILENAME

    def _load_state(self) -> dict[str, float]:
        if self.reports_dir.is_symlink():
            return {}
        try:
            doc = json.loads(self._state_path().read_text(encoding="utf-8"))
            last = doc.get("last_sent", {})
            if isinstance(last, dict):
                return {str(k): float(v) for k, v in last.items()
                        if isinstance(v, (int, float))}
        except (OSError, ValueError, TypeError):
            pass
        return {}

    def _save_state_locked(self) -> None:
        _write_private(self._state_path(), json.dumps(
            {"last_sent": self._last_sent}, ensure_ascii=False, sort_keys=True))

    def _resolve_gh(self) -> Optional[str]:
        """gh の場所。MULTIMUSE_GH_BIN で上書き（モック検証用）、なければ PATH。"""
        override = os.environ.get("MULTIMUSE_GH_BIN", "").strip()
        if override:
            return override
        return shutil.which("gh")

    def _send_thread(self, report: CrashReport, kind: str, pane: Optional[int],
                     attempt_time: float, prev_sent: Optional[float],
                     synchronous: bool = False) -> None:
        """gh issue create を 1 回だけ実行する（失敗してもリトライしない）。

        失敗したら送信抑制の記録を取り消し、次回の異常で再送できるようにする
        （成功するまで抑制され続けてレポートが届かなくなる事態を防ぐ）。
        ただし自分の試行で書いたタイムスタンプ（attempt_time）と現在値が
        一致するときだけ戻す（並行する別送信の記録を壊さない）。
        """
        sent = False
        try:
            gh = self._resolve_gh()
            if gh is not None:
                # 本文は stdin で渡す（--body-file の一時参照が prune と競合しない）
                proc = subprocess.run(
                    [gh, "issue", "create", "--repo", crash_report.ISSUE_REPO,
                     "--title", crash_report.issue_title(report),
                     "--body-file", "-"],
                    input=crash_report.markdown(report),
                    capture_output=True, text=True,
                    timeout=self.send_timeout_seconds)
                sent = proc.returncode == 0
        except Exception:
            sent = False   # gh 不在・未認証・タイムアウト・起動失敗はローカル保存のみ
        if sent:
            with self._lock:
                self._sync_fail_at = None
            self._notify_user(NOTIFY_SENT)
            return
        with self._lock:
            key = crash_report.suppression_key(kind, pane)
            if self._last_sent.get(key) == attempt_time:
                if prev_sent is None:
                    self._last_sent.pop(key, None)
                else:
                    self._last_sent[key] = prev_sent
                try:
                    self._save_state_locked()
                except OSError as e:
                    print(f"crash-report: 状態保存に失敗: {e}", file=sys.stderr)
            if synchronous:
                self._sync_fail_at = time.time()
        self._notify_user(NOTIFY_LOCAL)

    def _notify_user(self, body: str) -> None:
        notify = self.notify
        if notify is None:
            return
        try:
            notify(NOTIFY_TITLE, body)
        except Exception:
            pass


def _now_dt():
    from datetime import datetime
    return datetime.now().astimezone()


def _write_private(path: Path, text: str) -> None:
    """0600 で原子的に書く。

    O_CREAT | O_EXCL | O_NOFOLLOW で一時ファイルを作ってから os.replace する
    （作成から書き込み完了まで他プロセスから読めず、書き先がシンボリック
    リンクでもリンク自体を差し替えるだけでリンク先を書き換えない）。
    """
    data = text.encode("utf-8")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def install_excepthooks(manager: CrashReportManager) -> None:
    """未捕捉例外のフックを足す。既存ハンドラは温存して連鎖させる。

    二重登録はしない（既にこの関数のフックが入っている場合は何もしない）。
    """
    prev_hook = sys.excepthook
    if getattr(prev_hook, "_multimuse_crash_hook", False):
        return

    def hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            if prev_hook is not None:
                prev_hook(exc_type, exc_value, exc_tb)
            return
        try:
            manager.report_uncaught_exception(exc_type=exc_type, exc_value=exc_value,
                                              exc_tb=exc_tb)
        except Exception:
            pass
        if prev_hook is not None:
            prev_hook(exc_type, exc_value, exc_tb)

    hook._multimuse_crash_hook = True   # type: ignore[attr-defined]
    sys.excepthook = hook

    prev_thread_hook = threading.excepthook
    if getattr(prev_thread_hook, "_multimuse_crash_hook", False):
        return

    def thread_hook(args) -> None:
        thread_name = ""
        try:
            thread_name = args.thread.name if args.thread is not None else ""
        except Exception:
            pass
        if args.exc_type is not None and \
                issubclass(args.exc_type, (KeyboardInterrupt, SystemExit)):
            if prev_thread_hook is not None:
                prev_thread_hook(args)
            return
        try:
            manager.report_uncaught_exception(exc_type=args.exc_type,
                                              exc_value=args.exc_value,
                                              exc_tb=args.exc_tb,
                                              thread_name=thread_name)
        except Exception:
            pass
        if prev_thread_hook is not None:
            prev_thread_hook(args)

    thread_hook._multimuse_crash_hook = True   # type: ignore[attr-defined]
    threading.excepthook = thread_hook


# ---- プロセス内シングルトン（main と window で共有する） ----

_default: Optional[CrashReportManager] = None
_default_lock = threading.Lock()


def default_manager(reports_dir: Path, app_version: str,
                    os_version: str = "") -> CrashReportManager:
    """アプリ全体で 1 つのマネージャ（保存先と版は呼び出し側から）。"""
    global _default
    with _default_lock:
        if _default is None:
            _default = CrashReportManager(reports_dir=reports_dir,
                                          app_version=app_version,
                                          os_version=os_version or linux_os_version())
        return _default
