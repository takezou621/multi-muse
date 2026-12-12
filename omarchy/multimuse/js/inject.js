/* GENERATED from Sources/MultiMuseCore/ChatInjector.swift (ChatInjector.js(text:)) — DO NOT EDIT */
(() => {
  const TEXT = __MM_TEXT_JSON__;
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
  const input = inputs[0];
  input.focus();
  let typed = false;
  if (input.isContentEditable) {
    input.focus();
    const sel = window.getSelection();
    if (sel && input.childNodes && input.childNodes.length) { sel.selectAllChildren(input); }
    typed = document.execCommand('insertText', false, TEXT);
    if (!typed) {
      input.textContent = TEXT;
      typed = (input.innerText || input.textContent || '').indexOf(TEXT) !== -1;
    }
    input.dispatchEvent(new InputEvent('input', { bubbles: true, data: TEXT, inputType: 'insertText' }));
  } else {
    const proto = input.tagName.toLowerCase() === 'textarea' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) { desc.set.call(input, TEXT); } else { input.value = TEXT; }
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    typed = input.value === TEXT;
  }
  if (!typed) return JSON.stringify({ ok: false, reason: 'set-value-failed', candidates: inputs.length });
  const labelOf = (el) => {
    let a = '';
    try { a = el.getAttribute('aria-label') || ''; } catch (e) {}
    return ((el.textContent || '') + ' ' + a + ' ' + (el.title || '')).toLowerCase();
  };
  const btns = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]'))
    .filter(vis).filter((b) => !b.disabled);
  // 「送信を停止」等の stop 系ラベルを除外してから送信ボタンを探す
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
  let target = named.length > 0 ? named[0] : (submit.length > 0 ? submit[0] : null);
  let method = 'button';
  if (target) {
    target.click();
  } else {
    method = 'enter';
    const opts = { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true, composed: true };
    input.dispatchEvent(new KeyboardEvent('keydown', opts));
    input.dispatchEvent(new KeyboardEvent('keypress', opts));
    input.dispatchEvent(new KeyboardEvent('keyup', opts));
  }
  return JSON.stringify({
    ok: true, sendExecuted: true, sendMethod: method,
    inputSelector: input.tagName.toLowerCase() + (input.isContentEditable ? '[contenteditable]' : ''),
    candidates: inputs.length
  });
})()
