"""any-to-any 中継（relay）の通信路: GitHub Issue のコメントを使うキュー（gi 非依存・標準ライブラリのみ）。

送信側（各 Muse の VM 上の `multimuse-ctl relay send`）と受信側（oma のアプリ）が共有する部分。

- 中継キュー = MULTIMUSE_RELAY_REPO（既定 takezou621/muse-coord）の専用 Issue
  （タイトル RELAY_ISSUE_TITLE。MULTIMUSE_RELAY_ISSUE で番号を明示指定できる）。
- 要求コメント:  ```multimuse-relay\\n{"v":1,"id":"<uuid>","from":2,"to":[3,4],"text":"...","wait":60}\\n```
- 結果コメント:  ```multimuse-result\\n{"v":1,"id":"<uuid>","status":"...","panes":{...},...}\\n```
  JSON は 1 行（改行は \\n にエスケープされる）なので、本文中の ``` でフェンスが崩れない。
- gh CLI を subprocess で呼ぶだけで、資格情報は持たない（gh の認証をそのまま使う）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional
from urllib.parse import urlencode

from . import protocol as P

RELAY_VERSION = 1
DEFAULT_REPO = "takezou621/muse-coord"
RELAY_ISSUE_TITLE = "multimuse relay queue"
REQUEST_KIND = "multimuse-relay"
RESULT_KIND = "multimuse-result"

MAX_TEXT_CHARS = 4000
MAX_REPLY_CHARS = 12000         # 1 ペインの返信の上限（結果コメント全体は下の上限で更に詰める）
# GitHub のコメント本文の上限は 65536 字。JSON のエスケープ（\n・\"・\\）で返信は最大数倍に
# 膨らむので、結果コメントは組み立て後の長さで判定し、収まるまで返信を短くする。
MAX_COMMENT_CHARS = 65000
MIN_WAIT_SECONDS = 5.0
MAX_WAIT_SECONDS = P.MAX_WAIT_SECONDS
DEFAULT_WAIT_SECONDS = 60.0
# 送信側が結果コメントを待つ猶予（受信側の拾い上げ ≤ 5 秒 + 処理 + 投稿 + gh の遅延）。
# 受信側は「作成から wait + RESULT_GRACE_SECONDS」を過ぎた要求を処理しない（送信側が諦めた後）。
RESULT_GRACE_SECONDS = 90.0
GH_TIMEOUT_SECONDS = 30.0
PER_PAGE = 100
MAX_PAGES = 10

ENV_REPO = "MULTIMUSE_RELAY_REPO"
ENV_ISSUE = "MULTIMUSE_RELAY_ISSUE"
ENV_ENABLED = "MULTIMUSE_RELAY"
ENV_GH_BIN = "MULTIMUSE_GH_BIN"   # 異常レポートと同じ上書き口（検証でモック gh を差し込む）

_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_FENCE_RE = re.compile(r"```(multimuse-relay|multimuse-result)[ \t]*\r?\n(.*?)\r?\n```", re.S)

# 結果コメントのペインの phase（ControlService の phase に加えて）
BUSY_REJECTED = "busy_rejected"


# ---- gh の呼び出し ----


@dataclass
class GhOutput:
    returncode: int
    stdout: str
    stderr: str


GhRunner = Callable[[list, Optional[str]], GhOutput]


class GhError(Exception):
    """kind: missing（gh が無い）/ auth（未認証）/ not_found / rate_limited / failed"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def gh_binary() -> Optional[str]:
    return os.environ.get(ENV_GH_BIN) or shutil.which("gh")


def subprocess_gh_runner(args: list, stdin: Optional[str]) -> GhOutput:
    gh = gh_binary()
    if gh is None:
        raise GhError("missing", "gh CLI が見つかりません（PATH または MULTIMUSE_GH_BIN）")
    try:
        proc = subprocess.run([gh, *args], input=stdin, capture_output=True, text=True,
                              timeout=GH_TIMEOUT_SECONDS,
                              env=dict(os.environ, GH_PROMPT_DISABLED="1", NO_COLOR="1"))
    except FileNotFoundError:
        raise GhError("missing", f"gh CLI を起動できません: {gh}")
    except subprocess.TimeoutExpired:
        raise GhError("failed", f"gh が {GH_TIMEOUT_SECONDS:.0f} 秒以内に終わりませんでした")
    return GhOutput(proc.returncode, proc.stdout, proc.stderr)


def _classify(stderr: str) -> str:
    s = stderr.lower()
    if "gh auth login" in s or "authentication" in s or "http 401" in s or "not logged" in s:
        return "auth"
    if "rate limit" in s or "http 429" in s:
        return "rate_limited"
    if "http 404" in s or "not found" in s:
        return "not_found"
    return "failed"


class GhClient:
    """GitHub REST を gh api で叩く薄いラッパ（呼び出し 1 回 = gh 1 回）。"""

    def __init__(self, repo: str, runner: GhRunner = subprocess_gh_runner):
        # "." / ".." だけのセグメントは API パスの正規化で別のエンドポイントを指しうる
        if not _REPO_RE.match(repo) or any(set(seg) == {"."} for seg in repo.split("/")):
            raise GhError("failed", f"リポジトリ名が不正です: {repo!r}")
        self.repo = repo
        self.runner = runner

    def _api(self, method: str, path: str, body: Optional[dict] = None):
        args = ["api", "-X", method, "-H", "Accept: application/vnd.github+json", path]
        stdin = None
        if body is not None:
            args += ["--input", "-"]
            stdin = json.dumps(body, ensure_ascii=False)
        out = self.runner(args, stdin)
        if out.returncode != 0:
            message = (out.stderr or out.stdout or "").strip()[:500]
            raise GhError(_classify(message), f"gh api {method} {path} が失敗: {message}")
        try:
            return json.loads(out.stdout) if out.stdout.strip() else None
        except ValueError:
            raise GhError("failed", f"gh api {method} {path} の出力を解釈できません")

    def _get_pages(self, path: str, query: dict) -> list:
        items: list = []
        for page in range(1, MAX_PAGES + 1):
            data = self._api("GET", f"{path}?{urlencode(dict(query, per_page=PER_PAGE, page=page))}")
            if isinstance(data, dict):   # search API は {"items": [...]}
                data = data.get("items")
            if not isinstance(data, list):
                raise GhError("failed", f"{path} の応答が配列ではありません")
            items.extend(data)
            if len(data) < PER_PAGE:
                break
        return items

    def find_issue(self, title: str = RELAY_ISSUE_TITLE) -> Optional[int]:
        """タイトル完全一致の open な Issue（PR を除く）のうち最小番号。閉じた Issue は
        使わない（閉じれば新しいキューに切り替わる）。検索 API の索引遅れに備え、
        見つからなければ open な Issue の一覧も見る。"""
        found: list[int] = []
        try:
            q = f'repo:{self.repo} is:issue is:open in:title "{title}"'
            items = self._get_pages("search/issues", {"q": q})
            found = _matching(items, title)
        except GhError as e:
            if e.kind in ("missing", "auth"):
                raise
        if not found:
            found = _matching(self._get_pages(f"repos/{self.repo}/issues", {"state": "open"}),
                              title)
        return min(found) if found else None

    def issue_is_open(self, issue: int) -> bool:
        data = self._api("GET", f"repos/{self.repo}/issues/{int(issue)}")
        return isinstance(data, dict) and data.get("state") == "open"

    def create_issue(self, title: str, body: str) -> int:
        data = self._api("POST", f"repos/{self.repo}/issues", {"title": title, "body": body})
        return int(data["number"])

    def list_comments(self, issue: int, since: Optional[str]) -> list[dict]:
        query = {"since": since} if since else {}
        return self._get_pages(f"repos/{self.repo}/issues/{int(issue)}/comments", query)

    def post_comment(self, issue: int, body: str) -> dict:
        return self._api("POST", f"repos/{self.repo}/issues/{int(issue)}/comments",
                         {"body": body})


def _matching(items: list, title: str) -> list[int]:
    return [int(i["number"]) for i in items
            if isinstance(i, dict) and i.get("title") == title and "pull_request" not in i
            and i.get("state", "open") == "open"
            and isinstance(i.get("number"), int) and not isinstance(i.get("number"), bool)]


def repo_from_env(env=None) -> str:
    env = os.environ if env is None else env
    return env.get(ENV_REPO) or DEFAULT_REPO


def issue_from_env(env=None) -> Optional[int]:
    """MULTIMUSE_RELAY_ISSUE（未設定なら None。数値でなければ ValueError）。"""
    env = os.environ if env is None else env
    raw = (env.get(ENV_ISSUE) or "").strip()
    if not raw:
        return None
    value = int(raw)
    if value <= 0:
        raise ValueError(f"{ENV_ISSUE} は正の整数で指定してください")
    return value


# ---- マーカー ----


def _fence(kind: str, payload: dict) -> str:
    return f"```{kind}\n{json.dumps(payload, ensure_ascii=False)}\n```"


def parse_markers(body: str) -> list[tuple[str, object]]:
    """本文中のマーカー（kind, 解釈済み JSON）。JSON でないものは捨てる。"""
    out: list[tuple[str, object]] = []
    for m in _FENCE_RE.finditer(body or ""):
        try:
            out.append((m.group(1), json.loads(m.group(2))))
        except ValueError:
            continue
    return out


@dataclass(frozen=True)
class RelayRequest:
    id: str
    frm: int
    to: tuple
    text: str
    wait: float

    def to_payload(self) -> dict:
        return {"v": RELAY_VERSION, "id": self.id, "from": self.frm, "to": list(self.to),
                "text": self.text, "wait": self.wait}

    def to_comment(self) -> str:
        to = ",".join(f"{n}号" for n in self.to)
        return (f"{self.frm}号 → {to} の中継要求（multi-muse が処理します）\n\n"
                + _fence(REQUEST_KIND, self.to_payload()))

    @property
    def injected_text(self) -> str:
        """宛先ペインへ注入する本文（送信者を前置する）。"""
        return f"[{self.frm}号から] {self.text}"


def _pane_no(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 4


def validate_request(payload) -> RelayRequest:
    """不正なら ValueError。宛先から送信者自身は除き、残りが無ければ（自分宛てのみ）不正。"""
    if not isinstance(payload, dict) or payload.get("v") != RELAY_VERSION:
        raise ValueError("v が違います")
    rid = payload.get("id")
    if not isinstance(rid, str) or not _ID_RE.match(rid):
        raise ValueError("id が不正です")
    frm = payload.get("from")
    if not _pane_no(frm):
        raise ValueError("from は 1〜4 です")
    to = payload.get("to")
    if (not isinstance(to, list) or not to or not all(_pane_no(v) for v in to)
            or len(set(to)) != len(to)):
        raise ValueError("to は重複のない 1〜4 の配列です")
    targets = tuple(v for v in to if v != frm)
    if not targets:
        raise ValueError("自分宛てだけの中継はできません")
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text が空です")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"text が長すぎます（上限 {MAX_TEXT_CHARS} 字）")
    wait = payload.get("wait", DEFAULT_WAIT_SECONDS)
    if (not isinstance(wait, (int, float)) or isinstance(wait, bool)
            or not MIN_WAIT_SECONDS <= wait <= MAX_WAIT_SECONDS):
        raise ValueError(f"wait は {MIN_WAIT_SECONDS:.0f}〜{MAX_WAIT_SECONDS:.0f} 秒です")
    return RelayRequest(id=rid, frm=frm, to=targets, text=text, wait=float(wait))


def result_comment(result: dict) -> str:
    """結果コメントの本文。各ペインの reply は MAX_REPLY_CHARS で切り、それでも
    MAX_COMMENT_CHARS を超えるなら（長文の返信が複数・エスケープで膨らむ）全ペインの
    reply を段階的に短くして必ず上限に収める。"""
    status = result.get("status")
    panes = result.get("panes") or {}
    summary = " / ".join(f"{n}号: {p.get('phase')}" for n, p in panes.items())
    head = f"中継結果 {result.get('id')}（{status}）{summary}\n\n"
    limit = MAX_REPLY_CHARS
    while True:
        clipped = dict(result, panes={
            n: (dict(p, reply=clip(p.get("reply"), limit))
                if isinstance(p, dict) and isinstance(p.get("reply"), str) else p)
            for n, p in panes.items()})
        body = head + _fence(RESULT_KIND, clipped)
        if len(body) <= MAX_COMMENT_CHARS or limit == 0:
            return body
        limit //= 2


def find_result(comments: list[dict], relay_id: str) -> Optional[dict]:
    for c in comments:
        for kind, payload in parse_markers(c.get("body") or ""):
            if (kind == RESULT_KIND and isinstance(payload, dict)
                    and payload.get("id") == relay_id):
                return payload
    return None


def clip(text: Optional[str], limit: int = MAX_REPLY_CHARS) -> Optional[str]:
    if text is None or len(text) <= limit:
        return text
    return text[:limit] + f"\n…（{len(text) - limit} 字省略）"


# ---- 時刻 ----


def parse_github_time(value) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def github_time(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- 終了コード（送信側） ----


def relay_exit_code(result: dict) -> int:
    """結果コメントから終了コードを決める（ローカル send の --wait-for reply と同じ体系）。

    0: 全宛先が返信 / 10: 一部 / 5: 全宛先が別件の処理中で送らなかった /
    11: 返信 0 で全宛先が確定（未達・失敗） / 12: 返信 0 で待機時間切れ /
    1: 受信側の内部エラー（busy ではないので再送しても同じ結果になりうる）"""
    if result.get("status") == "error":
        return P.EXIT_INTERNAL
    panes = list((result.get("panes") or {}).values())
    if result.get("status") == "rejected" or not panes:
        return P.EXIT_REJECTED
    phases = [p.get("phase") for p in panes]
    replied = phases.count(P.REPLIED)
    if replied == len(phases):
        return P.EXIT_OK
    if replied > 0:
        return P.EXIT_PARTIAL
    if all(ph == BUSY_REJECTED for ph in phases):
        return P.EXIT_REJECTED
    if all(ph in P.TERMINAL_PHASES or ph == BUSY_REJECTED for ph in phases):
        return P.EXIT_ALL_FAILED
    return P.EXIT_WAIT_TIMEOUT
