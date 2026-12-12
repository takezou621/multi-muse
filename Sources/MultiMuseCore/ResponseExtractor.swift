import Foundation

/// ペインの直近のアシスタント応答を取り出す結果。
public struct ExtractionResult: Codable, Equatable, Sendable {
    public var ok: Bool
    public var text: String?
    public var selector: String?
    public var reason: String?

    public static func failure(_ reason: String) -> ExtractionResult {
        ExtractionResult(ok: false, text: nil, selector: nil, reason: reason)
    }
}

public enum ResponseExtractor {
    /// JS の JSON をパースし、text を正規化（前後空白のトリム、空行 3 連続以上を 2 つに圧縮）する。
    /// ok は非空テキストの取得にのみ対応する。
    public static func parse(_ json: String) -> ExtractionResult {
        guard let data = json.data(using: .utf8) else { return .failure("decode-failed") }
        guard let raw = try? JSONDecoder().decode(ExtractionResult.self, from: data) else {
            return .failure("parse-failed")
        }
        guard raw.ok, let text = raw.text else {
            return ExtractionResult(ok: false, text: nil, selector: raw.selector, reason: raw.reason ?? "unknown")
        }
        let normalized = normalize(text)
        guard !normalized.isEmpty else { return .failure("empty-text") }
        return ExtractionResult(ok: true, text: normalized, selector: raw.selector, reason: nil)
    }

    /// 改行の正規化。空行 3 連続以上を 2 つに圧縮し、前後の空白を落とす。
    public static func normalize(_ text: String) -> String {
        var lines = text.components(separatedBy: "\n")
        while let last = lines.last, last.trimmingCharacters(in: .whitespaces).isEmpty, lines.count > 1 {
            lines.removeLast()
        }
        var out: [String] = []
        var blanks = 0
        for line in lines {
            let t = line.trimmingCharacters(in: .whitespaces)
            if t.isEmpty {
                blanks += 1
                if blanks <= 2 { out.append("") }
            } else {
                blanks = 0
                out.append(line)
            }
        }
        return out.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// 転送用の引用文を生成する（純粋関数）。
    public static func quotedRelay(text: String, sourceLabel: String, at: Date, formatter: DateFormatter = relayTimeFormatter) -> String {
        let body = text
            .components(separatedBy: "\n")
            .map { line -> String in
                let t = line.trimmingCharacters(in: .whitespaces)
                return t.isEmpty ? ">" : "> " + t
            }
            .joined(separator: "\n")
        return "【転送】\(sourceLabel) の回答（\(formatter.string(from: at)) 時点）:\n\(body)\n（以上、\(sourceLabel) から転送）"
    }

    public static let relayTimeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        f.locale = Locale(identifier: "ja_JP")
        return f
    }()

    /// ペインの WebView に対して evaluateJavaScript するスクリプト。
    /// 複数のセレクタ候補から最内要素のみを残し、文書順で最後の非空要素を返す。
    /// 判定できない場合は ok:false を返す（決して推測で埋めない）。
    public static let jsSource: String = #"""
    (() => {
      const sels = [
        '[data-role="assistant"]', '[data-author="assistant"]', '[data-message-role="assistant"]',
        '[class*="assistant" i]', '.markdown-body', '.prose',
        '[role="listitem"]', '[class*="message" i]', '[class*="msg" i]', '[class*="response" i]', '[class*="reply" i]'
      ];
      const vis = (el) => {
        if (!el || !el.getBoundingClientRect) return false;
        const r = el.getBoundingClientRect();
        if (r.width < 1 || r.height < 1) return false;
        const s = getComputedStyle(el);
        return s.visibility !== 'hidden' && s.display !== 'none';
      };
      const seen = new Set();
      let cands = [];
      for (const s of sels) {
        for (const el of Array.from(document.querySelectorAll(s))) {
          if (!el || seen.has(el)) continue;
          seen.add(el);
          if (!vis(el)) continue;
          cands.push(el);
        }
      }
      if (cands.length === 0) return JSON.stringify({ ok: false, reason: 'no-candidate' });
      cands = cands.filter((a) => !cands.some((b) => b !== a && a.contains(b)));
      if (cands.length === 0) return JSON.stringify({ ok: false, reason: 'only-containers' });
      cands.sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1);
      let target = null;
      for (let i = cands.length - 1; i >= 0; i--) {
        const t = (cands[i].innerText || cands[i].textContent || '').trim();
        if (t.length > 0) { target = cands[i]; break; }
      }
      if (!target) return JSON.stringify({ ok: false, reason: 'empty-text' });
      const text = (target.innerText || target.textContent || '').trim();
      let desc = '';
      try { desc = target.getAttribute('data-role') || target.className || target.tagName.toLowerCase(); } catch (e) { desc = target.tagName.toLowerCase(); }
      return JSON.stringify({ ok: true, text: text, selector: String(desc).slice(0, 80) });
    })()
    """#
}
