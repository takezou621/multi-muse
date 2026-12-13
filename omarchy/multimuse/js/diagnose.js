/* GENERATED from Sources/MultiMuseCore/ChatInjector.swift (ChatInjector.diagnoseJS) — DO NOT EDIT */
(() => {
  const vis = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const s = window.getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none';
  };
  const rect = (el) => {
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.x), y: Math.round(r.y),
             w: Math.round(r.width), h: Math.round(r.height) };
  };
  const attr = (el, name) => {
    try { const v = el.getAttribute(name); return v == null ? null : String(v).slice(0, 80); }
    catch (e) { return null; }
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
  const inputs = Array.from(document.querySelectorAll('textarea, [contenteditable="true"], [contenteditable=""], input[type="text"], input[type="search"]'))
    .filter(vis);
  const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };
  const sorted = inputs.filter(editable).slice().sort((a, b) => {
    const ka = a.tagName.toLowerCase() === 'textarea' || a.isContentEditable ? 1 : 0;
    const kb = b.tagName.toLowerCase() === 'textarea' || b.isContentEditable ? 1 : 0;
    if (ka !== kb) return kb - ka;
    return area(b) - area(a);
  });
  const input = sorted[0] || null;
  const inputInfo = inputs.map((el) => ({
    tag: el.tagName.toLowerCase(),
    type: attr(el, 'type'),
    contentEditable: !!el.isContentEditable,
    role: attr(el, 'role'),
    ariaLabel: attr(el, 'aria-label'),
    placeholder: attr(el, 'placeholder'),
    dataTestId: attr(el, 'data-testid'),
    disabled: !!el.disabled,
    readOnly: !!el.readOnly,
    valueLength: el.isContentEditable
      ? (el.innerText || '').trim().length : (el.value || '').length,
    childCount: el.childNodes ? el.childNodes.length : null,
    rect: rect(el),
    selected: el === input,
  }));
  let ancestors = [];
  let buttons = [];
  if (input) {
    let node = input.parentElement;
    for (let i = 0; node && i < 6; i += 1) {
      ancestors.push({
        tag: node.tagName.toLowerCase(),
        role: attr(node, 'role'),
        dataTestId: attr(node, 'data-testid'),
        className: typeof node.className === 'string'
          ? node.className.slice(0, 120) : null,
      });
      node = node.parentElement;
    }
    const ir = input.getBoundingClientRect();
    const formOf = input.closest ? input.closest('form') : null;
    const inDifferentRegion = (b) => {
      const regions = ['[role="dialog"]', 'dialog', 'header', 'nav', 'aside', 'footer'];
      for (const sel of regions) {
        let ib = null, bb = null;
        try { ib = input.closest ? input.closest(sel) : null; } catch (e) {}
        try { bb = b.closest ? b.closest(sel) : null; } catch (e) {}
        if (ib !== bb) return true;
      }
      return false;
    };
    const MSG_SEL = '[data-role="assistant"], [data-role="user"], [data-author="assistant"], [data-author="user"], [data-message-role="assistant"], [data-message-role="user"], .markdown-body, .user-message';
    const otherInputs = sorted.filter((el) => el !== input);
    const inForeignArea = (b) => {
      if (b.closest) {
        let msg = null;
        try { msg = b.closest(MSG_SEL); } catch (e) {}
        if (msg && !msg.contains(input)) return true;
        let bf = null;
        try { bf = b.closest('form'); } catch (e) {}
        if (bf && bf !== formOf) return true;
      }
      for (const other of otherInputs) {
        let anc = other.parentElement;
        for (let i = 0; anc && i < 6; i += 1) {
          if (anc === document.body || anc === document.documentElement || anc.contains(input)) break;
          if (anc.contains(b)) return true;
          anc = anc.parentElement;
        }
      }
      return false;
    };
    const vh = window.innerHeight || 800;
    const hasForeignContent = (anc) => {
      for (const other of otherInputs) {
        if (anc.contains(other)) return true;
      }
      if (anc.querySelectorAll) {
        const bad = anc.querySelectorAll(MSG_SEL + ', header, nav, aside, footer');
        for (const el of bad) {
          if (!el.contains(input)) return true;
        }
      }
      return false;
    };
    const composerBoxes = [];
    let cur = input.parentElement;
    for (let i = 0; cur && i < 8; i += 1) {
      if (cur === document.body || cur === document.documentElement) break;
      const tag = (cur.tagName || '').toLowerCase();
      const role = (cur.getAttribute && cur.getAttribute('role') || '').toLowerCase();
      if (tag === 'main' || role === 'main' || tag === 'nav' || tag === 'aside'
          || tag === 'header' || tag === 'footer' || tag === 'dialog' || role === 'dialog') {
        break;
      }
      if (hasForeignContent(cur)) break;
      const ns = window.getComputedStyle(cur);
      const nr = cur.getBoundingClientRect();
      if (ns.display === 'contents' || (nr.width < 1 && nr.height < 1)) {
        cur = cur.parentElement;
        continue;
      }
      if (nr.height > ir.height + 220 || nr.bottom > ir.bottom + 180 || nr.top < ir.top - 60) {
        break;
      }
      if (nr.height > Math.max(vh * 0.65, ir.height + 180)) break;
      composerBoxes.push(cur);
      if (formOf && cur === formOf) break;
      cur = cur.parentElement;
    }
    const inComposerBox = (b) => composerBoxes.some((box) => box.contains(b));
    const distRect = (r, tr) => {
      const dx = r.right < tr.left ? tr.left - r.right : (r.left > tr.right ? r.left - tr.right : 0);
      const dy = r.bottom < tr.top ? tr.top - r.bottom : (r.top > tr.bottom ? r.top - tr.bottom : 0);
      return dx + dy;
    };
    const closerToOtherInput = (b) => {
      if (otherInputs.length === 0) return false;
      const br = b.getBoundingClientRect();
      const di = distRect(br, ir);
      for (const other of otherInputs) {
        if (distRect(br, other.getBoundingClientRect()) <= di) return true;
      }
      return false;
    };
    buttons = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]'))
      .filter(vis)
      .filter((b) => {
        if (inDifferentRegion(b) || inForeignArea(b)) return false;
        if (inComposerBox(b)) return true;
        if (closerToOtherInput(b)) return false;
        const r = b.getBoundingClientRect();
        return r.right >= ir.left - 140 && r.left <= ir.right + 140
          && r.bottom >= ir.top - 40 && r.top <= ir.bottom + 140;
      })
      .slice(0, 40)
      .map((b) => ({
        tag: b.tagName.toLowerCase(),
        type: attr(b, 'type'),
        role: attr(b, 'role'),
        ariaLabel: attr(b, 'aria-label'),
        title: attr(b, 'title'),
        text: (b.textContent || '').trim().slice(0, 40),
        dataTestId: attr(b, 'data-testid'),
        disabled: !!b.disabled,
        ariaDisabled: attr(b, 'aria-disabled'),
        className: typeof b.className === 'string'
          ? b.className.slice(0, 120) : null,
        rect: rect(b),
        sameForm: !!(formOf && b.closest && b.closest('form') === formOf),
        inComposer: inComposerBox(b),
      }));
  }
  const ae = document.activeElement;
  return JSON.stringify({
    ok: true,
    host: location.hostname || '',
    inputs: inputInfo,
    ancestors: ancestors,
    buttons: buttons,
    activeElement: ae ? ae.tagName.toLowerCase() : null,
    viewport: { w: window.innerWidth, h: window.innerHeight },
  });
})()
