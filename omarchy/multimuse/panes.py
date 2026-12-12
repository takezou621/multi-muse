"""ペイン識別子と固定設定（macOS 版 PaneConfig.swift の移植）。

dir_name（p1..p4）は macOS 版の固定 UUID に相当する「そのペインのセッション置き場」。
これを変えるとそのペインは未ログイン状態に戻る（README 参照）。
"""

from __future__ import annotations

from dataclasses import dataclass

HOME_URL = "https://muse.ai"


@dataclass(frozen=True, order=True)
class PaneID:
    """ペイン識別子。value は 1〜4（左上・右上・左下・右下）。"""

    value: int

    def __post_init__(self) -> None:
        if self.value not in (1, 2, 3, 4):
            raise ValueError(f"PaneID は 1..4: {self.value}")

    @property
    def index(self) -> int:
        return self.value - 1

    @property
    def label(self) -> str:
        return f"{self.value}号"

    def __str__(self) -> str:  # pragma: no cover - 表示用
        return self.label


ALL_PANES: tuple[PaneID, ...] = tuple(PaneID(i) for i in (1, 2, 3, 4))


@dataclass(frozen=True)
class PaneConfig:
    id: PaneID
    label: str
    account: str
    dir_name: str


PANE_CONFIGS: tuple[PaneConfig, ...] = (
    PaneConfig(PaneID(1), "1号", "kawai@muse.ai", "p1"),
    PaneConfig(PaneID(2), "2号", "xaxa@muse.ai", "p2"),
    PaneConfig(PaneID(3), "3号", "takezou@muse.ai", "p3"),
    PaneConfig(PaneID(4), "4号", "4go@muse.ai", "p4"),
)


def config_for(pid: PaneID) -> PaneConfig:
    return PANE_CONFIGS[pid.index]
