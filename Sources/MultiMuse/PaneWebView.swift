import WebKit

/// Tab 移動などクリック以外でフォーカスが移った場合も拾うための WKWebView。
final class PaneWebView: WKWebView {
    var onBecomeFirstResponder: (() -> Void)?

    override func becomeFirstResponder() -> Bool {
        let ok = super.becomeFirstResponder()
        if ok { onBecomeFirstResponder?() }
        return ok
    }
}
