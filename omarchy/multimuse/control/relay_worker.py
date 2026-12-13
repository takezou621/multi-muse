"""any-to-any 中継の受信側（アプリ内の asyncio タスク。gi 非依存）。

専用 Issue のコメントを約 5 秒ごとに差分取得し、検証済みの中継要求を
ControlService の send / wait（UI の一斉送信と同じ注入・到達確認・タスク回収）で
宛先ペインへ届け、完了または wait 経過で結果コメントを投稿する。

- gh が無ければ中継だけ無効化（ログのみ）。未認証・API 失敗は指数バックオフで再試行する。
  どちらでも制御 API・アプリ本体は止めない。
- 処理済みの要求 id は状態ファイルに永続化し、注入の前に記録する（再起動・重複投稿でも
  同じ要求を二度注入しない。取りこぼすことはあっても重複はしない側に倒す）。
- 結果コメントが既にある要求、作成から wait + RESULT_GRACE_SECONDS を過ぎた要求
  （送信側が待つのをやめた後）は処理しない。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from ..crash_reports import _write_private
from . import protocol as P
from . import relay_wire as W
from .protocol import ControlError, ErrorCode

POLL_SECONDS = 5.0
MAX_BACKOFF_SECONDS = 300.0
BUSY_RETRY_SECONDS = 2.0
CURSOR_OVERLAP_SECONDS = 60     # GitHub 側の反映順の揺れに備えて since を少し戻す
MAX_PROCESSED_IDS = 1000
MAX_SEEN_COMMENTS = 5000
RESULT_POST_ATTEMPTS = 3
RESULT_POST_RETRY_SECONDS = 5.0
# キャッシュ・検索した Issue が閉じられていないかを確かめる間隔（閉じれば新しいキューへ移る）
ISSUE_RECHECK_SECONDS = 300.0
STATE_FILE_NAME = "relay-state.json"

ISSUE_BODY = (
    "multi-muse の any-to-any 中継キューです（`multimuse-ctl relay send` が使います）。\n\n"
    "- 各 Muse が ```multimuse-relay``` のコメントを投稿し、oma の multi-muse が宛先ペインへ"
    "届けて ```multimuse-result``` のコメントで結果を返します。\n"
    "- 自動生成です。手で書き込んだり、閉じたりしないでください。")


def _log(message: str) -> None:
    print(f"relay: {message}", file=sys.stderr)


class RelayWorker:
    def __init__(self, service, client: W.GhClient, state_path: Path, *,
                 issue_override: Optional[int] = None,
                 poll_interval: float = POLL_SECONDS,
                 busy_retry_seconds: float = BUSY_RETRY_SECONDS,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 log: Callable[[str], None] = _log):
        self.service = service
        self.client = client
        self.state_path = state_path
        self.issue_override = issue_override
        self.poll_interval = poll_interval
        self.busy_retry_seconds = busy_retry_seconds
        self.now = now
        self.log = log
        self.issue: Optional[int] = issue_override
        self._issue_checked_at: Optional[float] = None   # monotonic。None は未確認
        self.disabled_reason: Optional[str] = None
        self._state = self._load_state()
        self._processed: dict[str, None] = dict.fromkeys(self._state["processed"])
        self._seen_comments: dict[int, None] = {}
        self._handlers: set[asyncio.Task] = set()
        self._last_error: Optional[str] = None

    # ---- 状態ファイル ----

    def _load_state(self) -> dict:
        """壊れた値は捨てる（型が違うだけで中継全体を止めない）。"""
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = None
        data = data if isinstance(data, dict) else {}
        state: dict = {}
        if isinstance(data.get("repo"), str):
            state["repo"] = data["repo"]
        issue = data.get("issue")
        if isinstance(issue, int) and not isinstance(issue, bool) and issue > 0:
            state["issue"] = issue
        if W.parse_github_time(data.get("since")) is not None:
            state["since"] = data["since"]
        processed = data.get("processed")
        state["processed"] = ([x for x in processed if isinstance(x, str)]
                              if isinstance(processed, list) else [])
        return state

    def _save_state(self) -> None:
        self._state["processed"] = list(self._processed)[-MAX_PROCESSED_IDS:]
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _write_private(self.state_path, json.dumps(self._state, ensure_ascii=False))
        except OSError as e:
            self.log(f"状態ファイルを書けません（処理は継続）: {self.state_path}: {e}")

    def _mark_processed(self, relay_id: str) -> None:
        self._processed[relay_id] = None
        while len(self._processed) > MAX_PROCESSED_IDS:
            self._processed.pop(next(iter(self._processed)))
        self._save_state()

    # ---- 実行ループ ----

    async def run(self) -> None:
        try:
            await self._run()
        finally:
            self.stop()

    def stop(self) -> None:
        """処理中の要求を止める（冪等）。停止（アプリ終了・再起動）時に裏で待機・投稿を
        続けない。run のタスクのキャンセルでも呼ばれるが、ループがすぐ止まる終了処理では
        それを待たずに呼べるよう同期関数にしてある。"""
        for handler in list(self._handlers):
            handler.cancel()

    async def _run(self) -> None:
        backoff = self.poll_interval
        while True:
            try:
                await self.poll_once()
                if self._last_error is not None:
                    self.log("GitHub との通信が回復しました")
                    self._last_error = None
                backoff = self.poll_interval
            except W.GhError as e:
                if e.kind == "missing":
                    self.disabled_reason = str(e)
                    self.log(f"gh CLI が無いため中継を無効にします（制御 API は継続）: {e}")
                    return
                if e.kind == "not_found" and self.issue_override is None:
                    self._forget_issue()   # キャッシュした Issue が消えた: 次回探し直す
                self._report_error(f"{e.kind}: {e}")
                backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception:
                self._report_error("想定外の例外:\n" + traceback.format_exc())
                backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
            await asyncio.sleep(backoff)

    def _report_error(self, message: str) -> None:
        if message != self._last_error:   # 同じ失敗を 5 秒ごとに出さない
            self.log(f"GitHub との通信に失敗（再試行します）: {message}")
        self._last_error = message

    async def _gh(self, fn, *args):
        """gh をデーモンスレッドで呼ぶ（既定の executor はプロセス終了時に join されるので、
        ネットワーク断で gh が止まっているとアプリの終了が最大 GH_TIMEOUT_SECONDS 遅れる）。"""
        loop = asyncio.get_running_loop()
        future = loop.create_future()

        def settle(value, error) -> None:
            if future.done():   # 待っていた側がキャンセル済み
                return
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(value)

        def work() -> None:
            try:
                value, error = fn(*args), None
            except Exception as e:
                value, error = None, e
            try:
                loop.call_soon_threadsafe(settle, value, error)
            except RuntimeError:   # ループが既に閉じている（アプリ終了後）
                pass

        threading.Thread(target=work, name="relay-gh", daemon=True).start()
        return await future

    def _forget_issue(self) -> None:
        self.issue = None
        self._issue_checked_at = None
        self._state.pop("issue", None)

    async def _ensure_issue(self) -> int:
        if self.issue is not None and self.issue_override is None:
            # キャッシュ（状態ファイル）・検索で得た Issue は、起動直後と一定間隔で open か
            # 確かめる。閉じた Issue へも GitHub はコメントを受け付けるので、確かめないと
            # 閉じてローテーションしても古い Issue を使い続ける（送信側は open しか探さない）。
            now = time.monotonic()
            if (self._issue_checked_at is None
                    or now - self._issue_checked_at >= ISSUE_RECHECK_SECONDS):
                if not await self._gh(self.client.issue_is_open, self.issue):
                    self.log(f"中継キューの Issue が閉じられています: "
                             f"{self.client.repo}#{self.issue}（新しいキューを探します）")
                    self._forget_issue()
                    self._save_state()
                else:
                    self._issue_checked_at = now
        if self.issue is not None:
            return self.issue
        cached = self._state.get("issue")
        if self._state.get("repo") == self.client.repo and isinstance(cached, int):
            self.issue = cached
            return await self._ensure_issue()   # open か確かめてから使う
        number = await self._gh(self.client.find_issue, W.RELAY_ISSUE_TITLE)
        if number is None:
            number = await self._gh(self.client.create_issue, W.RELAY_ISSUE_TITLE, ISSUE_BODY)
            self.log(f"中継キューの Issue を作成しました: {self.client.repo}#{number}")
        else:
            self.log(f"中継キューの Issue: {self.client.repo}#{number}")
        self.issue = number
        self._issue_checked_at = time.monotonic()   # 検索は open のみ・作成直後は open
        self._state.update(repo=self.client.repo, issue=number)
        self._save_state()
        return number

    async def poll_once(self) -> None:
        issue = await self._ensure_issue()
        now = self.now()
        if not self._state.get("since"):
            # 初回はまだ期限内でありうる要求の範囲だけを見る（履歴全体は読み直さない）
            self._state["since"] = W.github_time(
                now - timedelta(seconds=W.MAX_WAIT_SECONDS + W.RESULT_GRACE_SECONDS))
        since = self._state["since"]
        comments = await self._gh(self.client.list_comments, issue, since)
        comments = [c for c in comments if isinstance(c, dict) and isinstance(c.get("id"), int)]
        comments.sort(key=lambda c: (str(c.get("created_at") or ""), c["id"]))

        answered = {payload.get("id") for c in comments
                    for kind, payload in W.parse_markers(c.get("body") or "")
                    if kind == W.RESULT_KIND and isinstance(payload, dict)}
        newest: Optional[datetime] = None
        for c in comments:
            updated = W.parse_github_time(c.get("updated_at"))
            if updated is not None and (newest is None or updated > newest):
                newest = updated
            if c["id"] in self._seen_comments:
                continue
            self._seen_comments[c["id"]] = None
            for kind, payload in W.parse_markers(c.get("body") or ""):
                if kind == W.REQUEST_KIND:
                    self._consider(payload, c, answered, now, issue)
        while len(self._seen_comments) > MAX_SEEN_COMMENTS:
            self._seen_comments.pop(next(iter(self._seen_comments)))
        # since は前に進めるだけ（新しいコメントが無い間は据え置く）
        if newest is not None:
            cursor = newest - timedelta(seconds=CURSOR_OVERLAP_SECONDS)
            current = W.parse_github_time(self._state.get("since"))
            if current is None or cursor > current:
                self._state["since"] = W.github_time(cursor)
                self._save_state()

    def _consider(self, payload, comment: dict, answered: set, now: datetime,
                  issue: int) -> None:
        try:
            req = W.validate_request(payload)
        except ValueError as e:
            self.log(f"不正な中継要求を無視します（comment {comment['id']}）: {e}")
            return
        if req.id in self._processed or req.id in answered:
            return
        created = W.parse_github_time(comment.get("created_at"))
        if created is None or (now - created).total_seconds() > req.wait + W.RESULT_GRACE_SECONDS:
            self.log(f"期限切れの中継要求を処理しません: {req.id}")
            self._mark_processed(req.id)
            return
        self._mark_processed(req.id)   # 注入より先に記録する（重複注入を防ぐ）
        self.log(f"中継要求を受信: {req.id} {req.frm}号 → {list(req.to)}")
        task = asyncio.get_running_loop().create_task(self._handle(req, issue))
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)

    # ---- 1 件の要求の処理 ----

    async def _handle(self, req: W.RelayRequest, issue: int) -> None:
        """結果は要求を読んだ Issue へ返す（処理中にキューが切り替わっても、送信側が
        見ている Issue に届くように）。"""
        started = time.monotonic()
        received_at = datetime.now().astimezone()
        deadline = started + req.wait
        try:
            views = await asyncio.gather(*(self._deliver(req, pane, deadline) for pane in req.to))
            result = _result(req, dict(zip(req.to, views)), received_at, started)
        except Exception as e:   # 結果は必ず返す（送信側が待ち続けないように）
            self.log("中継の処理で例外:\n" + traceback.format_exc())
            result = {"v": W.RELAY_VERSION, "id": req.id, "from": req.frm, "to": list(req.to),
                      "status": "error", "error": {"code": ErrorCode.INTERNAL_ERROR,
                                                      "message": repr(e)},
                      "panes": {}, "elapsed_ms": int((time.monotonic() - started) * 1000)}
        await self._post_result(result, issue)

    async def _deliver(self, req: W.RelayRequest, pane: int, deadline: float) -> dict:
        while True:
            try:
                job = await self.service.handle(
                    "send", {"to": [pane], "text": req.injected_text})
                break
            except ControlError as e:
                if (e.code != ErrorCode.PANE_BUSY
                        or time.monotonic() + self.busy_retry_seconds >= deadline):
                    phase = W.BUSY_REJECTED if e.code == ErrorCode.PANE_BUSY else P.FAILED
                    return {"pane": pane, "phase": phase, "delivered": False,
                            "error": e.to_dict()}
                await asyncio.sleep(self.busy_retry_seconds)
        snap = await self.service.handle("wait", {
            "job_id": job["job_id"], "timeout": max(deadline - time.monotonic(), 0.0),
            "until": P.UNTIL_REPLY})
        v = snap["panes"][str(pane)]
        return {
            "pane": pane,
            "job_id": job["job_id"],
            "phase": v["phase"],
            "delivered": v["delivered"],
            "sent_at": v["sent_at"],
            "reacted_at": v["reacted_at"],
            "reaction_kind": v["reaction_kind"],
            "replied_at": v["replied_at"],
            "reply": v["reply_text"],   # 長さは result_comment がコメント上限に合わせて切る
            "undelivered_reason": v["delivery_issue"] if v["phase"] == P.UNDELIVERED else None,
            "undelivered_reason_jp": (v["delivery_issue_jp"]
                                      if v["phase"] == P.UNDELIVERED else None),
        }

    async def _post_result(self, result: dict, issue: int) -> None:
        body = W.result_comment(result)
        for attempt in range(1, RESULT_POST_ATTEMPTS + 1):
            try:
                await self._gh(self.client.post_comment, issue, body)
                self.log(f"中継結果を投稿: {result['id']}（{result['status']}）")
                return
            except W.GhError as e:
                self.log(f"中継結果の投稿に失敗（{attempt}/{RESULT_POST_ATTEMPTS}）: {e}")
                if attempt < RESULT_POST_ATTEMPTS:
                    await asyncio.sleep(RESULT_POST_RETRY_SECONDS * attempt)


def _result(req: W.RelayRequest, views: dict, received_at: datetime, started: float) -> dict:
    phases = [v["phase"] for v in views.values()]
    replied = phases.count(P.REPLIED)
    if replied == len(phases):
        status = "completed"
    elif replied:
        status = "partial"
    elif all(p in P.TERMINAL_PHASES or p == W.BUSY_REJECTED for p in phases):
        status = "failed"
    else:
        status = "wait_timeout"
    return {
        "v": W.RELAY_VERSION, "id": req.id, "from": req.frm, "to": list(req.to),
        "status": status,
        "received_at": received_at.isoformat(timespec="milliseconds"),
        "finished_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "panes": {str(p): v for p, v in views.items()},
    }


def start_relay(service, state_dir: Path, *, test_override: bool = False,
                env=None, runner: W.GhRunner = W.subprocess_gh_runner,
                **worker_kwargs) -> Optional[tuple[RelayWorker, asyncio.Task]]:
    """中継ワーカーを今のイベントループで起動する。無効なら None（理由はログ）。

    MULTIMUSE_RELAY=0 で無効。MULTIMUSE_DATA_DIR（テスト用データ）での起動では、
    実キューを消費しないよう MULTIMUSE_RELAY=1 を明示したときだけ有効にする。"""
    env = os.environ if env is None else env
    flag = env.get(W.ENV_ENABLED, "")
    if flag == "0" or (test_override and flag != "1"):
        _log("中継（relay）は無効です" + ("（MULTIMUSE_RELAY=0）" if flag == "0"
                                         else "（テスト用データディレクトリ）"))
        return None
    try:
        issue = W.issue_from_env(env)
        client = W.GhClient(W.repo_from_env(env), runner)
    except (ValueError, W.GhError) as e:
        _log(f"中継（relay）の設定が不正なため無効にします: {e}")
        return None
    worker = RelayWorker(service, client, state_dir / STATE_FILE_NAME,
                         issue_override=issue, **worker_kwargs)
    task = asyncio.get_running_loop().create_task(worker.run())
    _log(f"中継（relay）を開始: {client.repo}"
         + (f"#{issue}" if issue else "（Issue はタイトルで検索・無ければ作成）"))
    return worker, task
