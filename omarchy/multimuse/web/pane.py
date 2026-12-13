"""ペインの長寿命オーナー（PaneController.swift の移植）。

- 観測状態（state / idle_since / last_generating_at / pending_generation_complete 等）
- 同一ペインへの注入（ブロードキャスト / ナッジ / 転送）を直列化する asyncio.Lock
- host ガードつき注入フロー（設計 §4.3/§4.4）
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..core import link_policy
from ..core.delivery import DeliveryProbeResult
from ..core.extract import ExtractionResult, parse_extraction
from ..core.nudge import NudgeConfig, NudgeScheduler
from ..core.send_result import ClearCheck, InjectionOutcome, ResubmitOutcome, SendResult
from ..core.state import PaneState, decode_signals, map_signals
from ..core.state import ProbeSignals
from ..panes import HOME_URL, PaneConfig
from .jsbridge import JSBundle, JSBundleError
from .session import PaneSession

CONFIRM_WAIT_SECONDS = 0.7   # macOS 版と同じ「送信後のクリア待ち」
SEND_TARGET_WAIT_SECONDS = 0.4  # 送信ボタン出現待ち（入力反映の非同期レンダリング）
EVALUATE_TIMEOUT_SECONDS = 5.0   # delivery 系の評価タイムアウト（jsbridge と同じ値）


class PaneController:
    def __init__(self, config: PaneConfig, session: PaneSession,
                 bundle: JSBundle, loop: asyncio.AbstractEventLoop):
        self.config = config
        self.session = session
        self.view = session.view
        self.bundle = bundle
        self.loop = loop

        # 観測状態（ラベルバーに反映）
        self.is_loading = False
        self.title = ""
        self.status_message: Optional[str] = None
        self.state: PaneState = PaneState.UNKNOWN
        self.last_activity_at = datetime.now()
        self.last_send_result: Optional[SendResult] = None
        self.is_focused = False
        self.pending_attention = False
        self.auto_relay_enabled = False
        self.nudge_active = False
        self.nudge = NudgeScheduler(config=NudgeConfig(5, 3, 0))
        self.last_generating_at: Optional[datetime] = None
        self.idle_since: Optional[datetime] = None
        self.pending_generation_complete = False
        # 直近に反映した状態プローブの生シグナル（制御 API の status が読む）
        self.last_signals: Optional[ProbeSignals] = None
        self.last_download_path: Optional[Path] = None

        self._inject_lock = asyncio.Lock()
        self._unavailable = False
        # 並行プローブの順序付け（後発の結果を古い結果で上書きしない）
        self._probe_seq = 0
        self.applied_probe_seq = 0

    def next_probe_seq(self) -> int:
        self._probe_seq += 1
        return self._probe_seq

    # ---- ナビゲーション ----

    def reload(self) -> None:
        self.view.reload()
        self.touch()

    def go_home(self) -> None:
        self.load_url(HOME_URL)

    def load_url(self, url: str) -> None:
        self.view.load_uri(url)
        self.touch()

    def load_html(self, html: str, base_uri: str) -> None:
        """テスト・モック用（アプリ本体では使わない）。"""
        self.view.load_html(html, base_uri)

    def touch(self) -> None:
        self.last_activity_at = datetime.now()

    # ---- JS 評価 ----

    async def evaluate_to_string(self, js: str) -> Optional[str]:
        """JS を評価して JSON 文字列を取り出す。失敗・タイムアウト時は None。"""
        if self._unavailable or self.bundle is None:
            return None
        try:
            return await self.bundle.evaluate(self.view, js, self.loop)
        except Exception:
            return None

    async def probe_signals(self) -> Optional[ProbeSignals]:
        """状態プローブ JS を実行して生のシグナルを返す（state は更新しない）。
        JS 不整合で probe.js が使えない場合は None（= 状態不明として扱われる）。"""
        try:
            js = self.bundle.get("probe.js")
        except JSBundleError:
            return None
        json_text = await self.evaluate_to_string(js)
        return decode_signals(json_text)

    async def probe_state(self) -> PaneState:
        """状態プローブを実行し self.state を更新する。判定できなければ UNKNOWN。"""
        signals = await self.probe_signals()
        self.state = PaneState.UNKNOWN if signals is None else map_signals(signals)
        return self.state

    async def probe_delivery(self, needle: str) -> Optional[DeliveryProbeResult]:
        """delivery probe を実行して出現・反応の観測を返す（到達確認ループ用）。
        評価に失敗した場合は None（観測不能として扱う）。JS 不整合（生成物が
        MANIFEST と一致しない）は ok=False reason=js-mismatch を返し、状態機械が
        注入せずに即時の jsMismatch 未達にできるようにする。"""
        try:
            js = self.bundle.build_call("delivery_probe.js", needle)
        except JSBundleError:
            return DeliveryProbeResult(ok=False, reason="js-mismatch")
        return DeliveryProbeResult.parse(await self.evaluate_to_string(js))

    async def resubmit(self, needle: str) -> ResubmitOutcome:
        """入力欄に残った送信文を送り直す（クリックのみ。書き込みはしない）。
        注入と同じ直列化（_inject_lock）に乗せ、キュー内で host 判定を通してから実行する。"""
        async with self._inject_lock:
            if self._unavailable:
                return ResubmitOutcome(ok=False, reason="pane-unavailable")
            try:
                check = await self._muse_page_check()
                if check == link_policy.MusePageCheck.NOT_MUSE:
                    outcome = ResubmitOutcome(ok=False, reason="not-muse-host")
                elif check == link_policy.MusePageCheck.UNKNOWN:
                    outcome = ResubmitOutcome(ok=False, reason="host-unknown")
                else:
                    js = self.bundle.build_call("resubmit.js", needle)
                    outcome = ResubmitOutcome.parse(await self.evaluate_to_string(js))
            except JSBundleError:
                outcome = ResubmitOutcome(ok=False, reason="js-mismatch")
        self.touch()
        return outcome

    async def diagnose(self) -> dict:
        """実 DOM 診断（本文なし）。host ガード付き diagnose.js の結果 dict。"""
        import json as _json
        if self._unavailable:
            return {"ok": False, "reason": "pane-unavailable"}
        check = await self._muse_page_check()
        if check == link_policy.MusePageCheck.NOT_MUSE:
            return {"ok": False, "reason": "not-muse-host"}
        if check == link_policy.MusePageCheck.UNKNOWN:
            return {"ok": False, "reason": "host-unknown"}
        try:
            js = self.bundle.guarded("diagnose.js")
        except JSBundleError:
            return {"ok": False, "reason": "js-mismatch"}
        text = await self.evaluate_to_string(js)
        try:
            data = _json.loads(text) if text else None
        except ValueError:
            data = None
        return data if isinstance(data, dict) else {"ok": False, "reason": "evaluate-failed"}

    async def clear_draft(self, needle: str) -> ResubmitOutcome:
        """入力欄が needle と完全一致するときだけ消す（ユーザーの下書き保護）。"""
        async with self._inject_lock:
            if self._unavailable:
                return ResubmitOutcome(ok=False, reason="pane-unavailable")
            try:
                check = await self._muse_page_check()
                if check == link_policy.MusePageCheck.NOT_MUSE:
                    outcome = ResubmitOutcome(ok=False, reason="not-muse-host")
                elif check == link_policy.MusePageCheck.UNKNOWN:
                    outcome = ResubmitOutcome(ok=False, reason="host-unknown")
                else:
                    js = self.bundle.build_call("clear_draft.js", needle)
                    outcome = ResubmitOutcome.parse(await self.evaluate_to_string(js))
            except JSBundleError:
                outcome = ResubmitOutcome(ok=False, reason="js-mismatch")
        self.touch()
        return outcome

    # ---- 注入 ----

    async def inject_text(self, text: str,
                          require_empty_input: bool = False) -> SendResult:
        """ブロードキャスト / ナッジ / 転送の共通入口。同一ペインへの注入を直列化する。"""
        async with self._inject_lock:
            if self._unavailable:
                return SendResult(ok=False, reason="pane-unavailable")
            try:
                result = await self._perform_inject(text, require_empty_input)
            except JSBundleError:
                # 生成物が MANIFEST と一致しない: 何も注入せず安全側に失敗する
                result = SendResult(ok=False, reason="js-mismatch")
        self.last_send_result = result
        self.touch()
        return result

    async def _perform_inject(self, text: str,
                              require_empty_input: bool) -> SendResult:
        # 0) 使う JS が揃っているか（途中で失敗して半端な注入にならないよう先に確認）
        for rel in ("inject.js", "confirm_cleared.js", "resubmit.js"):
            self.bundle.get(rel)

        # 1) host 判定（Python 側）
        check = await self._muse_page_check()
        if check == link_policy.MusePageCheck.NOT_MUSE:
            return SendResult(ok=False, reason="not-muse-host")
        if check == link_policy.MusePageCheck.UNKNOWN:
            return SendResult(ok=False, reason="host-unknown")

        # 2) 直列化キュー内での下書き再確認（fail-open しない）
        if require_empty_input:
            clear = await self._confirm_cleared()
            if clear is None:
                return SendResult(ok=False, reason="input-unknown")
            if clear.blocked:
                return SendResult(ok=False, reason="input-not-empty")

        # 3) 注入本体（JS 側 host ガードつき）
        js = self.bundle.build_inject(text)
        outcome = InjectionOutcome.parse(await self.evaluate_to_string(js))
        if outcome is None:
            return SendResult(ok=False, reason="evaluate-failed")
        if not outcome.ok:
            return SendResult(ok=False, reason=outcome.reason or "unknown")
        send_method = outcome.send_method
        if outcome.send_executed is not True:
            # 送信ボタンがまだ現れていない（入力反映待ち）。少し待って、
            # needle 照合つき resubmit でクリックする（再注入はしない）。
            try:
                await asyncio.sleep(SEND_TARGET_WAIT_SECONDS)
            except asyncio.CancelledError:
                return SendResult(ok=False, reason="cancelled",
                                  input_selector=outcome.input_selector,
                                  candidates=outcome.candidates or 0)
            if await self._muse_page_check() != link_policy.MusePageCheck.MUSE:
                return SendResult(ok=False, reason="send-not-executed",
                                  input_selector=outcome.input_selector,
                                  candidates=outcome.candidates or 0)
            js = self.bundle.build_call("resubmit.js", text)
            resub = ResubmitOutcome.parse(await self.evaluate_to_string(js))
            if not resub.ok:
                # テキストは書き込み済み。input-mismatch 等を素通しすると
                # delivery が未書き込みと誤認して即時再注入（二重送信）する。
                reason = ("evaluate-failed" if resub.reason == "evaluate-failed"
                          else "send-not-executed")
                return SendResult(ok=False, reason=reason,
                                  input_selector=outcome.input_selector,
                                  candidates=outcome.candidates or 0)
            send_method = resub.send_method

        # 4) チャット UI の非同期クリアを待つ
        try:
            await asyncio.sleep(CONFIRM_WAIT_SECONDS)
        except asyncio.CancelledError:
            return SendResult(ok=False, reason="cancelled")

        # 5) 事後確認: 入力欄がクリアされたか（評価不能時は macOS 版と同じく ok 扱い）
        clear = await self._confirm_cleared()
        if clear is not None and clear.blocked:
            return SendResult(ok=False, reason="send-not-confirmed",
                              send_method=send_method,
                              input_selector=outcome.input_selector,
                              candidates=outcome.candidates or 0)
        return SendResult(ok=True, send_method=send_method,
                          input_selector=outcome.input_selector,
                          candidates=outcome.candidates or 0)

    async def _confirm_cleared(self) -> Optional[ClearCheck]:
        """事後確認 JS（host ガードつき）。ページが muse にいない間は None。"""
        js = self.bundle.guarded("confirm_cleared.js")
        return ClearCheck.parse(await self.evaluate_to_string(js))

    async def _muse_page_check(self) -> link_policy.MusePageCheck:
        """注入先ページが muse.ai か。get_uri が muse なら即 OK、そうでなければ
        ページ側 location で確認する。"""
        try:
            uri = self.view.get_uri() or ""
        except Exception:
            uri = ""
        if link_policy.is_secure_muse_url(uri):
            return link_policy.MusePageCheck.MUSE
        href = await self.evaluate_to_string("location.href")
        return link_policy.classify_muse_page(href)

    # ---- 抽出 ----

    async def extract_latest_response(self) -> ExtractionResult:
        """直近のアシスタント応答を取り出す（ muse.ai 以外では失敗する。推測で埋めない）。"""
        try:
            js = self.bundle.guarded("extract.js")
        except JSBundleError:
            return ExtractionResult.failure("js-mismatch")
        json_text = await self.evaluate_to_string(js)
        if json_text is None:
            return ExtractionResult.failure("evaluate-failed")
        return parse_extraction(json_text)

    # ---- 管理 ----

    def mark_unavailable(self) -> None:
        self._unavailable = True

    @property
    def unavailable(self) -> bool:
        return self._unavailable
