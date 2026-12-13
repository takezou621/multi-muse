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
  const normNL = (s) => (s || '').replace(/\r\n?/g, '\n');
  const normalized = normNL(TEXT);
  input.focus();
  let typed = false;
  if (input.isContentEditable) {
    input.focus();
    const sel = window.getSelection();
    if (sel && input.childNodes && input.childNodes.length) { sel.selectAllChildren(input); }
    const ceNorm = (s) => (s || '').normalize('NFKC').replace(/\s+/g, ' ').trim();
    const ceMatches = (el) => {
      const tc = normNL(el.textContent || '');
      const it = normNL(el.innerText || '');
      if (tc.indexOf(normalized) !== -1 || it.indexOf(normalized) !== -1) return true;
      const exp = ceNorm(normalized);
      if (!exp) return false;
      return ceNorm(tc).indexOf(exp) !== -1 || ceNorm(it).indexOf(exp) !== -1;
    };
    if (document.activeElement === input) {
      try { typed = document.execCommand('insertText', false, normalized); } catch (e) {}
    }
    if (!typed || !ceMatches(input)) {
      input.textContent = normalized;
      typed = ceMatches(input);
    }
    input.dispatchEvent(new InputEvent('input', { bubbles: true, data: normalized, inputType: 'insertText' }));
  } else {
    // 実 DOM（2026-12-13 実測）: 空欄時は送信ボタン自体が無く、React の
    // 状態が更新されて初めて現れる。value の直接設定 + 合成 input では
    // 状態が更新されず送信ボタンが現れなかったため、実編集パイプライン
    // （beforeinput/input を伴う execCommand insertText）を第一選択にする。
    const isSingleLineInput = input.tagName.toLowerCase() === 'input';
    const targetValue = isSingleLineInput ? normalized.replace(/\n/g, '') : normalized;
    try {
      if (input.setSelectionRange) {
        input.setSelectionRange(0, (input.value || '').length);
      }
    } catch (e) {}
    // execCommand はフォーカス要素へ作用するため、対象にフォーカスが
    // あるときだけ使う（別要素への誤注入防止）
    if (document.activeElement === input) {
      try { typed = document.execCommand('insertText', false, targetValue); } catch (e) {}
    }
    // 長文・改行で一括 insertText が部分反映/失敗した場合に限り、実編集の
    // まま分割投入を試す（サロゲートペアを割らないようコードポイント単位）。
    if ((!typed || normNL(input.value) !== targetValue) && document.activeElement === input && targetValue.length > 0) {
      try {
        if (input.setSelectionRange) {
          input.setSelectionRange(0, (input.value || '').length);
        }
        document.execCommand('delete', false, null);
        const chars = Array.from(targetValue);
        let allOk = true;
        for (let i = 0; i < chars.length; i += 64) {
          const chunk = chars.slice(i, i + 64).join('');
          if (!document.execCommand('insertText', false, chunk)) { allOk = false; break; }
        }
        typed = allOk && normNL(input.value) === targetValue;
      } catch (e) { typed = false; }
    }
    if (!typed || normNL(input.value) !== targetValue) {
      const prev = input.value;
      try {
        input.dispatchEvent(new InputEvent('beforeinput',
          { bubbles: true, cancelable: true, data: targetValue, inputType: 'insertText' }));
      } catch (e) {}
      const proto = isSingleLineInput ? window.HTMLInputElement.prototype : window.HTMLTextAreaElement.prototype;
      const desc = Object.getOwnPropertyDescriptor(proto, 'value');
      if (desc && desc.set) { desc.set.call(input, targetValue); } else { input.value = targetValue; }
      try {
        const tracker = input._valueTracker;
        if (tracker && typeof tracker.setValue === 'function') {
          tracker.setValue(prev === targetValue ? '' : prev);
        }
      } catch (e) {}
      input.dispatchEvent(new InputEvent('input',
        { bubbles: true, data: targetValue, inputType: 'insertText' }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
    }
    typed = normNL(input.value) === targetValue;
  }
  if (!typed) return JSON.stringify({ ok: false, reason: 'set-value-failed', candidates: inputs.length });
  const labelOf = (el) => {
    let a = '';
    try { a = el.getAttribute('aria-label') || ''; } catch (e) {}
    return ((el.textContent || '') + ' ' + a + ' ' + (el.title || '')).toLowerCase();
  };
  const btns = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]'))
    .filter(vis).filter((b) => !b.disabled && b.getAttribute('aria-disabled') !== 'true');
  // 同一コンポーザ内（DOM コンテナまたは近傍）を優先する。長文で textarea が
  // 縦に伸びたりツールバー行が下へ移っても送信ボタンを見失わず、かつ
  // Attach / Dictate / Stop や会話内・別 form・別入力欄・Send feedback 等を誤クリックしない。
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
  const otherInputs = inputs.filter((el) => el !== input);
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
  let node = input.parentElement;
  for (let i = 0; node && i < 8; i += 1) {
    if (node === document.body || node === document.documentElement) break;
    const tag = (node.tagName || '').toLowerCase();
    const role = (node.getAttribute && node.getAttribute('role') || '').toLowerCase();
    if (tag === 'main' || role === 'main' || tag === 'nav' || tag === 'aside'
        || tag === 'header' || tag === 'footer' || tag === 'dialog' || role === 'dialog') {
      break;
    }
    if (hasForeignContent(node)) break;
    const ns = window.getComputedStyle(node);
    const nr = node.getBoundingClientRect();
    if (ns.display === 'contents' || (nr.width < 1 && nr.height < 1)) {
      node = node.parentElement;
      continue;
    }
    if (nr.height > ir.height + 220 || nr.bottom > ir.bottom + 180 || nr.top < ir.top - 60) {
      break;
    }
    if (nr.height > Math.max(vh * 0.65, ir.height + 180)) break;
    composerBoxes.push(node);
    if (formOf && node === formOf) break;
    node = node.parentElement;
  }
  const composerDepth = (b) => {
    for (let i = 0; i < composerBoxes.length; i += 1) {
      if (composerBoxes[i].contains(b)) return i;
    }
    return -1;
  };
  const near = (b) => {
    const r = b.getBoundingClientRect();
    return r.right >= ir.left - 140 && r.left <= ir.right + 140
      && r.bottom >= ir.top - 40 && r.top <= ir.bottom + 140;
  };
  const distRect = (r, tr) => {
    const dx = r.right < tr.left ? tr.left - r.right : (r.left > tr.right ? r.left - tr.right : 0);
    const dy = r.bottom < tr.top ? tr.top - r.bottom : (r.top > tr.bottom ? r.top - tr.bottom : 0);
    return dx + dy;
  };
  const dist = (b) => distRect(b.getBoundingClientRect(), ir);
  const closerToOtherInput = (b) => {
    if (otherInputs.length === 0) return false;
    const br = b.getBoundingClientRect();
    const di = distRect(br, ir);
    for (const other of otherInputs) {
      if (distRect(br, other.getBoundingClientRect()) <= di) return true;
    }
    return false;
  };
  const rank = (a, b) => {
    const da = composerDepth(a), db = composerDepth(b);
    const ia = da === -1 ? 999 : da;
    const ib = db === -1 ? 999 : db;
    if (ia !== ib) return ia - ib;
    return dist(a) - dist(b);
  };
  const excluded = (l) => /stop|停止|中断|cancel|キャンセル|取り消|attach|添付|dictate|音声|microphone|feedback|フィードバック|re-?send|再送信|送信履歴|送信設定/.test(l);
  const formSafe = !!(formOf && !hasForeignContent(formOf));
  const inComposer = (b) => !inDifferentRegion(b) && !inForeignArea(b)
    && (composerDepth(b) !== -1 || (near(b) && !closerToOtherInput(b)));
  const named = btns.filter((b) => {
    const l = labelOf(b);
    return !excluded(l) && /send|送信/.test(l) && inComposer(b);
  }).sort(rank);
  const submit = btns.filter((b) => {
    const l = labelOf(b);
    if (excluded(l) || inDifferentRegion(b) || inForeignArea(b)) return false;
    const sameForm = !!(formSafe && b.closest && b.closest('form') === formOf);
    if (!inComposer(b) && !sameForm) return false;
    // form 内の type=button ツール類を誤クリックしない: 実 submit のみ
    return b.getAttribute('type') === 'submit';
  }).sort(rank);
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
