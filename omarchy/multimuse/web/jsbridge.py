"""生成済み JS の読込・MANIFEST 照合・host ガード・evaluate → Future（設計 §4）。

- js/ 配下は tools/extract_js.py の生成物（手編集禁止）。
- MANIFEST.json の sha256 と不一致なら JS 不整合として読み込まない。
- inject / confirm_cleared / extract は muse.ai 以外で即失敗する host ガード IIFE で包む
 （Python 側判定との間の TOCTOU を塞ぐ。テスト用の抜け穴は作らない）。
- probe は読み取りだけで全ホストで動かす（未ログイン判定に必要）。
- 1 回の評価は EVALUATE_TIMEOUT_SECONDS で打ち切る。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Optional

EVALUATE_TIMEOUT_SECONDS = 5.0

GUARD_PREFIX = """(() => {
  const __mmHost = location.hostname || '';
  if (__mmHost !== 'muse.ai' && !__mmHost.endsWith('.muse.ai'))
    return JSON.stringify({ ok: false, reason: 'not-muse-host' });
  return (
"""

GUARD_SUFFIX = """
  );
})()"""


class JSBundleError(RuntimeError):
    pass


class JSBundle:
    """生成済み JS の保持者（全ペインで共有）。"""

    def __init__(self, js_dir: Path):
        self.js_dir = js_dir
        self.manifest: dict = {}
        self.sources: dict[str, str] = {}
        self.mismatched: list[str] = []
        self._load()

    # ---- 読込・照合 ----

    def _load(self) -> None:
        try:
            manifest_text = (self.js_dir / "MANIFEST.json").read_text(encoding="utf-8")
            self.manifest = json.loads(manifest_text)
        except (OSError, ValueError):
            # 起動は続け、注入・抽出・プローブを安全側（js-mismatch / unknown）に落とす
            self.manifest = {}
            self.mismatched.append("MANIFEST.json")
            return
        for rel, meta in self.manifest.get("files", {}).items():
            path = self.js_dir / rel
            try:
                content = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                self.mismatched.append(rel)
                continue
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            if digest != meta.get("sha256"):
                self.mismatched.append(rel)
            else:
                self.sources[rel] = content

    @property
    def ok(self) -> bool:
        return not self.mismatched

    def get(self, rel: str) -> str:
        if rel not in self.sources:
            raise JSBundleError(
                f"JS ファイル {rel} が MANIFEST と一致しません（再生成: tools/extract_js.py）")
        return self.sources[rel]

    # ---- host ガード付き組み立て ----

    def guarded(self, rel: str) -> str:
        """muse.ai 以外で即 {ok:false,reason:'not-muse-host'} を返す IIFE で包む。"""
        return GUARD_PREFIX + self.get(rel) + GUARD_SUFFIX

    def build_call(self, rel: str, arg: object) -> str:
        """引数 1 個の関数式（生成物）を host ガード付きで呼び出す式に組み立てる。
        引数は JSON 1 回分だけ埋め込む（設計 §6.2）。"""
        return (GUARD_PREFIX + "(" + self.get(rel) + ")("
                + json.dumps(arg, ensure_ascii=False) + ")" + GUARD_SUFFIX)

    def build_inject(self, text: str) -> str:
        """inject.js のプレースホルダを JSON リテラル 1 回だけ置換する。"""
        source = self.get("inject.js")
        if source.count("__MM_TEXT_JSON__") != 1:
            raise JSBundleError("inject.js のプレースホルダ数が不正です")
        literal = json.dumps(text, ensure_ascii=False)
        return GUARD_PREFIX + source.replace("__MM_TEXT_JSON__", literal, 1) + GUARD_SUFFIX

    # ---- 評価 ----

    @staticmethod
    def evaluate(view, js: str, loop: asyncio.AbstractEventLoop,
                timeout: float = EVALUATE_TIMEOUT_SECONDS) -> asyncio.Future:
        """evaluate_javascript を Future に変える。戻り値は to_string() 済みの文字列か None。"""
        future: asyncio.Future = loop.create_future()
        cancellable = None
        try:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio
            cancellable = Gio.Cancellable()
        except Exception:
            cancellable = None

        def on_done(v, result) -> None:
            if future.done():
                return
            try:
                value = v.evaluate_javascript_finish(result)
                future.set_result(value.to_string() if value is not None else None)
            except Exception as e:
                if not future.cancelled():
                    future.set_result(None)

        def on_timeout() -> bool:
            if not future.done():
                if cancellable is not None:
                    try:
                        cancellable.cancel()
                    except Exception:
                        pass
                if not future.cancelled():
                    future.set_result(None)
            return False

        handle = loop.call_later(timeout, on_timeout)
        future.add_done_callback(lambda f: handle.cancel())
        view.evaluate_javascript(js, -1, None, None, cancellable, on_done)
        return future
