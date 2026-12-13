import Foundation

/// チャット入力欄へのテキスト注入 + 送信操作の JS。
/// textarea / contenteditable 両方に対応し、React 系の value 制御にも
/// ネイティブセッター + input イベントで対応する。
/// 送信は送信ボタン候補のクリック、無ければ Enter キーイベントで試みる。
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
    """#

    /// ペインの WebView に評価させる resubmit の呼び出し式。
    public static func resubmitJS(needle: String) -> String {
        "(" + resubmitFunction + ")(" + jsonLiteral(needle) + ")"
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
        """#
    }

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
