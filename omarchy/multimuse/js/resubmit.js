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
  const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };
  inputs.sort((a, b) => {
    const ka = a.tagName.toLowerCase() === 'textarea' || a.isContentEditable ? 1 : 0;
    const kb = b.tagName.toLowerCase() === 'textarea' || b.isContentEditable ? 1 : 0;
    if (ka !== kb) return kb - ka;
    return area(b) - area(a);
  });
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
    .filter(vis).filter((b) => !b.disabled && b.getAttribute('aria-disabled') !== 'true');
  // 入力欄近傍（コンポーザ内）を優先する。空欄時は送信ボタンが無く
  // Attach / Dictate だけが並ぶ実 DOM（2026-12-13 実測）で誤クリックしない。
  const ir = input.getBoundingClientRect();
  const near = (b) => {
    const r = b.getBoundingClientRect();
    return r.right >= ir.left - 90 && r.left <= ir.right + 90
      && r.bottom >= ir.top - 40 && r.top <= ir.bottom + 40;
  };
  const excluded = (l) => /stop|停止|中断|cancel|キャンセル|取り消|attach|添付|dictate|音声|microphone/.test(l);
  const namedAll = btns.filter((b) => {
    const l = labelOf(b);
    return !excluded(l) && /send|送信/.test(l);
  });
  const named = namedAll.filter(near);
  const formOf = input.closest ? input.closest('form') : null;
  const submit = btns.filter((b) => {
    const l = labelOf(b);
    if (excluded(l)) return false;
    if (!near(b) && !(formOf && b.closest && b.closest('form') === formOf)) return false;
    // form 内の type=button ツール類を誤クリックしない: 実 submit のみ
    return b.getAttribute('type') === 'submit';
  });
  // ページ全体の send 系ボタン（Send feedback 等）へはフォールバックしない
  const target = named.length > 0 ? named[0]
    : (submit.length > 0 ? submit[0] : null);
  if (target) {
    target.click();
    return JSON.stringify({ ok: true, sendMethod: 'button' });
  }
  input.focus();
  const opts = { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true, composed: true };
  input.dispatchEvent(new KeyboardEvent('keydown', opts));
  input.dispatchEvent(new KeyboardEvent('keypress', opts));
  input.dispatchEvent(new KeyboardEvent('keyup', opts));
  return JSON.stringify({ ok: true, sendMethod: 'enter' });
}
