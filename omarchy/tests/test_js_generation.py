"""JS 生成（tools/extract_js.py）と MANIFEST のテスト（設計 §4.1 L0）。

- --check が通ること（Swift 正本と生成物が一致）。
- MANIFEST の sha256 が実ファイルと一致すること。
- inject.js のプレースホルダがちょうど 1 つであること。
- host ガードが inject/confirm/extract を包み、probe は包まないこと。
"""

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

OMARCHY = Path(__file__).resolve().parent.parent
REPO = OMARCHY.parent
sys.path.insert(0, str(OMARCHY))

JS_DIR = OMARCHY / "multimuse" / "js"
TOOL = OMARCHY / "tools" / "extract_js.py"


class ExtractJsTests(unittest.TestCase):
    def test_check_passes(self) -> None:
        result = subprocess.run([sys.executable, str(TOOL), "--check"],
                                capture_output=True, text=True, cwd=str(REPO))
        self.assertEqual(result.returncode, 0,
                         f"extract_js --check が失敗: {result.stdout}{result.stderr}")

    def test_manifest_matches_files(self) -> None:
        manifest = json.loads((JS_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
        files = manifest.get("files", {})
        self.assertGreaterEqual(len(files), 19)
        for rel, meta in files.items():
            content = (JS_DIR / rel).read_text(encoding="utf-8")
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            self.assertEqual(digest, meta["sha256"], f"{rel} が MANIFEST と不一致")
            self.assertIn("GENERATED", content.split("\n")[0],
                          f"{rel} に GENERATED ヘッダがない")

    def test_inject_has_single_placeholder(self) -> None:
        source = (JS_DIR / "inject.js").read_text(encoding="utf-8")
        self.assertEqual(source.count("__MM_TEXT_JSON__"), 1)

    def test_guard_wraps_payloads(self) -> None:
        from multimuse.web.jsbridge import JSBundle
        bundle = JSBundle(JS_DIR)
        self.assertTrue(bundle.ok, f"mismatch: {bundle.mismatched}")
        guarded_inject = bundle.build_inject("テスト")
        self.assertIn("'not-muse-host'", guarded_inject)
        self.assertIn('"テスト"', guarded_inject)
        self.assertTrue(guarded_inject.startswith("(() => {"))
        self.assertTrue(guarded_inject.rstrip().endswith("})()"))
        guarded_extract = bundle.guarded("extract.js")
        self.assertIn("'not-muse-host'", guarded_extract)
        guarded_confirm = bundle.guarded("confirm_cleared.js")
        self.assertIn("'not-muse-host'", guarded_confirm)
        for rel in ("diagnose.js", "clear_draft.js"):
            self.assertIn("'not-muse-host'", bundle.guarded(rel)
                          if rel == "diagnose.js" else bundle.build_call(rel, "x"))
        # probe は全ホストで動く（未ログイン判定に必要）: ガードを付けない
        probe = bundle.get("probe.js")
        self.assertNotIn("not-muse-host", probe)

    def test_inject_uses_real_editing_pipeline(self) -> None:
        # 実 DOM では value 直接設定 + 合成 input で React 状態が更新されず
        # 送信ボタンが現れなかった（2026-12-13）。execCommand 経路を固定する。
        source = (JS_DIR / "inject.js").read_text(encoding="utf-8")
        self.assertIn("execCommand('insertText'", source)
        self.assertIn("no-send-target", source)
        self.assertNotIn("KeyboardEvent('keydown'", source)

    def test_build_call_wraps_function_expression(self) -> None:
        """引数 1 個の関数式（delivery_probe / resubmit）は host ガード付きで
        JSON 1 回分の引数で呼び出される（設計 §6.2）。"""
        from multimuse.web.jsbridge import JSBundle
        bundle = JSBundle(JS_DIR)
        self.assertTrue(bundle.ok, f"mismatch: {bundle.mismatched}")
        call = bundle.build_call("delivery_probe.js", "needle テキスト")
        self.assertIn("'not-muse-host'", call)
        self.assertIn('"needle テキスト"', call)
        self.assertEqual(call.count('"needle テキスト"'), 1, "引数は 1 回だけ埋め込まれる")
        self.assertTrue(call.startswith("(() => {"))
        self.assertTrue(call.rstrip().endswith("})()"))
        for rel in ("delivery_probe.js", "resubmit.js", "clear_draft.js"):
            source = bundle.get(rel)
            payload = source.split("\n", 1)[1]   # GENERATED ヘッダを除いた本体
            self.assertTrue(payload.lstrip().startswith("(needle) =>"),
                            f"{rel} は引数 1 個の関数式で始まること")
        button_only_call = bundle.build_call(
            "resubmit.js", {"needle": "長文テスト", "buttonOnly": True})
        self.assertIn("'not-muse-host'", button_only_call)
        self.assertIn('"buttonOnly": true', button_only_call)
        self.assertIn('"長文テスト"', button_only_call)


class StaticHygieneTests(unittest.TestCase):
    """設計 §3.1: session.py 以外で DataManager / WebContext を作らない。"""

    def test_webcontext_only_in_session(self) -> None:
        offenders = []
        for path in (OMARCHY / "multimuse").rglob("*.py"):
            if path.name == "session.py":
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            if ("WebsiteDataManager(" in text or "WebContext(" in text
                    or "WebContext.get_default" in text
                    or "WebKit2.WebView(web_context" in text):
                offenders.append(str(path.relative_to(OMARCHY)))
        self.assertEqual(offenders, [], f"Context 生成箇所: {offenders}")

    def test_no_shell_injection_in_opener(self) -> None:
        """外部リンクは xdg-open を引数配列で開く（シェルを通さない）。"""
        text = (OMARCHY / "multimuse/web/popups.py").read_text(encoding="utf-8")
        self.assertNotIn("shell=True", text)
        self.assertNotIn("os.system", text)


if __name__ == "__main__":
    unittest.main()
