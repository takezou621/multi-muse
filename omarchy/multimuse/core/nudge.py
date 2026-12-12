"""自動ナッジの純粋スケジューラ（NudgeScheduler.swift の全件移植）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional

UNKNOWN_GRACE_SECONDS = 60.0


@dataclass(frozen=True)
class NudgeConfig:
    interval_minutes: int
    max_count: int
    preset_index: int

    @property
    def effective_interval(self) -> float:
        return max(1, self.interval_minutes) * 60.0

    @property
    def effective_max_count(self) -> int:
        return max(1, self.max_count)


STANDARD_CONFIG = NudgeConfig(interval_minutes=5, max_count=3, preset_index=0)


class NudgeTickOutcome(Enum):
    NO_ACTION = "noAction"
    SENT = "sent"
    STOPPED = "stopped"   # 値は stop_reason を参照


@dataclass
class NudgeScheduler:
    """ペインごとの自動ナッジ（純粋ロジック）。

    - 開始直後の最初の tick で即 1 回送る
    - 以降は interval_minutes ごとに送る
    - 状態が generating / approvalWaiting / loggedOut になったら自動停止
    - max_count に到達したら停止（上限は必須）
    - unknown が猶予秒数続いたら停止（判定できないまま動き続けない）
    """

    config: NudgeConfig = field(default_factory=lambda: STANDARD_CONFIG)
    sent_count: int = 0
    last_sent_at: Optional[datetime] = None
    stopped: bool = False
    stop_reason: Optional[str] = None
    first_tick_at: Optional[datetime] = None

    @property
    def finished(self) -> bool:
        return self.stopped or self.sent_count >= self.config.effective_max_count

    @property
    def remaining(self) -> int:
        return max(0, self.config.effective_max_count - self.sent_count)

    @property
    def can_send_now(self) -> bool:
        return not self.finished

    def send_now(self, at: datetime) -> None:
        if self.finished:
            return
        self.sent_count += 1
        self.last_sent_at = at

    def stop(self, reason: str) -> None:
        if self.stopped:
            return
        self.stopped = True
        self.stop_reason = reason

    def tick(self, now: datetime, state) -> NudgeTickOutcome:
        """1 秒タイマーから毎秒呼ぶ。state は core.state.PaneState。"""
        from .state import PaneState

        if self.stopped:
            return NudgeTickOutcome.NO_ACTION
        if self.first_tick_at is None:
            self.first_tick_at = now
        if state == PaneState.GENERATING:
            self.stop("生成が開始されたため自動ナッジを停止")
            return NudgeTickOutcome.STOPPED
        if state == PaneState.APPROVAL_WAITING:
            self.stop("承認待ちのため自動ナッジを停止")
            return NudgeTickOutcome.STOPPED
        if state == PaneState.LOGGED_OUT:
            self.stop("未ログインのため自動ナッジを停止")
            return NudgeTickOutcome.STOPPED
        if state == PaneState.UNKNOWN:
            if self.first_tick_at and now - self.first_tick_at >= timedelta(
                    seconds=UNKNOWN_GRACE_SECONDS):
                self.stop("ペイン状態を判定できないため自動ナッジを停止")
                return NudgeTickOutcome.STOPPED
            return NudgeTickOutcome.NO_ACTION
        # idle
        if self.sent_count >= self.config.effective_max_count:
            self.stop(f"最大回数 {self.config.effective_max_count} 回に到達")
            return NudgeTickOutcome.STOPPED
        if self.last_sent_at is not None:
            if now - self.last_sent_at >= timedelta(seconds=self.config.effective_interval):
                self.send_now(now)
                return NudgeTickOutcome.SENT
            return NudgeTickOutcome.NO_ACTION
        self.send_now(now)
        return NudgeTickOutcome.SENT
