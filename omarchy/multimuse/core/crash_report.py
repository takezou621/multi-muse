"""異常レポートの純粋ロジック（gi 非依存）。

Web プロセス終了・未捕捉例外・クラッシュループ停止を GitHub Issue として
自動報告するための、レポート構造・Markdown/JSON 生成・ファイル名生成・
保持削除の選定・送信抑制の判定をまとめる。保存と送信の実処理は
multimuse/crash_reports.py（subprocess + threading）が担う。

プライバシー（重要）:
- URL はホスト名だけ残す（トークン・パス・クエリは出さない）。本文中の URL も
  sanitize_text() で scheme://host に短縮する
- Bearer / token / cookie / password 系の値はマスクする
- ホームディレクトリの絶対パス（境界付き・macOS の /System/Volumes/Data 経由含む）
  は ~ に置換し、ユーザー名も置換する
- 未捕捉例外は例外メッセージを含めず、スタックフレーム（format_tb）と例外型名だけを
  実処理側（crash_reports.py）が渡す
"""

from __future__ import annotations

import getpass
import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional
from urllib.parse import urlsplit

ISSUE_REPO = "takezou621/multi-muse"

PLATFORM_OMARCHY = "Omarchy"
PLATFORM_MACOS = "macOS"

KIND_WEB_PROCESS = "web-process-terminated"
KIND_UNCAUGHT = "uncaught-exception"
KIND_CRASH_LOOP = "crash-loop-stopped"

# ローカル保存: 直近 20 ペア（.md と .json）だけ残して削除
KEEP_REPORTS = 20
REPORT_DIR_NAME = "crash-reports"
STATE_FILENAME = "send-state.json"

# 同一異常（kind + ペイン）は 10 分以内に再送しない
SUPPRESS_WINDOW_SECONDS = 600.0

# 長さ上限（トレースバック・本文全体）
MAX_TRACEBACK_CHARS = 4000
MAX_BODY_CHARS = 20000

_TITLE_TOKEN_RE = re.compile(r"[^A-Za-z0-9_-]+")


@dataclass
class CrashReport:
    """1 件の異常レポート。Markdown / JSON はこの構造から作る。"""

    kind: str                      # KIND_* のいずれか
    occurred_at: str               # ISO8601（tz 付き）
    app_version: str
    platform: str                  # "Omarchy" / "macOS"
    os_version: str
    engine_version: str            # WebKitGTK / WKWebView の版
    pane: Optional[int] = None     # ペイン番号 1..4（例外などは None）
    reason: Optional[str] = None   # 終了理由コード / 例外種別
    url_host: Optional[str] = None
    restarts: Optional[int] = None  # 自動再読込の累計（クラッシュループ時）
    media_disabled_reason: Optional[str] = None
    traceback: Optional[str] = None  # ホーム置換・切り詰め済み


# URL（クエリ・パス・トークンごと捨てる）と資格情報系の値をマスクするパターン
_URL_RE = re.compile(r"(?i)\bhttps?://[^\s\"'<>(){}\[\],;]+")
_SECRET_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"(bearer|set-cookie|authorization|api[_-]?key|password|passwd|secret|token|cookie)"
    r"([\"']?\s*[=:]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;)\]}]+)")
_BEARER_TOKEN_RE = re.compile(r"(?i)\b(bearer)(\s+)([A-Za-z0-9._~+/-]+=*)")

_MAX_REASON_CHARS = 200


def host_of(url: str) -> str:
    """URL からホスト名だけを取り出す。トークン・ポート・パスは捨てる。

    認証トークンの入った URL（https://host/?token=xxx）を渡しても
    ホスト名しか出ないことをテストで担保する。
    """
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https"):
        return ""
    host = parts.hostname or ""
    return host.lower()


def current_user() -> str:
    """現在のユーザー名（取れなければ空文字）。"""
    try:
        return getpass.getuser() or ""
    except Exception:
        return ""


def replace_home(text: str, home: Optional[str] = None) -> str:
    """テキスト中のホームディレクトリの絶対パスを ~ に置換する。

    単純部分一致ではなく境界付きで置換する（/home/user が /home/user2 の
    一部として誤置換されない）。macOS のデータボリューム経由のパス
    （/System/Volumes/Data + ホーム）も置換する。
    """
    if not text:
        return ""
    if home is None:
        home = os.path.expanduser("~")
    if not home or home == "~":
        return text
    variants = {home, "/System/Volumes/Data" + home}
    for variant in sorted(variants, key=len, reverse=True):
        text = re.sub(r"(?<![A-Za-z0-9_-])" + re.escape(variant) + r"(?![A-Za-z0-9_-])",
                      "~", text)
    return text


def replace_username(text: str, user: Optional[str] = None) -> str:
    """テキスト中のユーザー名を [user] に置換する（境界付き）。

    user/root という一般的な語は置換しない（本文を壊さないため）。
    """
    if not text:
        return ""
    if user is None:
        user = current_user()
    if not user or user.lower() in ("user", "root"):
        return text
    # 後方境界は前方と対称に (?![A-Za-z0-9_])。. や - を許すと
    # kawai.local（ホスト名）や kawai-laptop が置換されず残る。
    pattern = r"(?<![A-Za-z0-9_])" + re.escape(user) + r"(?![A-Za-z0-9_])"
    return re.sub(pattern, "[user]", text)


def sanitize_text(text: str, home: Optional[str] = None,
                  user: Optional[str] = None) -> str:
    """本文テキストの共通サニタイザ。

    - URL を scheme://host に短縮する（クエリのトークン等を出さない）
    - Bearer / token / cookie / password 系の値を [MASKED] にする
    - ホームパスとユーザー名を置換する
    """
    if not text:
        return ""
    if home is None:
        home = os.path.expanduser("~")

    def _shorten_url(match: re.Match) -> str:
        host = host_of(match.group(0))
        scheme = match.group(0).split("://", 1)[0].lower()
        return f"{scheme}://{host}" if host else "[URL]"

    text = _URL_RE.sub(_shorten_url, text)
    text = _BEARER_TOKEN_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[MASKED]", text)
    text = _SECRET_KV_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}[MASKED]", text)
    text = replace_home(text, home=home)
    text = replace_username(text, user=user)
    return text


def clip(text: str, limit: int) -> str:
    """長さ上限で切り詰める（切り詰めた旨を末尾に残す）。"""
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（切り詰めました）"


_FENCE_LINE_RE = re.compile(r"^`{3,}", re.M)


def fence_for(texts: Iterable[str]) -> str:
    """本文を包むコードフェンス。本文に含まれる最長のバッククォート連続より
    1 文字長くする（トレースバックに ``` が混ざってもコードブロックを壊さない）。"""
    longest = 0
    for text in texts:
        for match in re.finditer(r"`+", text or ""):
            longest = max(longest, len(match.group(0)))
    return "`" * max(3, longest + 1)


def clip_markdown(text: str, limit: int) -> str:
    """本文を切り詰める。コードブロックの途中で切れた場合は閉じフェンスを補う。

    開閉判定は CommonMark の規則（開いているフェンスと同じ長さ以上の
    行頭フェンス行でのみ閉じる）に従う。マッチ数の偶奇だけでは、本文中に
    より短い行頭フェンスが混ざったときに閉じ位置が逆転する。
    """
    if len(text) <= limit:
        return text
    cut = text[:limit]
    open_len: Optional[int] = None
    for match in _FENCE_LINE_RE.finditer(cut):
        length = len(match.group(0))
        if open_len is None:
            open_len = length
        elif length >= open_len:
            open_len = None
    if open_len is not None:
        # コードブロックの途中で切れている: 開いているフェンスと同じ長さで閉じる
        cut += "\n…（切り詰めました）\n" + "`" * open_len
    else:
        cut += "\n…（切り詰めました）"
    return cut


def build(*, kind: str, occurred_at: datetime, app_version: str, platform: str,
          os_version: str, engine_version: str,
          pane: Optional[int] = None, reason: Optional[str] = None,
          url: str = "", restarts: Optional[int] = None,
          media_disabled_reason: Optional[str] = None,
          traceback_text: Optional[str] = None,
          home: Optional[str] = None,
          user: Optional[str] = None) -> CrashReport:
    """生の入力からレポートを作る（サニタイズはここで完結させる）。

    URL はホスト名だけ。トレースバック・理由・メディア無効化の理由は
    共通サニタイザ（URL 短縮・資格情報マスク・ホーム/ユーザー名置換）を
    通してから切り詰めて持つ。
    """
    tb = None
    if traceback_text:
        tb = clip(sanitize_text(traceback_text, home=home, user=user),
                  MAX_TRACEBACK_CHARS)
    reason_text = sanitize_text(reason or "", home=home, user=user)
    reason = clip(reason_text, _MAX_REASON_CHARS) if reason_text else None
    return CrashReport(
        kind=kind,
        occurred_at=occurred_at.astimezone().isoformat(timespec="milliseconds"),
        app_version=app_version,
        platform=platform,
        os_version=os_version,
        engine_version=engine_version,
        pane=pane,
        reason=reason,
        url_host=host_of(url) or None,
        restarts=restarts,
        media_disabled_reason=(clip(sanitize_text(media_disabled_reason, home=home,
                                                  user=user), _MAX_REASON_CHARS)
                                if media_disabled_reason else None),
        traceback=tb)


def json_text(report: CrashReport) -> str:
    """JSON 文字列（ローカルの .json と Markdown 併記に使う）。"""
    return json.dumps(asdict(report), ensure_ascii=False, indent=1)


def _md_line(label: str, value: Any) -> str:
    return f"- {label}: {value}"


def markdown(report: CrashReport) -> str:
    """Issue 本文（.md）。JSON を併記する。機密（トークン・絶対パス）を含めない。

    フェンスは本文に含まれるバッククォート連続より長くする（トレースバックに
    ``` が混ざってもコードブロックを壊さない）。切り詰めはコードブロックが
    閉じた形で終わるように行う（clip_markdown）。
    """
    json_body = json_text(report)
    tb_fence = fence_for([report.traceback or ""])
    json_fence = fence_for([json_body])
    lines = [
        _md_line("発生日時", report.occurred_at),
        _md_line("アプリバージョン", report.app_version),
        _md_line("プラットフォーム", report.platform),
        _md_line("OS", report.os_version or "（不明）"),
        _md_line("エンジン", report.engine_version or "（不明）"),
    ]
    if report.pane is not None:
        lines.append(_md_line("ペイン", report.pane))
    if report.reason:
        lines.append(_md_line("終了理由 / 例外", report.reason))
    if report.url_host:
        lines.append(_md_line("URL（ホスト名のみ）", report.url_host))
    if report.restarts is not None:
        lines.append(_md_line("自動再読込の累計", report.restarts))
    if report.media_disabled_reason:
        lines.append(_md_line("メディア無効化の理由", report.media_disabled_reason))
    if report.traceback:
        lines.extend(["", tb_fence, report.traceback, tb_fence])
    lines.extend(["", f"{json_fence}json", json_body, json_fence])
    return clip_markdown("\n".join(lines), MAX_BODY_CHARS)


def issue_title(report: CrashReport) -> str:
    """Issue タイトル。内部呼称（1号 等）は入れず、ペイン番号だけを出す。

    例: [crash-report] Omarchy pane1 web-process-terminated (crashed)
    """
    reason = report.reason or "unknown"
    pane_part = f" pane{report.pane}" if report.pane is not None else ""
    return f"[crash-report] {report.platform}{pane_part} {report.kind} ({reason})"


def filename_stem(report: CrashReport) -> str:
    """保存ファイル名（拡張子なし）。時刻降順ソート可能な形式。

    UTC で整形する（ローカルタイムゾーンの DST 戻しで 1 時間逆転しても
    名前順 = 時刻順が壊れないようにする。prune の並び替え前提）。
    """
    try:
        dt = datetime.fromisoformat(report.occurred_at).astimezone(timezone.utc)
        stamp = dt.strftime("%Y%m%d-%H%M%S") + f"-{dt.microsecond // 1000:03d}"
    except ValueError:
        stamp = "unknown"
    kind = _TITLE_TOKEN_RE.sub("-", report.kind or "report").strip("-") or "report"
    pane = f"pane{report.pane}" if report.pane is not None else "pane0"
    return f"crash-{stamp}-{kind}-{pane}"


def prune_targets(stems: Iterable[str], keep: int = KEEP_REPORTS) -> list[str]:
    """保存済みレポート（stem = 拡張子なし名）から削除対象を選定する。

    ファイル名は crash-<時刻>-… なので名前順 = 時刻順。新しい方から keep 件を
    残し、それ以外（古いもの）を削除対象として返す。.md / .json のペアは
    呼び出し側が同じ stem で両方消す。
    """
    ordered = sorted(set(stems), reverse=True)
    return list(ordered[keep:]) if len(ordered) > keep else []


def suppression_key(kind: str, pane: Optional[int]) -> str:
    """送信抑制のキー（kind + ペイン単位）。"""
    return f"{kind}:pane{pane if pane is not None else 0}"


def should_send(last_sent: Mapping[str, float], kind: str, pane: Optional[int],
                now: float,
                window_seconds: float = SUPPRESS_WINDOW_SECONDS) -> bool:
    """同一異常（kind + ペイン）は window_seconds 内で 1 回だけ送る。

    最終送信時刻は crash-reports 配下の状態ファイルに永続化されるため、
    起動直後クラッシュの連投も防げる（読み書きは実処理側）。
    """
    last = last_sent.get(suppression_key(kind, pane))
    if last is None:
        return True
    return (now - last) >= window_seconds


def mark_sent(last_sent: dict, kind: str, pane: Optional[int], now: float) -> None:
    """送信したことを記録する（状態ファイルへは実処理側が書き出す）。"""
    last_sent[suppression_key(kind, pane)] = now
