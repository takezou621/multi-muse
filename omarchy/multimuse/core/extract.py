"""直近応答の抽出結果と引用転送文（ResponseExtractor.swift の純粋部分の移植）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime


@dataclass
class ExtractionResult:
    ok: bool
    text: str | None = None
    selector: str | None = None
    reason: str | None = None

    @classmethod
    def failure(cls, reason: str) -> "ExtractionResult":
        return cls(ok=False, text=None, selector=None, reason=reason)


def normalize(text: str) -> str:
    """改行の正規化。空行 3 連続以上を 2 つに圧縮し、前後の空白を落とす。"""
    lines = text.split("\n")
    while len(lines) > 1 and not lines[-1].strip():
        lines.pop()
    out: list[str] = []
    blanks = 0
    for line in lines:
        if not line.strip():
            blanks += 1
            if blanks <= 2:
                out.append("")
        else:
            blanks = 0
            out.append(line)
    return "\n".join(out).strip()


def parse_extraction(json_text: str | None) -> ExtractionResult:
    """JS の JSON をパースし、text を正規化する。ok は非空テキストの取得にのみ対応。"""
    try:
        raw = json.loads(json_text) if isinstance(json_text, str) else None
    except (ValueError, TypeError):
        raw = None
    if not isinstance(raw, dict):
        return ExtractionResult.failure("decode-failed")
    if not raw.get("ok") or not isinstance(raw.get("text"), str):
        return ExtractionResult(ok=False, text=None, selector=raw.get("selector"),
                                reason=raw.get("reason") or "unknown")
    normalized = normalize(raw["text"])
    if not normalized:
        return ExtractionResult.failure("empty-text")
    return ExtractionResult(ok=True, text=normalized, selector=raw.get("selector"),
                            reason=None)


def quoted_relay(text: str, source_label: str, at: datetime) -> str:
    """転送用の引用文を生成する（純粋関数）。時刻はローカル時刻の HH:mm:ss。"""
    body = "\n".join("> " + t.strip() if t.strip() else ">" for t in text.split("\n"))
    stamp = at.strftime("%H:%M:%S")
    return (f"【転送】{source_label} の回答（{stamp} 時点）:\n"
            f"{body}\n"
            f"（以上、{source_label} から転送）")
