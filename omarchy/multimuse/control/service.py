"""制御 API の操作（ping / status / send / wait / result / diagnose / clear_draft）。gi 非依存。

送信は Coordinator.submit_send（UI の一斉送信と同じ注入・到達確認・タスク回収）に
乗せるだけで、独自の注入経路を持たない。ジョブは独自の状態を持たず、
- 到達・未達理由: 配信バッチの finish_snapshots（実行中は deliveries の最新スナップショット）
- 返信・タイムアウト: タスク記録（TaskRecord）のエントリ
から毎回ペインの phase を導出する。
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional
from uuid import uuid4

from .. import __version__
from ..coordinator import Coordinator, PanesBusy, SendSubmission
from ..core import link_policy
from ..core.delivery import DeliveryIssue, DeliveryPhase, DeliverySnapshot
from ..core.state import PaneState
from ..core import tasks as core_tasks
from ..core.tasks import PaneTaskStatus
from ..panes import ALL_PANES, PaneID
from . import protocol as P
from .protocol import ControlError, ErrorCode

MAX_JOBS = 100
STATUS_PROBE_TIMEOUT_SECONDS = 10.0
WAIT_POLL_SECONDS = 0.2


@dataclass
class ControlJob:
    text: str
    targets: list[PaneID]
    submission: SendSubmission
    created_at: datetime = field(default_factory=datetime.now)
    id: str = field(default_factory=lambda: str(uuid4()))


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return None if dt is None else dt.astimezone().isoformat(timespec="milliseconds")


def _mono_to_iso(mono: Optional[float]) -> Optional[str]:
    """monotonic 時刻を実時刻（ISO 8601）に写像する。"""
    if mono is None:
        return None
    return _iso(datetime.now() - timedelta(seconds=max(time.monotonic() - mono, 0.0)))


def _parse_panes(raw, *, name: str, required: bool) -> list[PaneID]:
    if raw is None and not required:
        return list(ALL_PANES)
    if (not isinstance(raw, list) or not raw
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in raw)):
        raise ControlError(ErrorCode.BAD_REQUEST, f"{name} は 1〜4 の整数の配列で指定してください")
    if any(v not in (1, 2, 3, 4) for v in raw) or len(set(raw)) != len(raw):
        raise ControlError(ErrorCode.BAD_REQUEST, f"{name} は重複のない 1〜4 で指定してください")
    return [PaneID(v) for v in raw]


class ControlService:
    def __init__(self, coordinator: Coordinator, *, platform: str = "omarchy",
                 profile: str = "default"):
        self.coordinator = coordinator
        self.platform = platform
        self.profile = profile
        self.jobs: dict[str, ControlJob] = {}   # 挿入順 = 古い順

    async def handle(self, op: str, params: dict) -> dict:
        if op == "ping":
            return {"app_version": __version__, "protocol_version": P.PROTOCOL_VERSION,
                    "pid": os.getpid(), "profile": self.profile, "platform": self.platform}
        if op == "status":
            return await self._status(params)
        if op == "send":
            return await self._send(params)
        if op == "wait":
            return await self._wait(params)
        if op == "result":
            return self.job_snapshot(self._job(params))
        if op == "diagnose":
            return await self._diagnose(params)
        if op == "clear_draft":
            return await self._clear_draft(params)
        raise ControlError(ErrorCode.UNKNOWN_OP, f"未知の op です: {op}",
                           {"ops": list(P.OPS)})

    # ---- status ----

    async def _status(self, params: dict) -> dict:
        targets = _parse_panes(params.get("panes"), name="panes", required=False)
        panes = [self.coordinator._pane_by_id(pid) for pid in targets]
        if params.get("refresh", True):
            # 最大 3 秒前のキャッシュではなく、今の DOM 状態を返す
            try:
                await asyncio.wait_for(
                    asyncio.gather(*(self.coordinator._probe(p) for p in panes)),
                    STATUS_PROBE_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                pass
        return {"checked_at": _iso(datetime.now()),
                "panes": {str(p.config.id.value): self._pane_status(p) for p in panes}}

    def _pane_status(self, pane) -> dict:
        pid = pane.config.id
        signals = getattr(pane, "last_signals", None)
        state: PaneState = pane.state
        on_muse = None if signals is None else link_policy.is_secure_muse_url(signals.url)
        draft = None if signals is None else bool(
            signals.chat_input_present and not signals.chat_input_empty)
        if state == PaneState.LOGGED_OUT:
            logged_in: Optional[bool] = False
        elif on_muse and state in (PaneState.IDLE, PaneState.GENERATING,
                                   PaneState.APPROVAL_WAITING):
            logged_in = True
        else:
            logged_in = None   # 不明は推測しない
        delivery = self.coordinator.deliveries.deliveries.get(pid)
        delivering = self.coordinator.deliveries.has_delivery(pid)
        busy = bool(self.coordinator.busy_panes([pid]))
        active_job = next((j.id for j in reversed(list(self.jobs.values()))
                           if pid in j.targets
                           and self._pane_phase(j, pid)[0] not in P.TERMINAL_PHASES), None)
        return {
            "pane": pid.value,
            "label": pane.config.label,
            "account": pane.config.account,
            "state": state.value,
            "state_jp": state.japanese,
            "logged_in": logged_in,
            "generating": state == PaneState.GENERATING,
            "on_muse_host": on_muse,
            "is_loading": bool(pane.is_loading),
            "unavailable": bool(pane.unavailable),
            "draft_present": draft,
            "busy": busy,
            "ready_to_send": bool(on_muse and state == PaneState.IDLE and not pane.is_loading
                                  and not pane.unavailable and draft is False and not busy),
            "active_job_id": active_job,
            "active_delivery_phase": (delivery.phase.value
                                      if delivering and delivery is not None else None),
            "last_activity_at": _iso(pane.last_activity_at),
            "last_generating_at": _iso(pane.last_generating_at),
            "idle_since": _iso(pane.idle_since),
        }

    async def _diagnose(self, params: dict) -> dict:
        targets = _parse_panes(params.get("panes"), name="panes", required=False)
        panes = [self.coordinator._pane_by_id(pid) for pid in targets]
        try:
            results = await asyncio.wait_for(
                asyncio.gather(*(p.diagnose() for p in panes)),
                STATUS_PROBE_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            results = [{"ok": False, "reason": "evaluate-failed"}] * len(panes)
        return {"checked_at": _iso(datetime.now()),
                "panes": {str(p.config.id.value): r for p, r in zip(panes, results)}}

    async def _clear_draft(self, params: dict) -> dict:
        targets = _parse_panes(params.get("to"), name="to", required=True)
        text = params.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ControlError(ErrorCode.BAD_REQUEST, "text は空でない文字列で指定してください")
        try:
            panes, outcomes = await self.coordinator.clear_draft(targets, text)
        except PanesBusy as e:
            raise ControlError(ErrorCode.PANE_BUSY,
                               f"到達確認中または回答待ちのペインがあります: {e}",
                               {"busy_panes": [p.value for p in e.panes]})
        return {"panes": {str(p.config.id.value):
                          {"ok": o.ok, "reason": o.reason}
                          for p, o in zip(panes, outcomes)}}

    # ---- send / wait / result ----

    async def _send(self, params: dict) -> dict:
        targets = _parse_panes(params.get("to"), name="to", required=True)
        text = params.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ControlError(ErrorCode.BAD_REQUEST, "text は空でない文字列で指定してください")
        try:
            # 下書き保護は常に有効（入力欄が空でないペインへは注入しない）
            submission = await self.coordinator.submit_send(
                text, targets, track_as_task=True, require_empty_input=True,
                from_ui=False, reject_busy=True)
        except PanesBusy as e:
            raise ControlError(
                ErrorCode.PANE_BUSY,
                f"到達確認中または回答待ちのペインがあります: {e}",
                {"busy_panes": [p.value for p in e.panes],
                 "active_job_ids": [j.id for j in self.jobs.values()
                                    if any(p in j.targets
                                           and self._pane_phase(j, p)[0] not in P.TERMINAL_PHASES
                                           for p in e.panes)]})
        job = ControlJob(text=text, targets=targets, submission=submission)
        self.jobs[job.id] = job
        while len(self.jobs) > MAX_JOBS:
            self.jobs.pop(next(iter(self.jobs)))
        return self.job_snapshot(job)

    async def _wait(self, params: dict) -> dict:
        job = self._job(params)
        until = params.get("until", P.UNTIL_REPLY)
        if until not in (P.UNTIL_REPLY, P.UNTIL_DELIVERY):
            raise ControlError(ErrorCode.BAD_REQUEST, "until は reply か delivery です")
        timeout = params.get("timeout", 60.0)
        if (not isinstance(timeout, (int, float)) or isinstance(timeout, bool)
                or not 0 <= timeout <= P.MAX_WAIT_SECONDS):
            raise ControlError(ErrorCode.BAD_REQUEST,
                               f"timeout は 0〜{P.MAX_WAIT_SECONDS:.0f} 秒で指定してください")
        deadline = time.monotonic() + float(timeout)
        while True:
            snapshot = self.job_snapshot(job)
            phases = [p["phase"] for p in snapshot["panes"].values()]
            if P.settled(phases, until):
                snapshot["wait_timed_out"] = False
                return snapshot
            if time.monotonic() >= deadline:
                snapshot["wait_timed_out"] = True
                return snapshot
            await asyncio.sleep(min(WAIT_POLL_SECONDS, max(deadline - time.monotonic(), 0.0)))

    def _job(self, params: dict) -> ControlJob:
        job_id = params.get("job_id")
        if job_id is None and params.get("latest") and self.jobs:
            return next(reversed(list(self.jobs.values())))
        job = self.jobs.get(job_id) if isinstance(job_id, str) else None
        if job is None:
            raise ControlError(ErrorCode.JOB_NOT_FOUND, f"ジョブが見つかりません: {job_id}")
        return job

    # ---- ジョブのスナップショット ----

    def _delivery_snapshot(self, job: ControlJob, pid: PaneID) -> Optional[DeliverySnapshot]:
        finished = job.submission.batch["finish_snapshots"].get(pid)
        if finished is not None:
            return finished
        live = self.coordinator.deliveries.deliveries.get(pid)
        if live is not None and live.batch_id == job.submission.batch_id:
            return live
        return None

    def _pane_phase(self, job: ControlJob, pid: PaneID):
        record = job.submission.record
        if record is not None and record not in self.coordinator.tasks.records:
            # タスク記録の保持上限（最新 20 件）から外れると tick のタイムアウト判定が
            # 届かないので、ここで適用する（返信待ちのまま止まらないように）
            core_tasks.apply_timeouts(record, datetime.now())
        entry = next((e for e in record.entries if e.pane == pid), None) if record else None
        delivery = self._delivery_snapshot(job, pid)
        finished = job.submission.batch["finish_snapshots"].get(pid)
        if entry is not None and entry.status == PaneTaskStatus.DONE:
            phase = P.REPLIED
        elif finished is not None and finished.phase == DeliveryPhase.UNDELIVERED:
            phase = P.UNDELIVERED
        elif entry is not None and entry.status == PaneTaskStatus.TIMEOUT:
            phase = P.REPLY_TIMEOUT
        elif entry is not None and entry.status == PaneTaskStatus.FAILED:
            phase = P.FAILED
        elif finished is not None and finished.phase == DeliveryPhase.DELIVERED:
            phase = P.AWAITING_REPLY
        else:
            phase = P.DELIVERING
        return phase, entry, delivery

    def _pane_view(self, job: ControlJob, pid: PaneID) -> dict:
        phase, entry, d = self._pane_phase(job, pid)
        issue: Optional[DeliveryIssue] = d.issue if d is not None else None

        def at(offset: Optional[float]) -> Optional[str]:
            if d is None or d.started_at is None or offset is None:
                return None
            return _mono_to_iso(d.started_at + offset)

        replied = phase == P.REPLIED
        return {
            "pane": pid.value,
            "phase": phase,
            "delivered": d is not None and d.phase == DeliveryPhase.DELIVERED,
            "delivery_phase": d.phase.value if d is not None else None,
            "delivery_issue": issue.value if issue is not None else None,
            "delivery_issue_jp": issue.japanese if issue is not None else None,
            "attempts": d.attempts if d is not None else 0,
            "resubmits": d.resubmits if d is not None else 0,
            "appearance_verified": bool(d and d.appearance_verified),
            "duplicate_suspected": bool(d and d.duplicate_suspected),
            "sent_at": _mono_to_iso(d.last_sent_at) if d is not None else None,
            "appeared_at": at(d.t_appear) if d is not None else None,
            "reacted_at": at(d.t_react) if d is not None else None,
            "reaction_kind": d.reaction if d is not None else None,
            "replied_at": _iso(entry.finished_at) if replied and entry else None,
            "reply_text": entry.answer if replied and entry else None,
            "reply_via_fallback": bool(replied and entry and entry.via_fallback),
        }

    def job_snapshot(self, job: ControlJob) -> dict:
        panes = {str(pid.value): self._pane_view(job, pid) for pid in job.targets}
        phases = [p["phase"] for p in panes.values()]
        replied = phases.count(P.REPLIED)
        if not all(p in P.TERMINAL_PHASES for p in phases):
            status = "running"
        elif replied == len(phases):
            status = "completed"
        else:
            status = "partial" if replied else "failed"
        return {
            "job_id": job.id,
            "status": status,
            "targets": [p.value for p in job.targets],
            "created_at": _iso(job.created_at),
            "elapsed_ms": int((datetime.now() - job.created_at).total_seconds() * 1000),
            "summary": {
                "total": len(phases),
                "replied": replied,
                "delivered": sum(1 for p in panes.values() if p["delivered"]),
                "undelivered": phases.count(P.UNDELIVERED),
                "pending": sum(1 for p in phases if p not in P.TERMINAL_PHASES),
            },
            "panes": panes,
        }
