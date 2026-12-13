"""制御 API の Unix ソケットサーバ（gi 非依存・アプリと同じ asyncio ループで動く）。

認証は三層:
1. ディレクトリ 0700・ソケット/トークン 0600（他ユーザーはパスに到達できない）
2. 接続相手の UID がアプリと同じか（Linux: SO_PEERCRED / macOS: LOCAL_PEERCRED）
3. 起動ごとに作り直す 256 bit トークンの一致（全 op。無認証の op は作らない）
ネットワークポートは一切開かない（LAN から叩ける経路を持たない）。

多重起動と異常終了の残骸: control.lock を flock し、取れたときだけ残存ソケットを
消して bind する（取れなければ別インスタンスが稼働中なので何も消さない）。
"""

from __future__ import annotations

import asyncio
import fcntl
import hmac
import json
import os
import secrets
import socket
import stat
import struct
import sys
import traceback
from typing import Callable, Optional

from ..crash_reports import _write_private
from ..paths import ControlPaths, ensure_control_dir
from . import protocol as P
from .protocol import ControlError, ErrorCode

MAX_CONNECTIONS = 32
IDLE_READ_TIMEOUT_SECONDS = 15.0

# macOS の LOCAL_PEERCRED（sys/un.h: SOL_LOCAL=0, LOCAL_PEERCRED=1）。
# struct xucred { u_int cr_version; uid_t cr_uid; short cr_ngroups; gid_t cr_groups[16]; }
_SOL_LOCAL = 0
_LOCAL_PEERCRED = 1
_XUCRED_SIZE = 76


def peer_uid(sock: socket.socket) -> int:
    """接続相手の実効 UID（取れなければ OSError）。"""
    if sock is None:
        raise OSError("接続のソケットを取得できません")
    if hasattr(socket, "SO_PEERCRED"):
        # struct ucred { pid_t pid; uid_t uid; gid_t gid; }（uid/gid は符号なし）
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
        _pid, uid, _gid = struct.unpack("iII", raw)
        return uid
    if sys.platform == "darwin":
        raw = sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERCRED, _XUCRED_SIZE)
        _version, uid = struct.unpack_from("=II", raw)
        return uid
    raise OSError("この OS では接続相手の UID を確認できません")


class ControlServer:
    def __init__(self, paths: ControlPaths, service,
                 peer_uid_fn: Callable[[socket.socket], int] = peer_uid):
        self.paths = paths
        self.service = service
        self._peer_uid = peer_uid_fn
        self._server: Optional[asyncio.AbstractServer] = None
        self._lock_fd: Optional[int] = None
        self._token: Optional[str] = None
        self._owned: list = []   # このインスタンスが作った（stop で消してよい）ファイル
        self._connections = 0
        self._stopped = False

    async def start(self) -> bool:
        """起動できたら True。別インスタンスが稼働中なら何も消さずに False。"""
        if self._stopped:   # 起動より先にアプリが終了した: 何も作らない
            return False
        ensure_control_dir(self.paths)
        fd = os.open(self.paths.lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)   # 既存のロックファイルのモードも揃える（O_CREAT は新規時だけ）
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            print(f"control: 別のインスタンスが制御ソケットを使用中のため起動しません: "
                  f"{self.paths.socket}", file=sys.stderr)
            return False
        except BaseException:
            os.close(fd)
            raise
        self._lock_fd = fd
        try:
            self._remove_stale_socket()
            self._token = secrets.token_urlsafe(32)
            _write_private(self.paths.token, self._token)
            self._owned.append(self.paths.token)
            self._server = await asyncio.start_unix_server(
                self._handle, path=str(self.paths.socket), limit=P.MAX_LINE_BYTES + 1)
            self._owned.append(self.paths.socket)
            os.chmod(self.paths.socket, 0o600)
        except BaseException:
            self.stop()
            raise
        if self._stopped:   # 起動の途中でアプリが終了した: 作ったものを片付ける
            self._stopped = False
            self.stop()
            return False
        print(f"control: 制御ソケットを開きました: {self.paths.socket}", file=sys.stderr)
        return True

    def _remove_stale_socket(self) -> None:
        try:
            st = os.lstat(self.paths.socket)
        except FileNotFoundError:
            return
        if not stat.S_ISSOCK(st.st_mode):
            raise OSError(f"制御ソケットの位置にソケット以外があります: {self.paths.socket}")
        # flock を保持しているので、これは前回の異常終了の残骸
        os.unlink(self.paths.socket)

    def stop(self) -> None:
        """冪等。ソケットとトークンを消し、ロックを解放する。"""
        self._stopped = True
        if self._server is not None:
            self._server.close()
            self._server = None
        while self._owned:
            path = self._owned.pop()
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            except OSError as e:
                print(f"control: {path} を削除できません: {e}", file=sys.stderr)
        if self._lock_fd is not None:
            os.close(self._lock_fd)   # flock も解放される
            self._lock_fd = None
        self._token = None

    # ---- 接続処理 ----

    async def _handle(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        self._connections += 1
        try:
            if self._connections > MAX_CONNECTIONS:
                await self._reply(writer, None, ControlError(
                    ErrorCode.BAD_REQUEST, "同時接続数の上限を超えました"))
                return
            sock = writer.get_extra_info("socket")
            try:
                uid = self._peer_uid(sock)
            except OSError:
                uid = None
            if uid != os.getuid():
                # 有効なトークンを持っていても別ユーザーは拒否する
                await self._reply(writer, None, ControlError(
                    ErrorCode.UNAUTHORIZED, "接続元のユーザーがアプリと一致しません"))
                return
            while True:
                try:
                    line = await asyncio.wait_for(reader.readline(), IDLE_READ_TIMEOUT_SECONDS)
                except (asyncio.LimitOverrunError, ValueError):
                    await self._reply(writer, None, ControlError(
                        ErrorCode.BAD_REQUEST,
                        f"要求が大きすぎます（上限 {P.MAX_LINE_BYTES} バイト）"))
                    return
                except asyncio.TimeoutError:
                    return
                if not line:
                    return
                req_id, outcome = await self._dispatch(line)
                await self._reply(writer, req_id, outcome)
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            self._connections -= 1
            try:
                writer.close()
            except Exception:
                pass

    async def _dispatch(self, line: bytes):
        req_id = None
        try:
            try:
                req = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise ControlError(ErrorCode.BAD_REQUEST, "JSON として解釈できません")
            if not isinstance(req, dict):
                raise ControlError(ErrorCode.BAD_REQUEST, "要求は JSON オブジェクトです")
            req_id = req.get("id") if isinstance(req.get("id"), (str, int)) else None
            token = req.get("token")
            expected = self._token
            if (not isinstance(token, str) or expected is None
                    or not hmac.compare_digest(token.encode("utf-8"), expected.encode("ascii"))):
                raise ControlError(ErrorCode.UNAUTHORIZED, "トークンがない・または一致しません")
            if req.get("v") != P.PROTOCOL_VERSION:
                raise ControlError(ErrorCode.BAD_REQUEST,
                                   f"プロトコル版が違います（v={P.PROTOCOL_VERSION} のみ対応）")
            params = req.get("params", {})
            if not isinstance(params, dict):
                raise ControlError(ErrorCode.BAD_REQUEST, "params はオブジェクトです")
            return req_id, await self.service.handle(str(req.get("op")), params)
        except ControlError as e:
            return req_id, e
        except Exception as e:
            print("control: 要求の処理で例外:\n" + traceback.format_exc(), file=sys.stderr)
            return req_id, ControlError(ErrorCode.INTERNAL_ERROR, f"内部エラー: {e!r}")

    @staticmethod
    async def _reply(writer: asyncio.StreamWriter, req_id, outcome) -> None:
        body = {"v": P.PROTOCOL_VERSION, "id": req_id}
        if isinstance(outcome, ControlError):
            body.update(ok=False, error=outcome.to_dict())
        else:
            body.update(ok=True, data=outcome)
        writer.write(json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n")
        await writer.drain()
