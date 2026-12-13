import Foundation

/// ペインの推定状態。unknown は「不明」であり、決して確度のない状態を装わないこと。
public enum PaneState: String, Codable, Sendable, Equatable, CaseIterable {
    case generating      // 生成中（stop ボタンが出ている等）
    case idle            // 入力待ち
    case approvalWaiting // 承認・確認待ちと思われる UI
    case loggedOut       // ログインフォーム / ログアウト状態
    case unknown         // 判定不能

    public var japanese: String {
        switch self {
        case .generating: return "生成中"
        case .idle: return "入力待ち"
        case .approvalWaiting: return "承認待ち"
        case .loggedOut: return "未ログイン"
        case .unknown: return "不明"
        }
    }
}

/// ページ側 JS が収集する生のシグナル。判定（map）はこの構造体に対する純粋関数なので
/// ユニットテスト可能。
public struct PaneProbeSignals: Codable, Equatable, Sendable {
    public var stopButton: Bool
    public var typingIndicator: Bool
    public var loginForm: Bool
    public var approvalDialog: Bool
    public var approvalSamples: [String]
    public var sendButton: Bool
    public var chatInputPresent: Bool
    public var chatInputEmpty: Bool
    public var url: String
    public var samples: [String]

    public init(stopButton: Bool = false,
                typingIndicator: Bool = false,
                loginForm: Bool = false,
                approvalDialog: Bool = false,
                approvalSamples: [String] = [],
                sendButton: Bool = false,
                chatInputPresent: Bool = false,
                chatInputEmpty: Bool = true,
                url: String = "",
                samples: [String] = []) {
        self.stopButton = stopButton
        self.typingIndicator = typingIndicator
        self.loginForm = loginForm
        self.approvalDialog = approvalDialog
        self.approvalSamples = approvalSamples
        self.sendButton = sendButton
        self.chatInputPresent = chatInputPresent
        self.chatInputEmpty = chatInputEmpty
        self.url = url
        self.samples = samples
    }
}

public enum PaneStateProbe {
    /// シグナル → 状態。優先順位: 未ログイン > 承認待ち > 生成中 > 入力待ち > 不明。
    public static func map(_ s: PaneProbeSignals) -> PaneState {
        if s.loginForm { return .loggedOut }
        if s.approvalDialog { return .approvalWaiting }
        if s.stopButton || s.typingIndicator { return .generating }
        // 実 DOM（2026-12-13）: 空欄時は送信ボタン自体が無く Attach/Dictate のみ。
        // チャット入力欄があり未ログイン/承認/生成中でなければ入力待ちとみなす。
        if s.chatInputPresent { return .idle }
        return .unknown
    }

    /// JS の JSON 文字列をデコードする。
    public static func decode(_ json: String) -> PaneProbeSignals? {
        guard let data = json.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(PaneProbeSignals.self, from: data)
    }

    /// ペインの WebView に対して evaluateJavaScript するスクリプト。
    /// JSON.stringify の結果文字列を返す。
    public static let jsSource: String = #"""
    (() => {
      const vis = (el) => {
        if (!el || !el.getBoundingClientRect) return false;
        const r = el.getBoundingClientRect();
        if (r.width < 1 || r.height < 1) return false;
        const s = window.getComputedStyle(el);
        return s.visibility !== 'hidden' && s.display !== 'none';
      };
      const labelOf = (el) => {
        let a = '';
        try { a = el.getAttribute('aria-label') || ''; } catch (e) {}
        return ((el.textContent || '') + ' ' + a + ' ' + (el.title || '')).trim();
      };
      const signals = {
        stopButton: false, typingIndicator: false, loginForm: false, approvalDialog: false,
        approvalSamples: [], sendButton: false, chatInputPresent: false, chatInputEmpty: true,
        url: location.href, samples: []
      };
      const buttons = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]')).filter(vis);
      // stop は語境界で一致させる（stopgap / stopped / Desktop など部分一致を除外）。
      // 日本語は \b が効かないため語そのものを一致させる。
      const STOP_RE = /\bstop\b|停止|中断|ストップ/i;
      // 承認ボタンは短い確定語そのものだけを一致させる（Confirm password /
      // Continue reading / 確認のため… などの部分一致による誤検知を防ぐ）。
      const APPROVAL_RE = /^(allow|approve|confirm|accept|承認|許可|確認|実行する?|はい)$/;
      // ダイアログ内は複合ラベル（"Yes, allow access" / "Allow all" 等）も許容するが、
      // 語境界で一致させる（"Confirmation email sent" 等は除外）。日本語は \b が
      // 効かないため、かな漢字に隣接していない語だけを一致させる（「確認コードを
      // 入力」「ご確認ください」「確認のため…」「実行しない」等は除外し、
      // 「確認」「はい」「実行します」「はい、承認します」等は拾う）。
      const APPROVAL_DIALOG_RE = /\b(allow|approve|confirm|accept)\b|(?<![ぁ-んァ-ヶ一-龯])(承認|許可|確認|実行)(する|します|しますか|だ|です)?(?![ぁ-んァ-ヶ一-龯])|(?<![ぁ-んァ-ヶ一-龯])はい(?![ぁ-んァ-ヶ一-龯])/;
      for (const b of buttons) {
        const label = labelOf(b).toLowerCase();
        if (!label) continue;
        if (STOP_RE.test(label)) { signals.stopButton = true; signals.samples.push('stop:' + label.slice(0, 40)); }
        else if (/send|送信/.test(label)) { signals.sendButton = true; }
        if (/log\s*in|sign\s*in|ログイン|サインイン/.test(label)) { signals.samples.push('login:' + label.slice(0, 40)); }
        if (APPROVAL_RE.test(label)) {
          signals.approvalSamples.push(label.slice(0, 40));
        }
      }
      // typing / thinking 標識は可視のものだけを扱う（隠れたプレースホルダを
      // 生成中と誤判定しないため）。
      for (const el of document.querySelectorAll('[class*="typing" i], [class*="thinking" i]')) {
        if (vis(el)) { signals.typingIndicator = true; break; }
      }
      const dialogs = Array.from(document.querySelectorAll('[role="dialog"], dialog, [class*="modal" i], [class*="dialog" i]')).filter(vis);
      for (const d of dialogs) {
        const inner = Array.from(d.querySelectorAll('button, [role="button"]')).filter(vis);
        if (inner.some((b) => APPROVAL_DIALOG_RE.test(labelOf(b).toLowerCase()))) {
          signals.approvalDialog = true;
          signals.samples.push('dialog:' + labelOf(d).slice(0, 40));
        }
      }
      const chatInputs = Array.from(document.querySelectorAll('textarea, [contenteditable="true"], [contenteditable=""]'))
        .filter(vis).filter((el) => el.isContentEditable || (!el.disabled && !el.readOnly));
      signals.chatInputPresent = chatInputs.length > 0;
      if (signals.chatInputPresent) {
        const t = chatInputs[0];
        const v = t.isContentEditable ? (t.innerText || '').trim() : (t.value || '');
        signals.chatInputEmpty = v.length === 0;
      }
      const pw = Array.from(document.querySelectorAll('input[type="password"]')).filter(vis);
      const loginButtonSeen = signals.samples.some((s) => s.indexOf('login:') === 0);
      signals.loginForm = pw.length > 0 || (loginButtonSeen && !signals.chatInputPresent);
      return JSON.stringify(signals);
    })()
    """#
}
