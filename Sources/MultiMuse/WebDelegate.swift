import AppKit
import WebKit
import MultiMuseCore

/// ペインごとの WKNavigationDelegate / WKUIDelegate。
/// ポップアップ（createWebViewWith で作った WebView）でも同じインスタンスを共有する。
/// 非同期版のデリゲートメソッドは実装しない（completion handler 版のみ）。
@MainActor
final class WebDelegate: NSObject, WKNavigationDelegate, WKUIDelegate {
    unowned let pane: PaneController

    init(pane: PaneController) {
        self.pane = pane
    }

    // MARK: - WKUIDelegate

    /// window.open / target=_blank。LinkPolicy に従い、渡された configuration
    /// （元ペインのデータストア入り）をそのまま使ってポップアップを作る。
    func webView(_ webView: WKWebView,
                 createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        let hasPopupFeatures = windowFeatures.width != nil || windowFeatures.height != nil
        let decision = decideNewWindow(url: navigationAction.request.url,
                                       hasPopupFeatures: hasPopupFeatures,
                                       openExternalLinksInBrowser: AppSettings.openExternalLinksInBrowser)
        switch decision {
        case .externalBrowser:
            // http/https のみ既定ブラウザへ。file: や独自スキームの起動はしない。
            if let url = navigationAction.request.url,
               let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" {
                NSWorkspace.shared.open(url)
            }
            return nil
        case .inAppPopup:
            let popup = PopupWindowController(pane: pane, configuration: configuration,
                                              windowFeatures: windowFeatures)
            pane.popups.append(popup)
            popup.showWindow(nil)
            popup.window?.makeKeyAndOrderFront(nil)
            return popup.webView
        }
    }

    func webViewDidClose(_ webView: WKWebView) {
        if let popup = pane.popups.first(where: { $0.webView === webView }) {
            popup.close()
        }
    }

    func webView(_ webView: WKWebView,
                 runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = "ページからのメッセージ"
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        runAlert(alert, in: webView) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView,
                 runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = "ページからの確認"
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "キャンセル")
        runAlert(alert, in: webView) { response in
            completionHandler(response == .alertFirstButtonReturn)
        }
    }

    func webView(_ webView: WKWebView,
                 runJavaScriptTextInputPanelWithPrompt prompt: String,
                 defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (String?) -> Void) {
        let alert = NSAlert()
        alert.messageText = "ページからの入力要求"
        alert.informativeText = prompt
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        field.stringValue = defaultText ?? ""
        alert.accessoryView = field
        alert.window.initialFirstResponder = field
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "キャンセル")
        runAlert(alert, in: webView) { response in
            completionHandler(response == .alertFirstButtonReturn ? field.stringValue : nil)
        }
    }

    /// ファイルアップロード用のオープンパネル。
    func webView(_ webView: WKWebView,
                 runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        panel.resolvesAliases = true
        guard let window = sheetWindow(for: webView) else {
            completionHandler(nil)
            return
        }
        panel.beginSheetModal(for: window) { response in
            completionHandler(response == .OK ? panel.urls : nil)
        }
    }

    /// メディアキャプチャ権限。muse.ai 系は許可、それ以外は拒否。
    /// （OS 側の TCC ダイアログは macOS が初回に出す）
    func webView(_ webView: WKWebView,
                 requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        decisionHandler(isMuseHost(origin.host) ? .grant : .deny)
    }

    // MARK: - WKNavigationDelegate

    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationAction: WKNavigationAction,
                 preferences: WKWebpagePreferences,
                 decisionHandler: @escaping (WKNavigationActionPolicy, WKWebpagePreferences) -> Void) {
        if navigationAction.shouldPerformDownload {
            decisionHandler(.download, preferences)
            return
        }
        decisionHandler(.allow, preferences)
    }

    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if !navigationResponse.canShowMIMEType {
            decisionHandler(.download)
            return
        }
        if let http = navigationResponse.response as? HTTPURLResponse,
           let disposition = http.value(forHTTPHeaderField: "Content-Disposition"),
           disposition.lowercased().contains("attachment") {
            decisionHandler(.download)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView,
                 navigationAction: WKNavigationAction,
                 didBecome download: WKDownload) {
        DownloadCoordinator.shared.register(download, pane: pane)
    }

    func webView(_ webView: WKWebView,
                 navigationResponse: WKNavigationResponse,
                 didBecome download: WKDownload) {
        DownloadCoordinator.shared.register(download, pane: pane)
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        // 即 reload せずポリシー経由（バックオフ・窓内上限・stop 通知）
        if let popup = pane.popups.first(where: { $0.webView === webView }) {
            pane.handleWebProcessTerminated(popup: popup)
        } else {
            pane.handleWebProcessTerminated(popup: nil)
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        DebugHooks.notifyDidFinish(pane: pane)
        // ポップアップの認証完了補助: 認証ホストを通過した後に muse.ai に戻ってきたら
        // ポップアップを閉じて元ペインを再読み込みする。
        if let popup = pane.popups.first(where: { $0.webView === webView }) {
            let host = webView.url?.host
            if isAuthHost(host) {
                popup.sawAuthHost = true
            } else if popup.sawAuthHost, isMuseHost(host) {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak popup, weak self] in
                    self?.pane.reload()
                    popup?.close()
                }
            }
        }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code != NSURLErrorCancelled {
            pane.statusMessage = "読み込みエラー: \(error.localizedDescription)"
        }
    }

    // MARK: - Helpers

    private func sheetWindow(for webView: WKWebView) -> NSWindow? {
        webView.window ?? NSApp.keyWindow ?? NSApp.mainWindow
    }

    private func runAlert(_ alert: NSAlert, in webView: WKWebView,
                          completion: @escaping (NSApplication.ModalResponse) -> Void) {
        if let window = sheetWindow(for: webView) {
            alert.beginSheetModal(for: window) { response in completion(response) }
        } else {
            completion(alert.runModal())
        }
    }
}
