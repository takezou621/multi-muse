/* GENERATED from Sources/MultiMuseCore/ChatInjector.swift (ChatInjector.resubmitFunction) — DO NOT EDIT */
(needle) => {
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
  const inputs = Array.from(document.querySelectorAll('textarea, [contenteditable="true"], [contenteditable=""], input[type="text"], input[type="search"]'))
    .filter(vis).filter(editable);
  if (inputs.length === 0) return JSON.stringify({ ok: false, reason: 'no-input' });
  const SKIP = ' \t\n\r\f\v                 　​‌‍‎‏﻿>*_`#~|-';
  const fp = (s) => {
    const norm = (s || '').normalize('NFKC').toLowerCase();
    let out = '';
    for (const ch of norm) { if (SKIP.indexOf(ch) === -1) out += ch; }
    return out;
  };
  const fullFp = fp(needle);
  const key = fullFp.slice(0, 48);
  const input = inputs[0];
  const v = input.isContentEditable ? (input.innerText || '') : (input.value || '');
  if (!fullFp.length || fp(v).indexOf(key) === -1) {
    // ユーザーが書き換えたか既に送信済み。何もしない。
    return JSON.stringify({ ok: false, reason: 'input-mismatch' });
  }
  const labelOf = (el) => {
    let a = '';
    try { a = el.getAttribute('aria-label') || ''; } catch (e) {}
    return ((el.textContent || '') + ' ' + a + ' ' + (el.title || '')).toLowerCase();
  };
  const btns = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]'))
    .filter(vis).filter((b) => !b.disabled);
  const named = btns.filter((b) => {
    const l = labelOf(b);
    if (/stop|停止|中断|cancel|キャンセル|取り消/.test(l)) return false;
    return /send|送信/.test(l);
  });
  const formOf = input.closest ? input.closest('form') : null;
  const submit = btns.filter((b) => {
    const l = labelOf(b);
    if (/stop|停止|中断|cancel|キャンセル|取り消/.test(l)) return false;
    if (b.getAttribute('type') === 'submit') return true;
    if (b.form && input.form && b.form === input.form) return true;
    if (formOf && b.closest && b.closest('form') === formOf) return true;
    return false;
  });
  const target = named.length > 0 ? named[0] : (submit.length > 0 ? submit[0] : null);
  if (target) {
    target.click();
    return JSON.stringify({ ok: true, sendMethod: 'button' });
  }
  const opts = { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true, composed: true };
  input.dispatchEvent(new KeyboardEvent('keydown', opts));
  input.dispatchEvent(new KeyboardEvent('keypress', opts));
  input.dispatchEvent(new KeyboardEvent('keyup', opts));
  return JSON.stringify({ ok: true, sendMethod: 'enter' });
}
