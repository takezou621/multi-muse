import Foundation

/// 会話への出現と反応を確かめる delivery probe（設計 §2.2）。
/// needle（送信文）を 1 引数に取る関数式を raw 文字列で持ち、呼び出し式は
/// js(needle:) が組み立てる（extract_js は TARGETS 行だけで抽出できる）。
public enum DeliveryProbe {
    /// 強い階層（ユーザー発言）・弱い階層・アシスタント除外の規則は設計 §2.2 のとおり。
    /// vis() は既存方針どおり共通化せずここに複製する。
    public static let jsFunction: String = #"""
    (needle) => {
      const host = (location.hostname || '').toLowerCase();
      if (!(host === 'muse.ai' || host.endsWith('.muse.ai'))) {
        return JSON.stringify({ ok: false, reason: 'not-muse-host', url: location.href });
      }
      const vis = (el) => {
        if (!el || !el.getBoundingClientRect) return false;
        const r = el.getBoundingClientRect();
        if (r.width < 1 || r.height < 1) return false;
        const s = window.getComputedStyle(el);
        return s.visibility !== 'hidden' && s.display !== 'none';
      };
      const editable = (el) => {
        const tag = (el.tagName || '').toLowerCase();
        if (el.isContentEditable) return true;
        if (tag === 'textarea') return !el.disabled && !el.readOnly;
        if (tag === 'input') {
          const t = el.type || 'text';
          return (t === 'text' || t === 'search' || t === 'email') && !el.disabled && !el.readOnly;
        }
        return false;
      };
      // 入力欄の選択は confirmClearedJS と同じ方法（textarea / contenteditable を優先）
      const inputs = Array.from(document.querySelectorAll('textarea, [contenteditable="true"], [contenteditable=""], input[type="text"], input[type="search"]'))
        .filter(vis).filter(editable);
      const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };
      inputs.sort((a, b) => {
        const ka = a.tagName.toLowerCase() === 'textarea' || a.isContentEditable ? 1 : 0;
        const kb = b.tagName.toLowerCase() === 'textarea' || b.isContentEditable ? 1 : 0;
        if (ka !== kb) return kb - ka;
        return area(b) - area(a);
      });
      // 指紋: NFKC + 小文字化のうえ、空白・ゼロ幅文字・Markdown 記号を除く
      // （blockquote 描画で > が消えても一致させるため）
      const SKIP = ' \t\n\r\f\v                 　​‌‍‎‏﻿>*_`#~|-';
      const fp = (s) => {
        const norm = (s || '').normalize('NFKC').toLowerCase();
        let out = '';
        for (const ch of norm) { if (SKIP.indexOf(ch) === -1) out += ch; }
        return out;
      };
      const fullFp = fp(needle);
      const key = fullFp.slice(0, 48);
      const shortNeedle = fullFp.length > 0 && fullFp.length < 8;
      const containsKey = (text) => {
        if (!fullFp.length) return false;
        const f = fp(text);
        return shortNeedle ? f === fullFp : f.indexOf(key) !== -1;
      };
      const textOf = (el) => (el.innerText || el.textContent || '');
      // アシスタント要素（ResponseExtractor の STRONG セレクタ先頭 6 個）。
      // 配下を除外して、アシスタントによる引用や MOCK_REPLY のエコーを拾わない。
      const ASSISTANT_SELS = [
        '[data-role="assistant"]', '[data-author="assistant"]', '[data-message-role="assistant"]',
        '[class*="assistant" i]', '.markdown-body', '.prose'
      ];
      const seen = new Set();
      const assistantAll = [];
      for (const sel of ASSISTANT_SELS) {
        for (const el of document.querySelectorAll(sel)) {
          if (!el || seen.has(el)) continue;
          seen.add(el);
          assistantAll.push(el);
        }
      }
      const outermost = (els) => els.filter((a) => !els.some((b) => b !== a && b.contains(a)));
      const assistants = outermost(assistantAll).filter(vis);
      assistants.sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1);
      // アシスタント要素そのもの（textContent に送信文のエコーを持つ）も除外する。
      // a !== el にすると、子要素を持たないアシスタント要素が弱い階層の最内要素として
      // 数えられてしまう。
      const inAssistant = (el) => assistants.some((a) => a === el || a.contains(el));
      // 強い階層（ユーザー発言）
      const USER_SELS = [
        '[data-role="user"]', '[data-author="user"]', '[data-message-role="user"]',
        '[data-role="human"]', '[class*="user-message" i]', '[class*="human" i]', '[class*="from-user" i]'
      ];
      const userSeen = new Set();
      const userAll = [];
      for (const sel of USER_SELS) {
        for (const el of document.querySelectorAll(sel)) {
          if (!el || userSeen.has(el)) continue;
          userSeen.add(el);
          if (!vis(el)) continue;
          if (inAssistant(el)) continue;
          userAll.push(el);
        }
      }
      const userOuter = outermost(userAll);
      userOuter.sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1);
      let userMatches = 0;
      for (const el of userOuter) {
        if (containsKey(textOf(el))) userMatches++;
      }
      // composer（入力欄とその祖先）の除外範囲。body / html まで遡ると文書全体が
      // 除外されてしまうため、そこで打ち切る
      const composerRoots = new Set();
      for (const inp of inputs) {
        composerRoots.add(inp);
        let form = null;
        try { form = inp.closest('form'); } catch (e0) { form = null; }
        if (form) composerRoots.add(form);
        let p = inp.parentElement;
        for (let i = 0; i < 3 && p; i++) {
          if (p === document.body || p === document.documentElement) break;
          composerRoots.add(p);
          p = p.parentElement;
        }
      }
      const inComposer = (el) => {
        for (const root of composerRoots) { if (root === el || root.contains(el)) return true; }
        return false;
      };
      const inEditable = (el) => {
        let p = el;
        while (p) { if (p.isContentEditable) return true; p = p.parentElement; }
        return false;
      };
      const inDialog = (el) => { try { return !!el.closest('[role="dialog"]'); } catch (e1) { return false; } };
      const childrenWithKey = (el) => {
        for (const c of el.children) { if (containsKey(textOf(c))) return true; }
        return false;
      };
      // 強い階層で一致したユーザー発言（とその内部）は弱い階層で二重に数えない
      const inUserBlock = (el) => userOuter.some((u) => u === el || u.contains(el));
      // 弱い階層: 最内要素だけを数える。短い needle は誤検知を避けるため数えない
      const looseCandidates = [];
      if (!shortNeedle) {
        for (const el of document.querySelectorAll('div, p, li, span, article, section')) {
          if (!vis(el)) continue;
          if (!containsKey(textOf(el))) continue;
          if (childrenWithKey(el)) continue;
          if (inComposer(el) || inEditable(el) || inDialog(el) || inAssistant(el) || inUserBlock(el)) continue;
          looseCandidates.push(el);
        }
      }
      const looseMatches = looseCandidates.length;
      // 会話の末尾 3 ブロック（仮想スクロールで件数が増えないケースへの保険）
      let lastBlockMatches = false;
      {
        const blocks = userOuter.length > 0 ? userOuter : looseCandidates;
        const tail = blocks.slice(-3);
        for (const el of tail) {
          if (containsKey(textOf(el))) { lastBlockMatches = true; break; }
        }
      }
      // 入力欄の状態（注入できたが未送信の見分けに使う）
      const valueOf = (el) => el.isContentEditable ? (el.innerText || '') : (el.value || '');
      let inputPresent = inputs.length > 0;
      let inputEmpty = true;
      let inputHasNeedle = false;
      if (inputPresent) {
        const v = valueOf(inputs[0]);
        inputEmpty = (v || '').trim().length === 0;
        inputHasNeedle = fullFp.length > 0 && fp(v).indexOf(key) !== -1;
      }
      const assistantCount = assistants.length;
      let lastAssistantSig = '';
      if (assistants.length > 0) {
        const f = fp(textOf(assistants[assistants.length - 1]));
        lastAssistantSig = f.length + ':' + f.slice(0, 24);
      }
      const tier = userMatches > 0 ? 'user' : (looseMatches > 0 ? 'loose' : 'none');
      const describe = (el) => {
        let cls = '';
        try { cls = String(el.className || ''); } catch (e2) { cls = ''; }
        const parts = cls.split(/\s+/).filter(Boolean).join('.');
        return el.tagName.toLowerCase() + (parts ? '.' + parts : '');
      };
      const samples = userOuter.concat(looseCandidates).slice(0, 3).map(describe);
      return JSON.stringify({
        ok: true, url: location.href,
        inputPresent: inputPresent, inputEmpty: inputEmpty, inputHasNeedle: inputHasNeedle,
        userMatches: userMatches, looseMatches: looseMatches, lastBlockMatches: lastBlockMatches,
        userTotal: userOuter.length,
        assistantCount: assistantCount, lastAssistantSig: lastAssistantSig,
        tier: tier, samples: samples
      });
    }
    """#

    /// ペインの WebView に評価させる呼び出し式。
    public static func js(needle: String) -> String {
        "(" + jsFunction + ")(" + ChatInjector.jsonLiteral(needle) + ")"
    }
}

/// delivery probe の戻り値。JS 側は失敗時に全フィールドを返すとは限らないため、
/// 欠けたキーを許容してデコードする。
public struct DeliveryProbeResult: Codable, Sendable, Equatable {
    public var ok: Bool
    public var reason: String?
    public var url: String?
    public var inputPresent: Bool
    public var inputEmpty: Bool
    public var inputHasNeedle: Bool
    public var userMatches: Int
    public var looseMatches: Int
    public var lastBlockMatches: Bool
    /// 強い階層セレクタが捉えた会話のユーザー発言の総数（needle と無関係）。
    /// 検出器が実機の DOM に合っているか（blind 判定）に使う。
    public var userTotal: Int
    public var assistantCount: Int
    public var lastAssistantSig: String?
    public var tier: String?
    public var samples: [String]

    public init(ok: Bool, reason: String? = nil, url: String? = nil,
                inputPresent: Bool = false, inputEmpty: Bool = true, inputHasNeedle: Bool = false,
                userMatches: Int = 0, looseMatches: Int = 0, lastBlockMatches: Bool = false,
                userTotal: Int = 0, assistantCount: Int = 0, lastAssistantSig: String? = nil,
                tier: String? = nil, samples: [String] = []) {
        self.ok = ok
        self.reason = reason
        self.url = url
        self.inputPresent = inputPresent
        self.inputEmpty = inputEmpty
        self.inputHasNeedle = inputHasNeedle
        self.userMatches = userMatches
        self.looseMatches = looseMatches
        self.lastBlockMatches = lastBlockMatches
        self.userTotal = userTotal
        self.assistantCount = assistantCount
        self.lastAssistantSig = lastAssistantSig
        self.tier = tier
        self.samples = samples
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = try c.decode(Bool.self, forKey: .ok)
        reason = try c.decodeIfPresent(String.self, forKey: .reason)
        url = try c.decodeIfPresent(String.self, forKey: .url)
        inputPresent = try c.decodeIfPresent(Bool.self, forKey: .inputPresent) ?? false
        inputEmpty = try c.decodeIfPresent(Bool.self, forKey: .inputEmpty) ?? true
        inputHasNeedle = try c.decodeIfPresent(Bool.self, forKey: .inputHasNeedle) ?? false
        userMatches = try c.decodeIfPresent(Int.self, forKey: .userMatches) ?? 0
        looseMatches = try c.decodeIfPresent(Int.self, forKey: .looseMatches) ?? 0
        lastBlockMatches = try c.decodeIfPresent(Bool.self, forKey: .lastBlockMatches) ?? false
        userTotal = try c.decodeIfPresent(Int.self, forKey: .userTotal) ?? 0
        assistantCount = try c.decodeIfPresent(Int.self, forKey: .assistantCount) ?? 0
        lastAssistantSig = try c.decodeIfPresent(String.self, forKey: .lastAssistantSig)
        tier = try c.decodeIfPresent(String.self, forKey: .tier)
        samples = try c.decodeIfPresent([String].self, forKey: .samples) ?? []
    }

    public static func decode(_ json: String) -> DeliveryProbeResult? {
        guard let data = json.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(DeliveryProbeResult.self, from: data)
    }
}
