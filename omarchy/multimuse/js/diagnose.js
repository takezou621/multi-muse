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
    buttons = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]'))
      .filter(vis)
      .filter((b) => {
        const r = b.getBoundingClientRect();
        const near = r.right >= ir.left - 90 && r.left <= ir.right + 90
          && r.bottom >= ir.top - 40 && r.top <= ir.bottom + 40;
        return near;   // sameForm は表示のみ（全体 form で本文ラベルを拾わない）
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
