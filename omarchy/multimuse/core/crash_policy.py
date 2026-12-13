"""Web プロセス異常終了の再読込ポリシー（gi 非依存の純粋ロジック）。

WebKitGTK の Web プロセスが異常終了したとき、即 reload を繰り返すと
同じ原因（GStreamer プラグイン欠如など）でクラッシュループになる。
そこで:

- 指数バックオフ: 1 → 2 → 4 → 8 → … 秒（上限 30 秒）で遅延再読込
- 60 秒窓内は 5 回まで再読込可、6 回目で停止（stop）
- stop 後は手動再読込（reset してから reload）まで自動再読込しない

時刻はすべて呼び出し側から渡す（float 秒。monotonic 時刻を想定）ため
単体テストで自由に進められる。
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

WINDOW_SECONDS = 60.0
MAX_RELOADS_PER_WINDOW = 5     # 窓内 5 回まで再読込可、6 回目で停止
BASE_DELAY_SECONDS = 1.0
MAX_DELAY_SECONDS = 30.0

# 2^exp を計算する指数の上限（巨大 total で OverflowError にならないようにする）
MAX_BACKOFF_EXPONENT = 30


class CrashAction(enum.Enum):
    RELOAD = "reload"
    STOP = "stop"


@dataclass(frozen=True)
class CrashDecision:
    """record() の結果。delay は action が RELOAD のときだけ使う。"""

    action: CrashAction
    delay: float          # 次の自動再読込までの待ち秒（stop 時は 0.0）
    window_count: int     # 60 秒窓内の異常終了回数（今回を含む）
    total: int            # reset 以降の累計


class CrashPolicy:
    """ペイン（またはポップアップ）ごとの再読込判断。状態は自分だけが持つ。"""

    def __init__(self, *, window_seconds: float = WINDOW_SECONDS,
                 max_reloads_per_window: int = MAX_RELOADS_PER_WINDOW,
                 base_delay: float = BASE_DELAY_SECONDS,
                 max_delay: float = MAX_DELAY_SECONDS) -> None:
        self.window_seconds = window_seconds
        self.max_reloads_per_window = max_reloads_per_window
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._events: list[float] = []
        self.total = 0

    def record(self, now: float) -> CrashDecision:
        """異常終了を 1 件記録し、次のアクションを返す。

        - 窓（window_seconds）の外の記録は捨てる
        - 窓内の記録数が上限を超えたら STOP（この回は再読込しない）
        - 待ち時間は累計回数に応じ base_delay * 2^(n-1)、上限 max_delay
          （窓がリセットしても安定しない限り待ちが短く戻らない）
        """
        self._events = [t for t in self._events if now - t < self.window_seconds]
        self._events.append(now)
        self.total += 1
        window_count = len(self._events)
        if window_count > self.max_reloads_per_window:
            return CrashDecision(action=CrashAction.STOP, delay=0.0,
                                 window_count=window_count, total=self.total)
        # 指数をクランプする（total が巨大なとき 2 ** total は OverflowError になる）
        exp = min(self.total - 1, MAX_BACKOFF_EXPONENT)
        delay = min(self.max_delay, self.base_delay * (2 ** exp))
        return CrashDecision(action=CrashAction.RELOAD, delay=delay,
                             window_count=window_count, total=self.total)

    def reset(self) -> None:
        """手動再読込などで呼ぶ。窓・累計ともにクリアする。"""
        self._events.clear()
        self.total = 0
