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
    typed = document.activeElement === input
      && document.execCommand('insertText', false, TEXT);
    if (!typed) {
      input.textContent = TEXT;
      typed = (input.innerText || input.textContent || '').indexOf(TEXT) !== -1;
    }
    input.dispatchEvent(new InputEvent('input', { bubbles: true, data: TEXT, inputType: 'insertText' }));
  } else {
    // 実 DOM（2026-12-13 実測）: 空欄時は送信ボタン自体が無く、React の
    // 状態が更新されて初めて現れる。value の直接設定 + 合成 input では
    // 状態が更新されず送信ボタンが現れなかったため、実編集パイプライン
    // （beforeinput/input を伴う execCommand insertText）を第一選択にする。
    try {
      if (input.setSelectionRange) {
        input.setSelectionRange(0, (input.value || '').length);
      }
    } catch (e) {}
    const normNL = (s) => (s || '').replace(/\r\n?/g, '\n');
    // execCommand はフォーカス要素へ作用するため、対象にフォーカスが
    // あるときだけ使う（別要素への誤注入防止）
    if (document.activeElement === input) {
      try { typed = document.execCommand('insertText', false, TEXT); } catch (e) {}
    }
    if (!typed || normNL(input.value) !== normNL(TEXT)) {
      const proto = input.tagName.toLowerCase() === 'textarea' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const desc = Object.getOwnPropertyDescriptor(proto, 'value');
      if (desc && desc.set) { desc.set.call(input, TEXT); } else { input.value = TEXT; }
      input.dispatchEvent(new InputEvent('input',
        { bubbles: true, data: TEXT, inputType: 'insertText' }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
    }
    typed = normNL(input.value) === normNL(TEXT);
  }
  if (!typed) return JSON.stringify({ ok: false, reason: 'set-value-failed', candidates: inputs.length });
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
  let target = named.length > 0 ? named[0]
    : (submit.length > 0 ? submit[0] : null);
  if (!target) {
    // 送信ボタンは入力状態の反映後に非同期で現れることがある。ここで
    // 合成 Enter を送ると未反映の状態では改行だけが入る恐れがあるため、
    // 送信未実行として返し、呼び出し側が少し待って resubmit する。
    return JSON.stringify({
      ok: true, sendExecuted: false, reason: 'no-send-target',
      inputSelector: input.tagName.toLowerCase() + (input.isContentEditable ? '[contenteditable]' : ''),
      candidates: inputs.length
    });
  }
  target.click();
  return JSON.stringify({
    ok: true, sendExecuted: true, sendMethod: 'button',
    inputSelector: input.tagName.toLowerCase() + (input.isContentEditable ? '[contenteditable]' : ''),
    candidates: inputs.length
  });
})()
