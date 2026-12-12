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
    /// 1. 一致をアシスタント固有セレクタ（強）と汎用セレクタ（弱）の階層に分け、
    ///    強が使えなければ弱に落ちる（後方の汎用一致が応答を上書きしないため）。
    /// 2. 階層内で最外の一致（= メッセージ単位）を文書順の最後から見て、最新の
    ///    メッセージをスコープにする（古いメッセージの高優先度要素が勝たないため）。
    /// 3. スコープ内に本文セレクタ（.markdown-body / .prose）があればその最後を採る
    ///    （名前ラベル等の同居要素やタイムスタンプ込みのラッパーを避けるため）。
    ///    なければ祖先を落としたうえでセレクタ優先度で解決する。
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
      const textOf = (el) => (el.innerText || el.textContent || '').trim();
      const lastWithText = (els) => {
        for (let i = els.length - 1; i >= 0; i--) {
          if (textOf(els[i]).length > 0) return els[i];
        }
        return null;
      };
      const innermost = (ms) => ms.filter((a) => !ms.some((b) => b !== a && a.el.contains(b.el)));
      const outermost = (ms) => ms.filter((a) => !ms.some((b) => b !== a && b.el.contains(a.el)));
      const STRONG = 6; // sels[0..5] はアシスタント固有、以降は汎用
      const BODY_SEL = '.markdown-body, .prose';
      const isBody = (el) => { try { return el.matches(BODY_SEL); } catch (e) { return false; } };
      const resolveInScope = (scope, tier) => {
        const inside = tier.filter((m) => scope.contains(m.el));
        const body = lastWithText(outermost(inside.filter((m) => isBody(m.el))).map((m) => m.el));
        if (body) return body;
        const inner = innermost(inside);
        const prios = Array.from(new Set(inner.map((m) => m.prio))).sort((x, y) => x - y);
        for (const prio of prios) {
          const t = lastWithText(inner.filter((m) => m.prio === prio).map((m) => m.el));
          if (t) return t;
        }
        return null;
      };
      const resolveTier = (tier) => {
        const units = outermost(tier);
        for (let i = units.length - 1; i >= 0; i--) {
          const t = resolveInScope(units[i].el, tier);
          if (t) return t;
        }
        return null;
      };
      // 応答本文になり得ない要素。優先度の早い緩いセレクタ
      //（[class*="assistant" i] 等）がラベル・見出し・ボタンを拾って、後続の
      // .markdown-body 等より先に確定してしまう誤抽出を防ぐ。
      const NON_RESPONSE_RE = /^(button|a|input|select|textarea|option|label|img|svg|video|audio|iframe|nav|header|footer)$/i;
      const seen = new Set();
      let hadCandidates = false;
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
      // 文書順に並べる（セレクタごとの収集順は文書順ではない）。
      matches.sort((a, b) => (a.el.compareDocumentPosition(b.el) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1);
      const tiers = [matches.filter((m) => m.prio < STRONG), matches.filter((m) => m.prio >= STRONG)];
      for (const tier of tiers) {
        const target = resolveTier(tier);
        if (target) {
          let desc = '';
          try { desc = target.getAttribute('data-role') || target.className || target.tagName.toLowerCase(); } catch (e) { desc = target.tagName.toLowerCase(); }
          return JSON.stringify({ ok: true, text: textOf(target), selector: String(desc).slice(0, 80) });
        }
      }
      return JSON.stringify({ ok: false, reason: hadCandidates ? 'empty-text' : 'no-candidate' });
    })()
    """#
}
