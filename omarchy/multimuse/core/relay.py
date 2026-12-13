"""リレー（転送）の帳簿（CoordinationController.swift の relay 系状態を純粋クラス化）。

- 同一生成への二重 spawn 防止（started_at）
- 見送り後のクールダウン（deferred_until）
- 同一生成あたりの見送り回数（世代管理つき、上限で断念）
- 注入を試みた時点での last_relay_at 記録（取りこぼし補完の基準）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from ..panes import PaneID

RELAY_RETRY_COOLDOWN_SECONDS = 8.0
RELAY_MAX_DEFERRALS = 3
RELAY_BACKSTOP_WINDOW_SECONDS = 60.0
# 再試行の対象になる relay 失敗種別（一時的）。それ以外は確定扱い。
RETRIABLE_RELAY_REASONS = frozenset({
    "input-not-empty", "input-unknown", "host-unknown", "evaluate-failed", "cancelled",
    # delivery ループの待機理由から見送りとして返される（core.delivery.deferral_reason）。
    # pane-generating / pane-approval-waiting / probe-failed は上限カウントの対象
    # （ユーザーの承認や生成完了まで解消しない恐れがあるため無限再試行しない）。
    "pane-generating", "pane-queued", "pane-approval-waiting", "pane-logged-out",
    "probe-failed",
})
# 上限カウントの対象外の見送り理由は delivery ループの実行待ち（pane-queued）だけ。
# キュー待ちは relay の await に deadline を消費させず、キューが進めば必ず実行される。
# 承認待ち・生成中は解消の時期が読めないためカウント対象にし、上限で断念する
# （未達通知・手動再送に委ねる）。判定にはコードだけを渡すこと（日本語の表示文言を
# 渡すと除外判定に一致しなくなる）。
DEFERRAL_LIMIT_EXEMPT_REASONS = frozenset({"pane-queued"})


@dataclass
class RelayGuard:
    started_at: dict[PaneID, datetime] = field(default_factory=dict)
    deferred_until: dict[PaneID, datetime] = field(default_factory=dict)
    last_relay_at: dict[PaneID, datetime] = field(default_factory=dict)
    deferral_count: dict[PaneID, int] = field(default_factory=dict)
    deferral_generation: dict[PaneID, datetime] = field(default_factory=dict)

    def spawn_allowed(self, source: PaneID, generating: datetime,
                      now: datetime) -> bool:
        """同一生成への二重 spawn を防ぐ。spawn するなら True を返し、印を付ける。"""
        started = self.started_at.get(source)
        if started is not None and started >= generating:
            return False
        self.started_at[source] = now
        return True

    def cooldown_active(self, destination: PaneID, now: datetime) -> bool:
        until = self.deferred_until.get(destination)
        return until is not None and now < until

    def record_attempt(self, source: PaneID, now: datetime) -> None:
        """注入を試みた（成功または明示的失敗）ときの確定記録。"""
        self.last_relay_at[source] = now
        self.started_at.pop(source, None)

    def defer(self, source: PaneID, destination: PaneID, reason: str,
              auto: bool, generating: Optional[datetime], now: datetime) -> bool:
        """見送りを記録する。True = 断念（再試行を止める）。"""
        self.started_at.pop(source, None)
        self.deferred_until[destination] = now + timedelta(seconds=RELAY_RETRY_COOLDOWN_SECONDS)
        if auto and generating is not None:
            if self.deferral_generation.get(source) != generating:
                self.deferral_generation[source] = generating
                self.deferral_count.pop(source, None)
            if reason not in DEFERRAL_LIMIT_EXEMPT_REASONS:
                self.deferral_count[source] = self.deferral_count.get(source, 0) + 1
                if self.deferral_count.get(source, 0) > RELAY_MAX_DEFERRALS:
                    self.last_relay_at[source] = now
                    self.deferral_count.pop(source, None)
                    self.deferral_generation.pop(source, None)
                    return True
        return False

    def backstop_due(self, source: PaneID, generating: datetime,
                     now: datetime) -> bool:
        """取りこぼし補完: 直近ウィンドウ内の生成で、その生成以降まだ転送していなければ再 spawn 対象。
        呼び出し側は idle 持続の条件を別途確認する。"""
        last = self.last_relay_at.get(source)
        if last is not None and generating <= last:
            return False
        return now - generating <= timedelta(seconds=RELAY_BACKSTOP_WINDOW_SECONDS)
