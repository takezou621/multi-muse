/* GENERATED from Sources/MultiMuseCore/ChatInjector.swift (ChatInjector.clearDraftFunction) — DO NOT EDIT */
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
  const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };
  inputs.sort((a, b) => {
    const ka = a.tagName.toLowerCase() === 'textarea' || a.isContentEditable ? 1 : 0;
    const kb = b.tagName.toLowerCase() === 'textarea' || b.isContentEditable ? 1 : 0;
    if (ka !== kb) return kb - ka;
    return area(b) - area(a);
  });
  const input = inputs[0];
  if (!input) return JSON.stringify({ ok: false, reason: 'no-input' });
  const norm = (s) => (s || '').normalize('NFKC').replace(/\s+/g, ' ').trim();
  const current = input.isContentEditable ? (input.innerText || '') : (input.value || '');
  if (!norm(needle) || norm(current) !== norm(needle)) {
    return JSON.stringify({ ok: false, reason: 'input-mismatch' });
  }
  input.focus();
  if (input.isContentEditable) {
    const sel = window.getSelection();
    if (sel && input.childNodes && input.childNodes.length) { sel.selectAllChildren(input); }
    let done = false;
    if (document.activeElement === input) {
      try { done = document.execCommand('delete', false, null); } catch (e) {}
    }
    if (!done || norm(input.innerText || '')) {
      input.textContent = '';
      input.dispatchEvent(new InputEvent('input',
        { bubbles: true, data: null, inputType: 'deleteContentBackward' }));
    }
  } else {
    // React 制御入力の内部状態も消すため実編集パイプラインを第一選択にする
    try {
      if (input.setSelectionRange) {
        input.setSelectionRange(0, (input.value || '').length);
      }
    } catch (e) {}
    let done = false;
    if (document.activeElement === input) {
      try { done = document.execCommand('delete', false, null); } catch (e) {}
    }
    if (!done || norm(input.value || '')) {
      const prev = input.value;
      const proto = input.tagName.toLowerCase() === 'textarea'
        ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const desc = Object.getOwnPropertyDescriptor(proto, 'value');
      if (desc && desc.set) { desc.set.call(input, ''); } else { input.value = ''; }
      try {
        const tracker = input._valueTracker;
        if (tracker && typeof tracker.setValue === 'function') {
          tracker.setValue(prev || ' ');
        }
      } catch (e) {}
      input.dispatchEvent(new InputEvent('input',
        { bubbles: true, data: null, inputType: 'deleteContentBackward' }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
    }
  }
  const after = input.isContentEditable ? (input.innerText || '') : (input.value || '');
  return JSON.stringify({ ok: norm(after) === '',
                          reason: norm(after) === '' ? null : 'clear-failed' });
}
