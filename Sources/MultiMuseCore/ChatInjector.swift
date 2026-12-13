import Foundation

/// チャット入力欄へのテキスト注入 + 送信操作の JS。
/// textarea / contenteditable 両方に対応する。React 制御入力では value の
/// 直接設定で状態が更新されないため、実編集パイプライン（execCommand
/// insertText）を第一選択にする。送信ボタンがまだ現れていなければ
/// no-send-target を返し、呼び出し側が待って resubmit する。
/// ok は「入力成功 + 送信操作実行」を意味し、サーバ側の送達は保証しない。
public enum ChatInjector {
    public struct SendResult: Codable, Equatable, Sendable {
        public var ok: Bool
        public var reason: String?
        public var sendMethod: String?   // "button" | "enter"
        public var inputSelector: String?
        public var candidates: Int

        public var failureReasonJP: String? {
            guard !ok else { return nil }
            switch reason {
            case "no-input": return "入力欄が見つかりません"
            case "set-value-failed": return "入力への書き込みに失敗しました"
            case "evaluate-failed": return "ページの評価に失敗しました"
            case "send-not-confirmed": return "送信を確認できませんでした（入力欄がクリアされません）"
            case "send-not-executed": return "送信ボタンが見つからず送信できません"
            case "not-muse-host": return "muse.ai 以外のページには送信できません"
            case "host-unknown": return "ページの状態を確認できませんでした（muse.ai かどうか不明）"
            case "input-not-empty": return "入力欄に下書きがあるため送信しません"
            case "input-unknown": return "入力欄の状態を確認できませんでした"
            case "pane-unavailable": return "ペインが利用できません"
            case "input-mismatch": return "入力欄の内容が一致しないため再送しません"
            case "no-send-target": return "送信操作の対象が見つかりません"
            case "clear-failed": return "入力欄を消去できませんでした"
            case "pane-generating": return "生成中のため送信を保留中"
            case "pane-approval-waiting": return "承認待ちのため送信を保留中"
            case "pane-queued": return "他の送信の完了を待っています"
            case "pane-logged-out": return "未ログインのため送信できません"
            case "probe-failed": return "ページ状態を確認できません"
            default: return "失敗（\(reason ?? "unknown")）"
            }
        }

        public var methodLabel: String {
            switch sendMethod {
            case "button": return "送信ボタン"
            case "enter": return "Enter 送信"
            default: return ""
            }
        }

        public init(ok: Bool, reason: String? = nil, sendMethod: String? = nil,
                    inputSelector: String? = nil, candidates: Int = 0) {
            self.ok = ok
            self.reason = reason
            self.sendMethod = sendMethod
            self.inputSelector = inputSelector
            self.candidates = candidates
        }

        /// JS 側は失敗時に全フィールドを返すとは限らないため、欠損キーに耐える。
        /// ok は「テキストが入力欄に載った」までを表す（送信実行は sendExecuted）。
        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            ok = try c.decode(Bool.self, forKey: .ok)
            reason = try c.decodeIfPresent(String.self, forKey: .reason)
            sendMethod = try c.decodeIfPresent(String.self, forKey: .sendMethod)
            inputSelector = try c.decodeIfPresent(String.self, forKey: .inputSelector)
            candidates = try c.decodeIfPresent(Int.self, forKey: .candidates) ?? 0
        }
    }

    /// 注入 JS が返す生の結果（送信実行の別フィールド付き）。
    public struct InjectionOutcome: Codable, Equatable, Sendable {
        public var ok: Bool
        public var reason: String?
        public var sendExecuted: Bool?
        public var sendMethod: String?
        public var inputSelector: String?
        public var candidates: Int?
    }

    /// 事後確認 JS が返す結果。
    public struct ClearCheck: Codable, Equatable, Sendable {
        public var present: Bool
        public var empty: Bool
    }

    /// テキストを JS に安全に埋め込むための JSON リテラル。
    public static func jsonLiteral(_ text: String) -> String {
        guard let data = try? JSONEncoder().encode(text),
              let s = String(data: data, encoding: .utf8) else {
            return "\"\""
        }
        return s
    }

    /// 入力欄に残った送信文を送るだけの操作（resubmit、設計 §2.2b）。
    /// needle の照合キーが入力欄の指紋に含まれるときだけ、注入 JS と同じ候補選択で
    /// 送信ボタンをクリックし、なければ Enter を送る。書き込みはしない。
    public static let resubmitFunction: String = #"""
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
    """#

    /// ペインの WebView に評価させる resubmit の呼び出し式。
    public static func resubmitJS(needle: String) -> String {
        "(" + resubmitFunction + ")(" + jsonLiteral(needle) + ")"
    }

    public static func clearDraftJS(needle: String) -> String {
        "(" + clearDraftFunction + ")(" + jsonLiteral(needle) + ")"
    }

    /// resubmit JS の戻り値。input-mismatch は「書き換えられたか送信済み」なので
    /// 呼び出し側は何もしない。
    public struct ResubmitOutcome: Codable, Equatable, Sendable {
        public var ok: Bool
        public var sendMethod: String?
        public var reason: String?

        public init(ok: Bool, sendMethod: String? = nil, reason: String? = nil) {
            self.ok = ok
            self.sendMethod = sendMethod
            self.reason = reason
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            ok = try c.decode(Bool.self, forKey: .ok)
            sendMethod = try c.decodeIfPresent(String.self, forKey: .sendMethod)
            reason = try c.decodeIfPresent(String.self, forKey: .reason)
        }
    }

    public static func parse(_ json: String) -> SendResult {
        guard let data = json.data(using: .utf8),
              let r = try? JSONDecoder().decode(SendResult.self, from: data) else {
            return SendResult(ok: false, reason: "parse-failed")
        }
        return r
    }

    /// 与えられたテキストを注入・送信するスクリプトを生成する。
    public static func js(text: String) -> String {
        let literal = jsonLiteral(text)
        return #"""
        (() => {
          const TEXT = \#(literal);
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
        """#
    }


    /// 実 DOM 診断（送信失敗の原因特定用）。会話本文・入力値・Cookie は一切含めず、
    /// 入力要素の種別と、入力欄近傍のボタン候補のラベル/状態/位置だけを返す。
    /// ボタンは入力欄の矩形を上下 40px・左右 90px 広げた範囲、または同一 form 内に
    /// 限る（サイドバー等の会話タイトルを含むボタンを拾わないため）。
    public static let diagnoseJS: String = #"""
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
    """#

    /// 入力欄の内容が needle と完全一致（空白正規化後）するときだけ消す。
    /// 送信失敗で残った自分のテスト文の後始末用で、ユーザーの下書きは消さない。
    public static let clearDraftFunction: String = #"""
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
          const proto = input.tagName.toLowerCase() === 'textarea'
            ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
          const desc = Object.getOwnPropertyDescriptor(proto, 'value');
          if (desc && desc.set) { desc.set.call(input, ''); } else { input.value = ''; }
          input.dispatchEvent(new InputEvent('input',
            { bubbles: true, data: null, inputType: 'deleteContentBackward' }));
          input.dispatchEvent(new Event('change', { bubbles: true }));
        }
      }
      const after = input.isContentEditable ? (input.innerText || '') : (input.value || '');
      return JSON.stringify({ ok: norm(after) === '',
                              reason: norm(after) === '' ? null : 'clear-failed' });
    }
    """#

    /// 送信後の事後条件確認: 同じヒューリスティックで再選択した入力欄が
    /// 空になっている（または消えている）かを確認する。
    /// チャット UI は送信後に非同期で入力をクリアするため、Swift 側で少し待ってから呼ぶ。
    public static let confirmClearedJS: String = #"""
    (() => {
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
      if (inputs.length === 0) return JSON.stringify({ present: false, empty: true });
      const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };
      inputs.sort((a, b) => {
        const ka = a.tagName.toLowerCase() === 'textarea' || a.isContentEditable ? 1 : 0;
        const kb = b.tagName.toLowerCase() === 'textarea' || b.isContentEditable ? 1 : 0;
        if (ka !== kb) return kb - ka;
        return area(b) - area(a);
      });
      const input = inputs[0];
      const value = input.isContentEditable ? (input.innerText || '').trim() : (input.value || '');
      return JSON.stringify({ present: true, empty: value.length === 0 });
    })()
    """#
}
