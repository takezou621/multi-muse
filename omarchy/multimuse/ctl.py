"""multimuse-ctl: 起動中の multi-muse を制御 API（ローカル Unix ソケット）で操作する CLI。

標準ライブラリのみ（gi 不要）。SSH でそのマシンの同じユーザーとして実行すれば完結する。
標準出力には常に JSON オブジェクトを 1 つだけ出す（エラー時も）。補助メッセージは標準エラー。

  multimuse-ctl status
  multimuse-ctl send --to 2,3,4 '進捗を1行で報告してください' --wait 60
  printf '%s' "$MSG" | multimuse-ctl send --to 2,3,4 --stdin --wait 60
  multimuse-ctl diagnose --panes 2,3,4      # 実DOM診断（本文なし）
  multimuse-ctl clear-draft --to 2,3,4 '残った送信文'  # 完全一致時のみ消去
  multimuse-ctl wait <job_id> --timeout 60
  multimuse-ctl result <job_id>
  multimuse-ctl relay send --from 2 --to 3,4 --wait 60 '本文'   # GitHub 経由の any-to-any 中継
  multimuse-ctl relay result <relay_id>

relay はローカルソケットを使わない（gh CLI の認証と muse-coord へのアクセスだけが前提）。
終了コードは README の表を参照（0 成功 / 3 アプリ未起動 / 4 認証失敗 /
5 送信拒否 / 10 一部のみ / 11 全件未達 / 12 待機時間切れ ほか）。
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import uuid4

from .control import protocol as P
from .control import relay_wire as W
from .paths import resolve_control_paths

CONNECT_TIMEOUT_SECONDS = 5.0
REQUEST_TIMEOUT_SECONDS = 30.0
RELAY_POLL_SECONDS = 3.0
RELAY_RESULT_LOOKBACK_MINUTES = 60.0


class CtlFailure(Exception):
    def __init__(self, exit_code: int, code: str, message: str, details: Optional[dict] = None):
        super().__init__(message)
        self.exit_code = exit_code
        self.error = {"code": code, "message": message, "details": details or {}}


class Connection:
    """1 本の接続で複数の要求を順に送る（send → wait を同じ接続で行う）。"""

    def __init__(self) -> None:
        try:
            paths = resolve_control_paths()
        except SystemExit as e:   # 環境変数の誤り。標準出力を JSON に保つ
            raise CtlFailure(P.EXIT_USAGE, "USAGE", str(e))
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(CONNECT_TIMEOUT_SECONDS)
        try:
            self.sock.connect(str(paths.socket))
        except OSError as e:
            self.sock.close()
            raise CtlFailure(P.EXIT_UNREACHABLE, "UNREACHABLE",
                             f"multi-muse の制御ソケットに接続できません（アプリが起動して"
                             f"いない可能性があります）: {paths.socket}: {e}")
        try:
            with open(paths.token, "r", encoding="ascii") as f:
                self.token = f.read().strip()
        except OSError as e:
            self.sock.close()
            raise CtlFailure(P.EXIT_UNAUTHORIZED, "TOKEN_UNREADABLE",
                             f"トークンを読めません（アプリと同じユーザーで実行してください）: "
                             f"{paths.token}: {e}")
        self._buffer = b""

    def call(self, op: str, params: dict, timeout: float = REQUEST_TIMEOUT_SECONDS) -> dict:
        req = {"v": P.PROTOCOL_VERSION, "id": str(uuid4()), "token": self.token,
               "op": op, "params": params}
        self.sock.settimeout(timeout)
        try:
            self.sock.sendall(json.dumps(req, ensure_ascii=False).encode("utf-8") + b"\n")
            while b"\n" not in self._buffer:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise CtlFailure(P.EXIT_UNREACHABLE, "CONNECTION_CLOSED",
                                     "応答の前に接続が切れました")
                self._buffer += chunk
        except socket.timeout:
            raise CtlFailure(P.EXIT_UNREACHABLE, "TIMEOUT", f"{op} の応答がありません")
        except OSError as e:
            raise CtlFailure(P.EXIT_UNREACHABLE, "IO_ERROR", f"通信エラー: {e}")
        line, self._buffer = self._buffer.split(b"\n", 1)
        try:
            resp = json.loads(line.decode("utf-8"))
        except ValueError:
            raise CtlFailure(P.EXIT_INTERNAL, "BAD_RESPONSE", "応答を解釈できません")
        if not isinstance(resp, dict):
            raise CtlFailure(P.EXIT_INTERNAL, "BAD_RESPONSE", "応答を解釈できません")
        if not resp.get("ok"):
            err = resp.get("error") or {}
            code = err.get("code", P.ErrorCode.INTERNAL_ERROR)
            raise CtlFailure(P.EXIT_FOR_ERROR.get(code, P.EXIT_INTERNAL), code,
                             err.get("message", ""), err.get("details"))
        return resp.get("data") or {}

    def close(self) -> None:
        self.sock.close()


def _panes(value: str) -> list[int]:
    try:
        panes = [int(v) for v in value.split(",") if v.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError("ペインは 1〜4 をカンマ区切りで指定します（例: 2,3,4）")
    if not panes or any(p not in (1, 2, 3, 4) for p in panes) or len(set(panes)) != len(panes):
        raise argparse.ArgumentTypeError("ペインは重複のない 1〜4 をカンマ区切りで指定します")
    return panes


def _wait_seconds(value: str) -> float:
    seconds = float(value)
    if not 0 <= seconds <= P.MAX_WAIT_SECONDS:
        raise argparse.ArgumentTypeError(f"0〜{P.MAX_WAIT_SECONDS:.0f} 秒で指定します")
    return seconds


def _pane_no(value: str) -> int:
    try:
        pane = int(value)
    except ValueError:
        pane = 0
    if pane not in (1, 2, 3, 4):
        raise argparse.ArgumentTypeError("ペインは 1〜4 で指定します")
    return pane


def _relay_wait_seconds(value: str) -> float:
    seconds = float(value)
    if not W.MIN_WAIT_SECONDS <= seconds <= W.MAX_WAIT_SECONDS:
        raise argparse.ArgumentTypeError(
            f"{W.MIN_WAIT_SECONDS:.0f}〜{W.MAX_WAIT_SECONDS:.0f} 秒で指定します")
    return seconds


def _issue_no(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("Issue 番号は正の整数です")
    return number


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):   # 引数エラーも JSON + 終了コード 2
        raise CtlFailure(P.EXIT_USAGE, "USAGE", message)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="multimuse-ctl",
                     description="起動中の multi-muse をローカル制御 API で操作する")
    parser.add_argument("--version", action="store_true", help="版を表示")
    sub = parser.add_subparsers(dest="command", parser_class=_Parser)
    sub.add_parser("ping", help="アプリが応答するか")
    status = sub.add_parser("status", help="各ペインのログイン・生成・待機状態")
    status.add_argument("--panes", type=_panes, default=None, help="例: 2,3,4（既定は全ペイン）")
    status.add_argument("--no-refresh", action="store_true",
                        help="プローブし直さず直近の観測を返す")
    send = sub.add_parser("send", help="指定ペインへ送信（到達確認・返信回収つき）")
    send.add_argument("--to", type=_panes, required=True, help="宛先ペイン（例: 2,3,4）")
    send.add_argument("text", nargs="?", help="送信文（--stdin なら標準入力から読む）")
    send.add_argument("--stdin", action="store_true", help="送信文を標準入力から読む")
    send.add_argument("--wait", type=_wait_seconds, default=0.0,
                      help="結果を待つ秒数（0 なら受理だけ返す。既定 0）")
    send.add_argument("--wait-for", choices=[P.UNTIL_REPLY, P.UNTIL_DELIVERY],
                      default=P.UNTIL_REPLY, help="reply=返信回収まで（既定）/ delivery=到達まで")
    wait = sub.add_parser("wait", help="送信済みジョブの結果を待つ")
    wait.add_argument("job_id")
    wait.add_argument("--timeout", type=_wait_seconds, default=60.0)
    wait.add_argument("--wait-for", choices=[P.UNTIL_REPLY, P.UNTIL_DELIVERY],
                      default=P.UNTIL_REPLY)
    diagnose = sub.add_parser("diagnose", help="実DOM診断（入力種別・ボタン候補、本文なし）")
    diagnose.add_argument("--panes", type=_panes, default=None, help="例: 2,3,4（既定は全ペイン）")
    clear = sub.add_parser("clear-draft", help="入力欄が指定文と完全一致するときだけ消す")
    clear.add_argument("--to", type=_panes, required=True, help="宛先ペイン（例: 2,3,4）")
    clear.add_argument("text", nargs="?", help="消す文（--stdin なら標準入力から読む）")
    clear.add_argument("--stdin", action="store_true", help="消す文を標準入力から読む")
    result = sub.add_parser("result", help="ジョブの現在の結果（待たない）")
    result.add_argument("job_id", nargs="?", help="省略時は直近のジョブ")

    relay = sub.add_parser("relay", help="GitHub（muse-coord の専用 Issue）経由の any-to-any 中継")
    rsub = relay.add_subparsers(dest="relay_command", parser_class=_Parser)
    rsend = rsub.add_parser("send", help="他の号へ中継して結果（到達・反応・返信）を待つ")
    rsend.add_argument("--from", dest="frm", type=_pane_no, required=True,
                       help="送信者の号（1〜4）")
    rsend.add_argument("--to", type=_panes, required=True, help="宛先の号（例: 3,4）")
    rsend.add_argument("text", nargs="?", help="送信文（--stdin なら標準入力から読む）")
    rsend.add_argument("--stdin", action="store_true", help="送信文を標準入力から読む")
    rsend.add_argument("--wait", type=_relay_wait_seconds, default=W.DEFAULT_WAIT_SECONDS,
                       help="宛先の返信を待つ秒数（既定 60）")
    rresult = rsub.add_parser("result", help="中継の結果コメントを探す（待たない）")
    rresult.add_argument("relay_id")
    for p in (rsend, rresult):
        p.add_argument("--repo", default=None,
                       help=f"中継キューのリポジトリ（既定 ${W.ENV_REPO} か {W.DEFAULT_REPO}）")
        p.add_argument("--issue", type=_issue_no, default=None,
                       help=f"中継キューの Issue 番号（既定 ${W.ENV_ISSUE} かタイトル検索）")
    return parser


def _read_text(args) -> str:
    if args.stdin and args.text is not None:
        raise CtlFailure(P.EXIT_USAGE, "USAGE", "文は引数か --stdin のどちらかで指定します")
    text = sys.stdin.read() if args.stdin else args.text
    if not text or not text.strip():
        raise CtlFailure(P.EXIT_USAGE, "USAGE", "文が空です")
    return text


def run(argv: list[str], gh_runner: Optional[W.GhRunner] = None) -> tuple[int, dict]:
    args = build_parser().parse_args(argv)
    if args.version:
        from . import __version__
        return P.EXIT_OK, {"version": __version__, "protocol_version": P.PROTOCOL_VERSION}
    if args.command is None:
        raise CtlFailure(P.EXIT_USAGE, "USAGE", "コマンドを指定してください"
                         "（ping / status / send / wait / result / diagnose / clear-draft / relay）")
    if args.command == "relay":   # ローカルソケットを使わない
        return run_relay(args, gh_runner or W.subprocess_gh_runner)
    if args.command in ("send", "clear-draft"):
        text = _read_text(args)

    conn = Connection()
    try:
        if args.command == "ping":
            return P.EXIT_OK, conn.call("ping", {})
        if args.command == "status":
            params: dict = {"refresh": not args.no_refresh}
            if args.panes:
                params["panes"] = args.panes
            return P.EXIT_OK, conn.call("status", params)
        if args.command == "diagnose":
            params = {"panes": args.panes} if args.panes else {}
            return P.EXIT_OK, conn.call("diagnose", params)
        if args.command == "clear-draft":
            data = conn.call("clear_draft", {"to": args.to, "text": text})
            panes = data.get("panes") or {}
            ok = bool(panes) and all(p.get("ok") for p in panes.values())
            return (P.EXIT_OK if ok else P.EXIT_REJECTED), data
        if args.command == "result":
            params = {"job_id": args.job_id} if args.job_id else {"latest": True}
            return P.EXIT_OK, conn.call("result", params)
        if args.command == "send":
            job = conn.call("send", {"to": args.to, "text": text})
            if args.wait <= 0:
                return P.EXIT_OK, job
            job_id = job["job_id"]
            timeout = args.wait
            until = args.wait_for
        else:   # wait
            job_id, timeout, until = args.job_id, args.timeout, args.wait_for
        data = conn.call("wait", {"job_id": job_id, "timeout": timeout, "until": until},
                         timeout=timeout + REQUEST_TIMEOUT_SECONDS)
        data["until"] = until
        return P.job_exit_code(data, until), data
    finally:
        conn.close()


# ---- relay（GitHub 経由の any-to-any 中継。各 Muse の VM 上で実行する）----

_GH_EXIT = {"missing": (P.EXIT_UNREACHABLE, "GH_MISSING"),
            "auth": (P.EXIT_UNAUTHORIZED, "GH_AUTH"),
            "not_found": (P.EXIT_UNREACHABLE, "GH_NOT_FOUND"),
            "rate_limited": (P.EXIT_UNREACHABLE, "GH_RATE_LIMITED"),
            "failed": (P.EXIT_UNREACHABLE, "GH_FAILED")}


def _gh_failure(e: W.GhError) -> CtlFailure:
    exit_code, code = _GH_EXIT.get(e.kind, (P.EXIT_UNREACHABLE, "GH_FAILED"))
    return CtlFailure(exit_code, code, str(e))


def _relay_queue(args, runner: W.GhRunner) -> tuple[W.GhClient, int]:
    try:
        issue_env = W.issue_from_env()
    except ValueError as e:
        raise CtlFailure(P.EXIT_USAGE, "USAGE", f"{W.ENV_ISSUE} が不正です: {e}")
    try:
        client = W.GhClient(args.repo or W.repo_from_env(), runner)
        issue = args.issue or issue_env or client.find_issue(W.RELAY_ISSUE_TITLE)
    except W.GhError as e:
        raise _gh_failure(e)
    if issue is None:
        raise CtlFailure(P.EXIT_UNREACHABLE, "RELAY_QUEUE_NOT_FOUND",
                         f"{client.repo} に中継キューの Issue「{W.RELAY_ISSUE_TITLE}」が"
                         f"ありません（oma の multi-muse が一度も起動していない可能性があります）")
    return client, issue


def run_relay(args, runner: W.GhRunner) -> tuple[int, dict]:
    if args.relay_command is None:
        raise CtlFailure(P.EXIT_USAGE, "USAGE", "relay send / relay result を指定してください")
    if args.relay_command == "result":
        client, issue = _relay_queue(args, runner)
        since = datetime.now(timezone.utc) - timedelta(minutes=RELAY_RESULT_LOOKBACK_MINUTES)
        try:
            result = W.find_result(client.list_comments(issue, W.github_time(since)),
                                   args.relay_id)
        except W.GhError as e:
            raise _gh_failure(e)
        meta = {"relay_id": args.relay_id, "repo": client.repo, "issue": issue}
        if result is None:
            return P.EXIT_WAIT_TIMEOUT, dict(meta, status="no_result", panes={},
                                             wait_timed_out=True)
        return W.relay_exit_code(result), dict(result, **meta, wait_timed_out=False)

    text = _read_text(args)
    if args.to == [args.frm]:
        raise CtlFailure(P.EXIT_USAGE, "USAGE", "自分宛てだけの中継はできません（--from と --to が同じ）")
    from uuid import uuid4
    try:
        req = W.validate_request({"v": W.RELAY_VERSION, "id": str(uuid4()), "from": args.frm,
                                  "to": args.to, "text": text, "wait": args.wait})
    except ValueError as e:
        raise CtlFailure(P.EXIT_USAGE, "USAGE", str(e))
    client, issue = _relay_queue(args, runner)
    try:
        posted = client.post_comment(issue, req.to_comment()) or {}
    except W.GhError as e:
        raise _gh_failure(e)
    meta = {"relay_id": req.id, "repo": client.repo, "issue": issue, "from": req.frm,
            "to": list(req.to), "comment_url": posted.get("html_url")}
    print(f"multimuse-ctl: 中継要求を投稿しました（{req.id}）。結果を待っています…",
          file=sys.stderr)
    posted_at = W.parse_github_time(posted.get("created_at")) or datetime.now(timezone.utc)
    since = W.github_time(posted_at - timedelta(seconds=5))
    deadline = time.monotonic() + req.wait + W.RESULT_GRACE_SECONDS
    while True:
        try:
            result = W.find_result(client.list_comments(issue, since), req.id)
        except W.GhError as e:
            if e.kind in ("missing", "auth"):
                raise _gh_failure(e)
            result = None   # 一時的な失敗は待ち続ける
            print(f"multimuse-ctl: 結果の取得に失敗（再試行）: {e}", file=sys.stderr)
        if result is not None:
            return W.relay_exit_code(result), dict(result, **meta, wait_timed_out=False)
        if time.monotonic() >= deadline:
            return P.EXIT_WAIT_TIMEOUT, dict(meta, status="no_result", panes={},
                                             wait_timed_out=True)
        time.sleep(min(RELAY_POLL_SECONDS, max(deadline - time.monotonic(), 0.0)))


def main(argv: Optional[list[str]] = None, gh_runner: Optional[W.GhRunner] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        code, data = run(argv, gh_runner)
        out = {"ok": True, "exit_code": code, "data": data}
    except CtlFailure as e:
        code = e.exit_code
        out = {"ok": False, "exit_code": code, "error": e.error}
        print(f"multimuse-ctl: {e.error['code']}: {e.error['message']}", file=sys.stderr)
    except KeyboardInterrupt:
        code = P.EXIT_INTERNAL
        out = {"ok": False, "exit_code": code,
               "error": {"code": "INTERRUPTED", "message": "中断しました", "details": {}}}
    except Exception as e:   # 想定外でも標準出力は JSON 1 個
        code = P.EXIT_INTERNAL
        out = {"ok": False, "exit_code": code,
               "error": {"code": "INTERNAL_ERROR", "message": repr(e), "details": {}}}
        print(f"multimuse-ctl: {e!r}", file=sys.stderr)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
