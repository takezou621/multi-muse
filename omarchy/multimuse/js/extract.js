/* GENERATED from Sources/MultiMuseCore/ResponseExtractor.swift (ResponseExtractor.jsSource) — DO NOT EDIT */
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
