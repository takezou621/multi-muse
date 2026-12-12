"""PaneStateProbeTests.swift の移植（状態マッピング）。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core.state import (PaneState, ProbeSignals, decode_signals,
                                  map_signals)


class PaneStateProbeTests(unittest.TestCase):
    def test_decode_from_json_string(self) -> None:
        json = ('{"stopButton":true,"typingIndicator":false,"loginForm":false,'
                '"approvalDialog":false,"approvalSamples":[],"sendButton":false,'
                '"chatInputPresent":true,"chatInputEmpty":true,'
                '"url":"https://muse.ai/","samples":["stop:停止"]}')
        s = decode_signals(json)
        self.assertIsNotNone(s)
        self.assertTrue(s.stop_button)
        self.assertTrue(s.chat_input_present)
        self.assertEqual(map_signals(s), PaneState.GENERATING)

    def test_decode_garbage_returns_none(self) -> None:
        self.assertIsNone(decode_signals("not json"))
        self.assertIsNone(decode_signals(None))

    def test_logged_out_has_top_priority(self) -> None:
        s = ProbeSignals(login_form=True, approval_dialog=True, stop_button=True,
                         chat_input_present=True, send_button=True)
        self.assertEqual(map_signals(s), PaneState.LOGGED_OUT)

    def test_approval_dialog_beats_generating(self) -> None:
        s = ProbeSignals(approval_dialog=True, stop_button=True)
        self.assertEqual(map_signals(s), PaneState.APPROVAL_WAITING)

    def test_generating_by_stop_button_or_typing_indicator(self) -> None:
        self.assertEqual(map_signals(ProbeSignals(stop_button=True)),
                         PaneState.GENERATING)
        self.assertEqual(map_signals(ProbeSignals(typing_indicator=True)),
                         PaneState.GENERATING)

    def test_idle_requires_input_and_send(self) -> None:
        self.assertEqual(map_signals(ProbeSignals(chat_input_present=True,
                                                  send_button=True)),
                         PaneState.IDLE)
        s = ProbeSignals(chat_input_present=True)
        self.assertEqual(map_signals(s), PaneState.UNKNOWN,
                         "送信ボタンが見えなければ不明（推測しない）")
        s2 = ProbeSignals(send_button=True)
        self.assertEqual(map_signals(s2), PaneState.UNKNOWN)

    def test_empty_signals_are_unknown(self) -> None:
        self.assertEqual(map_signals(ProbeSignals()), PaneState.UNKNOWN)

    def test_japanese_labels(self) -> None:
        self.assertEqual(PaneState.UNKNOWN.japanese, "不明")
        self.assertEqual(PaneState.GENERATING.japanese, "生成中")
        self.assertEqual(PaneState.APPROVAL_WAITING.japanese, "承認待ち")
        self.assertEqual(PaneState.LOGGED_OUT.japanese, "未ログイン")
        self.assertEqual(PaneState.IDLE.japanese, "入力待ち")


if __name__ == "__main__":
    unittest.main()
