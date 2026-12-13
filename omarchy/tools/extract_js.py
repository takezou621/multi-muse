#!/usr/bin/env python3
"""extract_js.py — Swift（正本）から omarchy/multimuse/js/ へ JS とモック HTML を抽出生成する。

規則（設計 §4.1）:
- probe.js           <- PaneStateProbe.jsSource   （raw 文字列 #\"\"\"...\"\"\"#）
- inject.js          <- ChatInjector.js(text:)    （\\#(literal) を __MM_TEXT_JSON__ に置換。
                                                   他に \\#( があれば失敗）
- confirm_cleared.js <- ChatInjector.confirmClearedJS（raw 文字列）
- extract.js         <- ResponseExtractor.jsSource（raw 文字列）
- fixtures/*.html    <- MockChatHTML の各 static let（通常の \"\"\" 文字列。
                                                   Swift エスケープを解釈し、未知のエスケープや
                                                   \\( 補間があれば失敗）

Swift 複数行文字列のインデント除去規則（閉じデリミタのインデント分を各行の先頭から除く）を
実装する。MANIFEST.json に元ファイル・シンボル・sha256 を記録する。
--check は再生成して差分があれば非 0 で終わる（verify と unittest の両方で実行）。

使い方:
  python3 tools/extract_js.py            # 生成（または更新）
  python3 tools/extract_js.py --check     # 整合検査（差分があれば非 0）
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

GENERATED_HEADER = "/* GENERATED from {source} ({symbol}) — DO NOT EDIT */\n"

# (生成物, 元 Swift ファイル, シンボル, raw 文字列か, モックHTMLか)
TARGETS = [
    ("probe.js", "PaneStateProbe.swift", "PaneStateProbe.jsSource", True, False),
    ("inject.js", "ChatInjector.swift", "ChatInjector.js(text:)", True, False),
    ("confirm_cleared.js", "ChatInjector.swift", "ChatInjector.confirmClearedJS", True, False),
    ("extract.js", "ResponseExtractor.swift", "ResponseExtractor.jsSource", True, False),
    ("fixtures/standard.html", "MockChatHTML.swift", "MockChatHTML.standard", False, True),
    ("fixtures/login_variant.html", "MockChatHTML.swift", "MockChatHTML.loginVariant", False, True),
    ("fixtures/priority_variant.html", "MockChatHTML.swift", "MockChatHTML.priorityVariant", False, True),
    ("fixtures/wrapper_variant.html", "MockChatHTML.swift", "MockChatHTML.wrapperVariant", False, True),
    ("fixtures/nested_label_variant.html", "MockChatHTML.swift", "MockChatHTML.nestedLabelVariant", False, True),
    ("fixtures/latest_message_variant.html", "MockChatHTML.swift", "MockChatHTML.latestMessageVariant", False, True),
    ("fixtures/state_trap_variant.html", "MockChatHTML.swift", "MockChatHTML.stateTrapVariant", False, True),
    ("fixtures/state_approval_variant.html", "MockChatHTML.swift", "MockChatHTML.stateApprovalVariant", False, True),
    ("fixtures/state_generating_variant.html", "MockChatHTML.swift", "MockChatHTML.stateGeneratingVariant", False, True),
    ("delivery_probe.js", "DeliveryProbe.swift", "DeliveryProbe.jsFunction", True, False),
    ("resubmit.js", "ChatInjector.swift", "ChatInjector.resubmitFunction", True, False),
    ("diagnose.js", "ChatInjector.swift", "ChatInjector.diagnoseJS", True, False),
    ("clear_draft.js", "ChatInjector.swift", "ChatInjector.clearDraftFunction", True, False),
    ("fixtures/delivery_variant.html", "MockChatHTML.swift", "MockChatHTML.deliveryVariant", False, True),
    ("fixtures/react_variant.html", "MockChatHTML.swift", "MockChatHTML.reactVariant", False, True),
]

ESCAPES = {"\\": "\\", "n": "\n", "t": "\t", "r": "\r", "0": "\0",
           '"': '"', "'": "'", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}


class ExtractError(Exception):
    pass


def find_repo_root(start: Path) -> Path:
    """omarchy/ から見てリポジトリルート（Sources/MultiMuseCore を含む階層）を探す。"""
    for cand in [start, *start.parents]:
        if (cand / "Sources" / "MultiMuseCore").is_dir() and (cand / "omarchy").is_dir():
            return cand
    raise ExtractError("リポジトリルート（Sources/MultiMuseCore + omarchy）が見つかりません")


def _strip_indent(content_lines: list[str], closing_line: str) -> list[str]:
    """閉じデリミタ行のインデント分を各行の先頭から除く（Swift の規則）。"""
    indent = closing_line[: len(closing_line) - len(closing_line.lstrip())]
    out = []
    for line in content_lines:
        if line.strip() == "":
            out.append("")
            continue
        if not line.startswith(indent):
            raise ExtractError(f"行のインデントが閉じデリミタより浅い: {line!r}")
        out.append(line[len(indent):])
    return out


def _process_escapes(text: str, symbol: str) -> str:
    """通常の Swift 文字列のエスケープを解釈する。未知のエスケープや \\( 補間は失敗。"""
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= len(text):
            raise ExtractError(f"{symbol}: 末尾の孤立したバックスラッシュ")
        nxt = text[i + 1]
        if nxt == "(":
            raise ExtractError(f"{symbol}: 通常文字列内の \\(...) 補間は抽出対象外")
        if nxt == "u":
            m = re.match(r"\\u\{([0-9a-fA-F]{1,8})\}", text[i:])
            if not m:
                raise ExtractError(f"{symbol}: 不正な \\u{{}} エスケープ")
            out.append(chr(int(m.group(1), 16)))
            i += m.end()
            continue
        if nxt not in ESCAPES:
            raise ExtractError(f"{symbol}: 未知のエスケープ \\{nxt}")
        out.append(ESCAPES[nxt])
        i += 2
    return "".join(out)


def _find_symbol_block(source: str, symbol: str) -> tuple[int, int]:
    """シンボルの出現位置と、それに続く最初の複数行文字列のデリミタを探す。"""
    if symbol.endswith("(text:)"):
        # 関数: `static func js(text: String) -> String` を探し、本体中の return #""" を使う
        m = re.search(r"static\s+func\s+js\(text:\s*String\)\s*->\s*String\s*\{", source)
        if not m:
            raise ExtractError(f"関数 js(text:) が見つかりません")
        start = m.end()
        dm = re.search(r'#"""', source[start:])
        if not dm:
            raise ExtractError("js(text:) 内に raw 複数行文字列がありません")
        return start + dm.end(), start + dm.start()
    # let 定義: `static let <name>` までをシンボル名として扱う
    name = symbol.rsplit(".", 1)[-1]
    m = re.search(r"static\s+let\s+" + re.escape(name) + r"\s*:\s*String\s*=", source)
    if not m:
        m = re.search(r"(?:public\s+)?static\s+let\s+" + re.escape(name) + r"\s*=", source)
    if not m:
        raise ExtractError(f"シンボル {symbol} が見つかりません")
    return m.end(), m.start()


def extract_symbol(source_text: str, swift_file: str, symbol: str, raw: bool) -> str:
    """Swift ソースから 1 つの複数行文字列を抽出する。"""
    body_start, decl_start = _find_symbol_block(source_text, symbol)
    # 開きデリミタ（""" または #"""）を特定する
    seg = source_text[decl_start:body_start + 8]
    open_raw = seg.rstrip().endswith('#"""')
    if open_raw != raw:
        raise ExtractError(f"{symbol}: 想定したデリミタ種別（raw={raw}）と不一致")
    # 本文は開きデリミタ行の次の行から
    after = source_text[body_start:]
    first_nl = after.find("\n")
    if first_nl == -1:
        raise ExtractError(f"{symbol}: 開きデリミタの後に改行がありません")
    lines = after[first_nl + 1:].split("\n")
    close_pat = re.compile(r'^(\s*)"""#' if raw else r'^(\s*)"""')
    content_lines = []
    for idx, line in enumerate(lines):
        if close_pat.match(line) and (raw or not line.lstrip().startswith('"""#')):
            return "\n".join(_strip_indent(content_lines, line))
        content_lines.append(line)
        if idx > 100_000:
            raise ExtractError(f"{symbol}: 閉じデリミタが見つかりません")
    raise ExtractError(f"{symbol}: 閉じデリミタが見つかりません")


def generate_all(root: Path) -> dict[str, str]:
    """すべての生成物をメモリ上で作る。戻り値: {相対パス: 内容}"""
    outputs: dict[str, str] = {}
    sources: dict[str, str] = {}
    for rel, swift, symbol, raw, _ in TARGETS:
        swift_path = root / "Sources" / "MultiMuseCore" / swift
        if swift not in sources:
            sources[swift] = swift_path.read_text(encoding="utf-8")
        text = extract_symbol(sources[swift], swift, symbol, raw)
        if rel == "inject.js":
            if not raw:
                raise ExtractError("inject.js は raw 文字列のはず")
            n = text.count("\\#(")
            if n != 1 or "\\#(literal)" not in text:
                raise ExtractError(f"inject.js: \\#(literal) がちょうど 1 つ必要（検出 {n}）")
            text = text.replace("\\#(literal)", "__MM_TEXT_JSON__")
        if not raw:
            text = _process_escapes(text, symbol)
        header = GENERATED_HEADER.format(source=f"Sources/MultiMuseCore/{swift}", symbol=symbol)
        outputs[rel] = header + text + ("\n" if not text.endswith("\n") else "")
    return outputs


def build_manifest(root: Path, outputs: dict[str, str]) -> str:
    files = {}
    for rel, swift, symbol, raw, _ in TARGETS:
        files[rel] = {
            "source": f"Sources/MultiMuseCore/{swift}",
            "symbol": symbol,
            "sha256": hashlib.sha256(outputs[rel].encode("utf-8")).hexdigest(),
        }
    doc = {
        "generator": "omarchy/tools/extract_js.py",
        "note": "GENERATED FILES — regenerate with tools/extract_js.py after editing Swift sources.",
        "files": files,
    }
    return json.dumps(doc, ensure_ascii=False, indent=1) + "\n"


def main(argv: list[str]) -> int:
    check = "--check" in argv
    root = find_repo_root(Path(__file__).resolve().parent)
    js_dir = root / "omarchy" / "multimuse" / "js"
    outputs = generate_all(root)
    manifest = build_manifest(root, outputs)
    outputs["MANIFEST.json"] = manifest

    if check:
        bad = 0
        for rel, content in outputs.items():
            path = js_dir / rel
            try:
                if path.read_text(encoding="utf-8") != content:
                    print(f"CHECK FAIL: {rel} が生成結果と一致しません（再生成してください）")
                    bad += 1
            except FileNotFoundError:
                print(f"CHECK FAIL: {rel} が存在しません")
                bad += 1
        # 余分な生成物（MANIFEST にない *.js / fixtures/*.html）も検出
        for path in sorted(js_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = str(path.relative_to(js_dir))
            if rel not in outputs:
                print(f"CHECK FAIL: MANIFEST にないファイル {rel}")
                bad += 1
        if bad:
            print(f"extract_js --check: {bad} 件の差分")
            return 1
        print(f"extract_js --check: OK ({len(outputs)} files)")
        return 0

    js_dir.mkdir(parents=True, exist_ok=True)
    for rel, content in outputs.items():
        path = js_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    print(f"extract_js: {len(outputs)} files -> {js_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
