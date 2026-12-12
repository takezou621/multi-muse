"""プリセット（Preset.swift の移植）。既定 3 種は macOS 版と同一文言。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from uuid import uuid4

DEFAULT_PRESET_TEXTS = (
    "現在の進捗と次アクションをこのチャットで報告してください。",
    "担当タスクの状態を報告してください。停滞している場合は理由と必要な判断を明記してください。",
    "確認依頼です。問題がなければ「問題なし」とだけ返信してください。問題があれば具体的に指摘してください。",
)


@dataclass
class Preset:
    id: str
    text: str

    @classmethod
    def new(cls, text: str = "") -> "Preset":
        return cls(id=str(uuid4()).upper(), text=text)

    @property
    def short_label(self) -> str:
        t = self.text.strip()
        first = t.split("。")[0] or t
        if len(first) > 14:
            return first[:14] + "…"
        return first if first else "(空)"


def defaults() -> list[Preset]:
    return [Preset.new(t) for t in DEFAULT_PRESET_TEXTS]


def encode(presets: list[Preset]) -> str:
    return json.dumps([{"id": p.id, "text": p.text} for p in presets],
                      ensure_ascii=False)


def decode(text: str) -> list[Preset] | None:
    try:
        raw = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(raw, list):
        return None
    out: list[Preset] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            return None
        pid = item.get("id")
        out.append(Preset(id=str(pid) if pid else str(uuid4()).upper(),
                         text=item["text"]))
    return out
