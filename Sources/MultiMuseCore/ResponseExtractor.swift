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
    /// 全セレクタ候補の一致を集め、要素間の包含で祖先（ラッパー）を落とした上で、
    /// セレクタ優先度（インデックスが小さいほど高優先度）が最も高い一致群を採用し、
    /// その中で文書順の最後（実質、最新の応答）を使う。
    /// 文書順で全体から最後を取ると低優先度の後続要素が高優先度の応答を上書きし、
    /// 優先度だけを先に解決するとラッパーが内側の応答を抱え込むため、この順序にする。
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
      const pick = (cands) => {
        cands = cands.filter((a) => !cands.some((b) => b !== a && a.contains(b)));
        for (let i = cands.length - 1; i >= 0; i--) {
          const t = (cands[i].innerText || cands[i].textContent || '').trim();
          if (t.length > 0) return cands[i];
        }
        return null;
      };
      // 応答本文になり得ない要素。優先度の早い緩いセレクタ
      //（[class*="assistant" i] 等）がラベル・見出し・ボタンを拾って、後続の
      // .markdown-body 等より先に確定してしまう誤抽出を防ぐ。
      const NON_RESPONSE_RE = /^(button|a|input|select|textarea|option|label|img|svg|video|audio|iframe|nav|header|footer)$/i;
      const seen = new Set();
      let hadCandidates = false;
      // まず全セレクタの一致を集め、要素間の包含で祖先を落としてから（スレッド
      // ラッパーが応答本文を丸ごと抱え込むのを防ぐ）、優先度を解決する。
      const matches = [];
      sels.forEach((s, prio) => {
        for (const el of Array.from(document.querySelectorAll(s))) {
          if (!el || seen.has(el)) continue;
          seen.add(el);
          if (!vis(el)) continue;
          if (NON_RESPONSE_RE.test(el.tagName || '')) continue;
          try { if (el.closest('button, label')) continue; } catch (e2) {}
          matches.push({ el: el, prio: prio });
        }
      });
      hadCandidates = matches.length > 0;
      const innermost = matches.filter((a) => !matches.some((b) => b !== a && a.el.contains(b.el)));
      const prios = Array.from(new Set(innermost.map((m) => m.prio))).sort((x, y) => x - y);
      for (const prio of prios) {
        const target = pick(innermost.filter((m) => m.prio === prio).map((m) => m.el));
        if (target) {
          const text = (target.innerText || target.textContent || '').trim();
          let desc = '';
          try { desc = target.getAttribute('data-role') || target.className || target.tagName.toLowerCase(); } catch (e) { desc = target.tagName.toLowerCase(); }
          return JSON.stringify({ ok: true, text: text, selector: String(desc).slice(0, 80) });
        }
      }
      return JSON.stringify({ ok: false, reason: hadCandidates ? 'empty-text' : 'no-candidate' });
    })()
    """#
}
