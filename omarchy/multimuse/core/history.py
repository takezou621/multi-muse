"""ローカル履歴レコード（HistoryRecord.swift の移植 + Omarchy 拡張の download 種別）。

- 種別: send / answer / stateChange / nudge / relay / taskUpdate（macOS 版と同じ 6 種）
  + download（Omarchy 版拡張。macOS 版のデコーダはこの行を無視する）
- 日時: ISO8601（ミリ秒・TZ 付き）。macOS 版形式（timeIntervalSinceReferenceDate の
  Double）も読み取りできる。
- 外部サービスへの送信は一切ない。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from uuid import UUID, uuid4

from ..panes import PaneID
from .delivery import DeliveryOrigin
from .state import PaneState
from .tasks import PaneTaskStatus

KINDS = ("send", "answer", "stateChange", "nudge", "relay", "taskUpdate", "delivery", "download")

# macOS 版の基準日（Core Data / NSDate reference date）。互換読み取り用。
_SWIFT_REFERENCE = datetime(2001, 1, 1)


@dataclass
class PaneSendOutcome:
    pane: PaneID
    ok: bool
    detail: Optional[str] = None

    def to_json(self) -> dict[str, Any]:
        return {"pane": self.pane.value, "ok": self.ok, "detail": self.detail}


@dataclass
class HistoryRecord:
    id: UUID = field(default_factory=uuid4)
    timestamp: datetime = field(default_factory=datetime.now)
    kind: str = ""                       # KINDS のいずれか
    payload: dict[str, Any] = field(default_factory=dict)

    # ---- ファクトリ（macOS 版の Kind ケースに対応） ----

    @classmethod
    def make_send(cls, targets: list[PaneID], text: str,
                  results: list[PaneSendOutcome],
                  timestamp: Optional[datetime] = None) -> "HistoryRecord":
        return cls(kind="send", timestamp=timestamp or datetime.now(), payload={
            "targets": [t.value for t in targets], "text": text,
            "results": [r.to_json() for r in results]})

    @classmethod
    def make_answer(cls, pane: PaneID, characters: int, preview: str,
                    timestamp: Optional[datetime] = None) -> "HistoryRecord":
        return cls(kind="answer", timestamp=timestamp or datetime.now(), payload={
            "pane": pane.value, "characters": characters, "preview": preview})

    @classmethod
    def make_state_change(cls, pane: PaneID, frm: PaneState, to: PaneState,
                          timestamp: Optional[datetime] = None) -> "HistoryRecord":
        return cls(kind="stateChange", timestamp=timestamp or datetime.now(), payload={
            "pane": pane.value, "from": frm.value, "to": to.value})

    @classmethod
    def make_nudge(cls, pane: PaneID, action: str,
                   timestamp: Optional[datetime] = None) -> "HistoryRecord":
        return cls(kind="nudge", timestamp=timestamp or datetime.now(), payload={
            "pane": pane.value, "action": action})

    @classmethod
    def make_relay(cls, frm: PaneID, to: PaneID, characters: int, auto: bool,
                   note: Optional[str] = None,
                   timestamp: Optional[datetime] = None) -> "HistoryRecord":
        return cls(kind="relay", timestamp=timestamp or datetime.now(), payload={
            "from": frm.value, "to": to.value, "characters": characters,
            "auto": auto, "note": note})

    @classmethod
    def make_task_update(cls, task_id: UUID, pane: PaneID, status: PaneTaskStatus,
                         timestamp: Optional[datetime] = None) -> "HistoryRecord":
        return cls(kind="taskUpdate", timestamp=timestamp or datetime.now(), payload={
            "taskID": str(task_id), "pane": pane.value, "status": status.value})

    @classmethod
    def make_download(cls, filename: str, path: str, ok: bool,
                      error: Optional[str] = None,
                      timestamp: Optional[datetime] = None) -> "HistoryRecord":
        """Omarchy 拡張: ダウンロードの完了・失敗（設計 §6.3）。"""
        return cls(kind="download", timestamp=timestamp or datetime.now(), payload={
            "filename": filename, "path": path, "ok": ok, "error": error})

    @classmethod
    def make_delivery(cls, pane: PaneID, origin: str, outcome: str,
                      attempts: int, resubmits: int, elapsed: float,
                      note: Optional[str] = None,
                      timestamp: Optional[datetime] = None) -> "HistoryRecord":
        """到達確認の終端 1 件（macOS 版の .delivery と同じ payload 形式）。"""
        return cls(kind="delivery", timestamp=timestamp or datetime.now(), payload={
            "pane": pane.value, "origin": origin, "outcome": outcome,
            "attempts": attempts, "resubmits": resubmits, "elapsed": elapsed,
            "note": note})

    # ---- 表示 ----

    def kind_name(self) -> str:
        return {"send": "送信", "answer": "回答", "stateChange": "状態",
                "nudge": "ナッジ", "relay": "転送", "taskUpdate": "タスク",
                "delivery": "到達", "download": "ダウンロード"}[self.kind]

    def summary(self) -> str:
        p = self.payload
        if self.kind == "send":
            targets = "・".join(f"{t}号" for t in p.get("targets", []))
            results = p.get("results", [])
            ok = sum(1 for r in results if r.get("ok"))
            return f"送信 → {targets}（成功 {ok}/{len(results)}）"
        if self.kind == "answer":
            preview = p.get("preview", "")
            quoted = f"「{preview}」" if preview else ""
            return f"{p.get('pane')}号 の回答を取得（{p.get('characters')} 文字）{quoted}"
        if self.kind == "stateChange":
            frm = PaneState(p.get("from")).japanese
            to = PaneState(p.get("to")).japanese
            return f"{p.get('pane')}号 状態: {frm} → {to}"
        if self.kind == "nudge":
            return f"{p.get('pane')}号 ナッジ: {p.get('action')}"
        if self.kind == "relay":
            auto = ", 自動" if p.get("auto") else ""
            note = f" — {p['note']}" if p.get("note") else ""
            return (f"{p.get('from')}号 → {p.get('to')}号 転送"
                    f"（{p.get('characters')} 文字{auto}）{note}")
        if self.kind == "taskUpdate":
            return f"{p.get('pane')}号 タスク状態: {p.get('status')}"
        if self.kind == "delivery":
            origin = _origin_jp(p.get("origin", ""))
            resubmits = p.get("resubmits", 0) or 0
            extra = f"・再送クリック {resubmits} 回" if resubmits else ""
            if p.get("outcome") == "delivered":
                s = (f"{p.get('pane')}号 到達確認: 到達（{p.get('note') or ''}、"
                     f"{p.get('elapsed', 0):.1f} 秒、{origin}）{extra}")
                return s
            s = (f"{p.get('pane')}号 到達確認: 未達（{p.get('note') or '理由不明'}、"
                 f"注入 {p.get('attempts', 0)} 回、{p.get('elapsed', 0):.1f} 秒、{origin}）{extra}")
            return s
        if self.kind == "download":
            if p.get("ok"):
                return f"ダウンロード完了: {p.get('filename')} → {p.get('path')}"
            return f"ダウンロード失敗: {p.get('filename')}（{p.get('error') or '不明'}）"
        return ""


# ---- codec ----

def _encode_timestamp(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.isoformat(timespec="milliseconds")


def _decode_timestamp(value: Any) -> datetime:
    """ISO8601（文字列）または macOS 版形式（2001-01-01 UTC 基準の Double 秒）を読む。
    壊れた日付は「今日」に偽装せず例外を投げる。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (_SWIFT_REFERENCE + timedelta(seconds=float(value))).astimezone()
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            pass
    raise ValueError(f"Unrecognized date format: {value!r}")


def encode_line(record: HistoryRecord) -> str:
    """1 レコードを JSON 1 行にする（Swift の合成 Codable と同じ単一キー形式）。"""
    doc = {
        "id": str(record.id),
        "timestamp": _encode_timestamp(record.timestamp),
        "kind": {record.kind: record.payload},
    }
    return json.dumps(doc, ensure_ascii=False)


def decode_line(line: str) -> Optional[HistoryRecord]:
    """1 行をパースする。壊れた行・未知の種別は None（呼び出し側で無視する）。"""
    try:
        doc = json.loads(line)
        if not isinstance(doc, dict):
            return None
        rid = UUID(str(doc.get("id")))
        ts = _decode_timestamp(doc.get("timestamp"))
        kind_doc = doc.get("kind")
        if not isinstance(kind_doc, dict) or len(kind_doc) != 1:
            return None
        kind, payload = next(iter(kind_doc.items()))
        if kind not in KINDS or not isinstance(payload, dict):
            return None
        return HistoryRecord(id=rid, timestamp=ts, kind=kind, payload=payload)
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def decode(text: str) -> list[HistoryRecord]:
    """JSONL テキストをパースする。壊れた行は無視する。"""
    out = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        rec = decode_line(line)
        if rec is not None:
            out.append(rec)
    return out


_TIME_FMT = "%Y-%m-%d %H:%M:%S"


def _origin_jp(origin: str) -> str:
    try:
        return DeliveryOrigin(origin).japanese
    except ValueError:
        return origin


def markdown(records: list[HistoryRecord]) -> str:
    """Markdown エクスポート（macOS 版と同じ形式）。"""
    lines = ["# multi-muse 履歴", "",
             f"エクスポート日時: {datetime.now().strftime(_TIME_FMT)}", "",
             "| 時刻 | 種別 | 内容 |", "|---|---|---|"]
    for r in records:
        s = r.summary().replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {r.timestamp.strftime(_TIME_FMT)} | {r.kind_name()} | {s} |")
    lines += ["", "## 回答プレビュー", ""]
    for r in records:
        if r.kind == "answer" and r.payload.get("preview"):
            lines.append(f"- {r.timestamp.strftime(_TIME_FMT)} "
                         f"{r.payload['pane']}号（{r.payload['characters']} 文字）:")
            for l in r.payload["preview"].split("\n"):
                lines.append(f"  > {l}")
    lines += [""]
    return "\n".join(lines)


class HistoryStore:
    """追記と読み込み。壊れた行は無視し、件数を報告できるようにする。"""

    def __init__(self, file: Path, max_in_memory: int = 500):
        self.file = file
        self.max_in_memory = max_in_memory
        self.records: list[HistoryRecord] = []
        self.skipped_lines = 0
        self.on_append: Any = None   # UI 更新用フック（設定すれば追記時に呼ぶ）
        # records が変わるたびに増える。表示側は値が変わったときだけ描き直す
        self.revision = 0

    def load(self) -> None:
        try:
            text = self.file.read_text(encoding="utf-8")
        except (FileNotFoundError, IsADirectoryError, PermissionError):
            return
        records = decode(text)
        self.skipped_lines = len([l for l in text.split("\n")
                                  if l.strip()]) - len(records)
        self.records = records[-self.max_in_memory:]
        self.revision += 1

    def append(self, record: HistoryRecord) -> None:
        line = encode_line(record)
        self.records.append(record)
        del self.records[:-self.max_in_memory]
        self.revision += 1
        self.file.parent.mkdir(parents=True, exist_ok=True)
        with self.file.open("a", encoding="utf-8") as fh:   # O_APPEND 相当
            fh.write(line + "\n")
        if self.on_append is not None:
            try:
                self.on_append(record)
            except Exception:
                pass

    def markdown_for_export(self) -> str:
        return markdown(self.records)
