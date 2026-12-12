"""クォーラム比較（新規機能、設計 §5.5）。

回答同士の文字列類似度で「一致グループ」を目安として表示する。
意味の一致は測らない。UI には「目安」であることを必ず併記する。
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass

from ..panes import PaneID

SIMILARITY_THRESHOLD = 0.8
SHORT_TEXT_MAX = 40

_FOLD_PUNCT = re.compile(r"[、。！？，．；：「」『』()\[\]〈〉,.!?;:\"'`~\-—_*=|/\\<>#@$%^&+]")
_FOLD_SPACE = re.compile(r"\s+")


def normalize_for_compare(text: str) -> str:
    """比較用の正規化: NFKC（全角半角統一）→ 句読点除去 → 空白除去 → 小文字。"""
    folded = unicodedata.normalize("NFKC", text)
    folded = _FOLD_PUNCT.sub("", folded)
    folded = _FOLD_SPACE.sub("", folded)
    return folded.lower()


def similarity(a: str, b: str) -> float:
    """類似度。両方が短文のときは完全一致だけを 1 とし、それ以外は 0 にする
    （「問題なし」と「問題あり」を同じ意見にしないため）。"""
    na, nb = normalize_for_compare(a), normalize_for_compare(b)
    if not na or not nb:
        return 0.0
    if len(na) <= SHORT_TEXT_MAX and len(nb) <= SHORT_TEXT_MAX:
        return 1.0 if na == nb else 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


@dataclass
class QuorumCluster:
    members: list[PaneID]
    sample: str


@dataclass
class QuorumResult:
    voted: int                       # 投票に使えた回答数（done のみ）
    decided: bool                    # 判定できたか（voted < 2 なら False）
    largest: QuorumCluster | None    # 最大クラスタ
    clusters: list[QuorumCluster]
    dissenters: list[PaneID]
    summary: str                     # 日本語サマリ


def compare_answers(answers: dict[PaneID, str]) -> QuorumResult:
    """done の回答だけを投票対象にする。類似度 0.8 以上を連結成分でまとめる。"""
    panes = sorted(answers.keys(), key=lambda p: p.value)
    if len(panes) < 2:
        return QuorumResult(voted=len(panes), decided=False, largest=None,
                            clusters=[], dissenters=[],
                            summary="判定不能（回答が2件未満）")

    # 連結成分（union-find）
    parent = {p: p for p in panes}

    def find(p: PaneID) -> PaneID:
        while parent[p] != p:
            parent[p] = parent[parent[p]]
            p = parent[p]
        return p

    for i, a in enumerate(panes):
        for b in panes[i + 1:]:
            if similarity(answers[a], answers[b]) >= SIMILARITY_THRESHOLD:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[rb] = ra

    groups: dict[PaneID, list[PaneID]] = {}
    for p in panes:
        groups.setdefault(find(p), []).append(p)

    clusters = [QuorumCluster(members=sorted(m, key=lambda p: p.value),
                              sample=answers[m[0]])
                for m in groups.values()]
    clusters.sort(key=lambda c: (-len(c.members), c.members[0].value))
    largest = clusters[0]
    majority = len(panes) // 2 + 1
    dissenters = sorted((p for c in clusters[1:] for p in c.members),
                        key=lambda p: p.value)
    if len(largest.members) >= majority:
        labels = "・".join(p.label for p in largest.members)
        dis = f"、相違: {'・'.join(p.label for p in dissenters)}" if dissenters else ""
        summary = (f"多数一致 {len(largest.members)}/{len(panes)}"
                   f"（{labels}）{dis}")
        return QuorumResult(voted=len(panes), decided=True, largest=largest,
                            clusters=clusters, dissenters=dissenters,
                            summary=summary)
    return QuorumResult(voted=len(panes), decided=True, largest=largest,
                        clusters=clusters, dissenters=dissenters,
                        summary="意見が割れています")
