import AppKit
import WebKit
import MultiMuseCore

/// ペインの長寿命オーナー。WebView・デリゲート・状態・ナッジを保持する。
@MainActor
@Observable
final class PaneController: NSObject {
    let config: PaneConfig
    let webView: PaneWebView
    @ObservationIgnored var delegate: WebDelegate!

    // ラベルバーに表示される観測可能な状態
    var isLoading = false
    var title = ""
    var statusMessage: String?
    var state: PaneState = .unknown
    var lastActivityAt = Date()
    var lastSendResult: ChatInjector.SendResult?
    var isFocused = false
    var pendingAttention = false
    var autoRelayEnabled = false
    var nudgeActive = false
    var nudge = NudgeScheduler(config: .standard)
    /// 直近に generating を観測した時刻（短い生成の遷移取りこぼし補完用）
    @ObservationIgnored var lastGeneratingAt: Date?

    @ObservationIgnored var popups: [PopupWindowController] = []
    @ObservationIgnored weak var containerView: NSView?
    @ObservationIgnored private var kvoTokens: [NSKeyValueObservation] = []
    @ObservationIgnored private(set) var snapshotted = false
    @ObservationIgnored var lastDownloadURL: URL?

    init(config: PaneConfig) {
        self.config = config
        let webView = PaneWebView(frame: .zero, configuration: WebViewFactory.makeConfiguration(for: config))
        self.webView = webView
        super.init()

        let delegate = WebDelegate(pane: self)
        self.delegate = delegate
        webView.navigationDelegate = delegate
        webView.uiDelegate = delegate
        webView.isInspectable = true
        webView.allowsBackForwardNavigationGestures = true
        webView.onBecomeFirstResponder = { [weak self] in
            guard let self else { return }
            let app = AppState.shared
            if app.focused != self.config.id { app.focus(self.config.id) }
        }

        kvoTokens.append(webView.observe(\.isLoading, options: [.initial]) { [weak self] webView, _ in
            let value = webView.isLoading
            Task { @MainActor [weak self] in self?.isLoading = value }
        })
        kvoTokens.append(webView.observe(\.title, options: []) { [weak self] webView, _ in
            let value = webView.title ?? ""
            Task { @MainActor [weak self] in self?.title = value }
        })

        webView.load(URLRequest(url: PaneConfig.homeURL))
    }

    // MARK: - Navigation

    func reload() {
        webView.reload()
        touch()
    }

    func goHome() {
        load(PaneConfig.homeURL)
    }

    func load(_ url: URL) {
        webView.load(URLRequest(url: url))
        touch()
    }

    func touch() {
        lastActivityAt = Date()
    }

    /// ペインのサイトデータ（Cookie 等）を全消去してホームへ戻る。
    func clearData() async {
        let store = WebViewFactory.dataStore(for: config)
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            store.removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(),
                             modifiedSince: .distantPast) {
                continuation.resume()
            }
        }
        goHome()
    }

    // MARK: - JS evaluation

    /// JS を評価して JSON 文字列を取り出す。失敗時は nil。
    func evaluateToString(_ js: String) async -> String? {
        await withCheckedContinuation { continuation in
            webView.evaluateJavaScript(js) { result, error in
                if error != nil {
                    continuation.resume(returning: nil)
                } else {
                    continuation.resume(returning: result as? String)
                }
            }
        }
    }

    /// 状態プローブを実行し PaneController.state を更新する。
    @discardableResult
    func probeState() async -> PaneState? {
        guard let json = await evaluateToString(PaneStateProbe.jsSource),
              let signals = PaneStateProbe.decode(json) else { return nil }
        state = PaneStateProbe.map(signals)
        return state
    }

    /// ブロードキャスト / ナッジ / 転送の本体。ページに入力欄があれば書き込んで送信操作をし、
    /// 事後条件（入力欄のクリア）を確認してから結果を返す。
    @discardableResult
    func injectText(_ text: String) async -> ChatInjector.SendResult {
        let result: ChatInjector.SendResult
        if let json = await evaluateToString(ChatInjector.js(text: text)),
           let outcome = try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self,
                                                   from: Data(json.utf8)) {
            if !outcome.ok {
                result = ChatInjector.SendResult(ok: false, reason: outcome.reason ?? "unknown")
            } else if outcome.sendExecuted != true {
                result = ChatInjector.SendResult(ok: false, reason: "send-not-executed")
            } else {
                // チャット UI は送信後に非同期で入力欄をクリアする。少し待って事後確認する。
                try? await Task.sleep(nanoseconds: 700_000_000)
                if let clearJSON = await evaluateToString(ChatInjector.confirmClearedJS),
                   let clear = try? JSONDecoder().decode(ChatInjector.ClearCheck.self,
                                                         from: Data(clearJSON.utf8)),
                   clear.present, !clear.empty {
                    result = ChatInjector.SendResult(ok: false, reason: "send-not-confirmed",
                                                     sendMethod: outcome.sendMethod,
                                                     inputSelector: outcome.inputSelector,
                                                     candidates: outcome.candidates ?? 0)
                } else {
                    result = ChatInjector.SendResult(ok: true,
                                                     sendMethod: outcome.sendMethod,
                                                     inputSelector: outcome.inputSelector,
                                                     candidates: outcome.candidates ?? 0)
                }
            }
        } else {
            result = ChatInjector.SendResult(ok: false, reason: "evaluate-failed")
        }
        lastSendResult = result
        lastActivityAt = Date()
        return result
    }

    /// 直近のアシスタント応答を取り出す（決して推測で埋めない）。
    func extractLatestResponse() async -> ExtractionResult {
        guard let json = await evaluateToString(ResponseExtractor.jsSource) else {
            return .failure("evaluate-failed")
        }
        return ResponseExtractor.parse(json)
    }

    // MARK: - Debug snapshot

    func takeSnapshotOnce(to dir: URL) async {
        guard !snapshotted else { return }
        snapshotted = true
        try? await Task.sleep(nanoseconds: 3_000_000_000)
        let image: NSImage? = await withCheckedContinuation { continuation in
            webView.takeSnapshot(with: nil) { img, _ in
                continuation.resume(returning: img)
            }
        }
        guard let tiff = image?.tiffRepresentation,
              let rep = NSBitmapImageRep(data: tiff),
              let png = rep.representation(using: .png, properties: [:]) else {
            DebugHooks.logger.error("スナップショット取得失敗: pane\(self.config.id.rawValue)")
            return
        }
        let file = dir.appendingPathComponent("pane\(config.id.rawValue).png")
        do {
            try png.write(to: file)
            DebugHooks.didSaveSnapshot(paneID: config.id)
        } catch {
            DebugHooks.logger.error("スナップショット書き込み失敗 pane\(self.config.id.rawValue): \(error.localizedDescription)")
        }
    }
}
