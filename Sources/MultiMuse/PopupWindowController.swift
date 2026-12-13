import AppKit
import WebKit
import MultiMuseCore

/// createWebViewWith で作るポップアップのウィンドウ。
/// WebKit から渡された configuration（元ペインのデータストアと opener 関係入り）を
/// そのまま使う。差し替えると例外になり、OAuth の結果も元ペインに戻らなくなる。
final class PopupWindowController: NSWindowController, NSWindowDelegate {
    let webView: PaneWebView
    /// 認証ホストを通過したか（認証完了補助の判定用）。
    var sawAuthHost = false
    unowned let pane: PaneController
    private var observations: [NSKeyValueObservation] = []

    // クラッシュ再読込ポリシー（親ペインと同じもの。手動 reload でリセット）
    var crashPolicy = CrashReloadPolicy()
    var crashLoopStopped = false
    var pendingCrashReload: DispatchWorkItem?
    /// 現行の遅延再読込を識別するトークン（WorkItem 自己参照の循環を避ける）
    var pendingCrashReloadToken: UUID?

    init(pane: PaneController, configuration: WKWebViewConfiguration, windowFeatures: WKWindowFeatures) {
        self.pane = pane
        var width = 520.0
        var height = 680.0
        if let w = windowFeatures.width?.doubleValue, w >= 200 { width = w }
        if let h = windowFeatures.height?.doubleValue, h >= 200 { height = h }

        let webView = PaneWebView(frame: NSRect(x: 0, y: 0, width: width, height: height),
                                  configuration: configuration)
        self.webView = webView

        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: width, height: height),
                              styleMask: [.titled, .closable, .miniaturizable, .resizable],
                              backing: .buffered, defer: false)
        window.contentView = webView
        window.title = "\(pane.config.label) — ポップアップ"
        if let main = NSApp.mainWindow {
            let f = main.frame
            window.setFrameOrigin(NSPoint(x: f.midX - width / 2, y: f.midY - height / 2))
        } else {
            window.center()
        }
        super.init(window: window)
        window.delegate = self

        webView.navigationDelegate = pane.delegate
        webView.uiDelegate = pane.delegate
        webView.isInspectable = true

        observations.append(webView.observe(\.title, options: [.initial]) { [weak self] webView, _ in
            let t = webView.title ?? ""
            Task { @MainActor [weak self] in
                self?.window?.title = "\(self?.pane.config.label ?? "") — \(t)"
            }
        })
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("unsupported") }

    func windowWillClose(_ notification: Notification) {
        cancelPendingCrashReload()
        webView.stopLoading()
        pane.popups.removeAll { $0 === self }
    }

    func cancelPendingCrashReload() {
        pendingCrashReload?.cancel()
        pendingCrashReload = nil
        pendingCrashReloadToken = nil
    }
}
