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
    /// idle を観測し始めた時刻（生成完了確定のデバウンス用）。非 idle を観測したら nil。
    @ObservationIgnored var idleSince: Date?
    /// generating → idle 遷移を観測済みで、idle の持続確認後に確定処理（自動転送・
    /// タスク回答抽出）が待たれている状態。
    @ObservationIgnored var pendingGenerationComplete = false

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

    /// 状態プローブ JS を実行して生のシグナルを返す（state は更新しない）。
    /// 転送先の入力欄状態の確認など、state への反映なしにシグナルだけ欲しい場合に使う。
    func probeSignals() async -> PaneProbeSignals? {
        guard let json = await evaluateToString(PaneStateProbe.jsSource) else { return nil }
        return PaneStateProbe.decode(json)
    }

    /// 状態プローブを実行し PaneController.state を更新する。
    @discardableResult
    func probeState() async -> PaneState? {
        guard let signals = await probeSignals() else { return nil }
        state = PaneStateProbe.map(signals)
        return state
    }

    /// ブロードキャスト / ナッジ / 転送の共通入口。同一ペインへの注入を直列化し、
    /// ページに入力欄があれば書き込んで送信操作をし、事後条件（入力欄のクリア）を
    /// 確認してから結果を返す。
    /// 同一ペインへの注入（ブロードキャスト / ナッジ / 転送）を直列化するための末尾。
    /// 並行注入は入力欄の二重書き込み・二重送信になる。完了 Task が注入テキストを
    /// 保持し続けないよう、自分が末尾の間だけ鎖を保持する。
    @ObservationIgnored private var injectionTail: (id: Int, task: Task<ChatInjector.SendResult, Never>)?
    @ObservationIgnored private var injectionTailID = 0

    @discardableResult
    func injectText(_ text: String, requireEmptyInput: Bool = false) async -> ChatInjector.SendResult {
        let previous = injectionTail?.task
        injectionTailID += 1
        let myID = injectionTailID
        let op = Task { [weak self] () -> ChatInjector.SendResult in
            _ = await previous?.value
            guard let self else { return ChatInjector.SendResult(ok: false, reason: "pane-unavailable") }
            let result = await self.performInject(text, requireEmptyInput: requireEmptyInput)
            if self.injectionTail?.id == myID { self.injectionTail = nil }
            return result
        }
        injectionTail = (myID, op)
        let result = await op.value
        lastSendResult = result
        lastActivityAt = Date()
        return result
    }

    private func performInject(_ text: String, requireEmptyInput: Bool) async -> ChatInjector.SendResult {
        switch await musePageState() {
        case .notMuse:
            // muse.ai 以外のページ（認証フロー中・エラーページ等）への注入は拒否する。
            return ChatInjector.SendResult(ok: false, reason: "not-muse-host")
        case .unknown:
            // 遷移中等で一時に確認できない。恒久的な拒否（not-muse-host）とは区別し、
            // 呼び出し側（relay）はこれを再試行対象として扱う。
            return ChatInjector.SendResult(ok: false, reason: "host-unknown")
        case .muse:
            break
        }
        if requireEmptyInput {
            // 直列化キュー内での下書き再確認。プローブ時点で空でも、順番が回ってくる
            // までに別の注入（ブロードキャスト/ナッジ/転送）が書き込んだ可能性がある。
            // 確認不能な場合は注入しない（fail-open しない）。
            var emptinessConfirmed: Bool?
            if let json = await evaluateToString(ChatInjector.confirmClearedJS),
               let clear = try? JSONDecoder().decode(ChatInjector.ClearCheck.self, from: Data(json.utf8)) {
                emptinessConfirmed = !(clear.present && !clear.empty)
            }
            if emptinessConfirmed == false {
                return ChatInjector.SendResult(ok: false, reason: "input-not-empty")
            }
            if emptinessConfirmed == nil {
                return ChatInjector.SendResult(ok: false, reason: "input-unknown")
            }
        }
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
                if Task.isCancelled {
                    result = ChatInjector.SendResult(ok: false, reason: "cancelled")
                } else if let clearJSON = await evaluateToString(ChatInjector.confirmClearedJS),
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
        return result
    }

    /// 注入先のページ状態。WKWebView.url は読み込み方式によっては baseURL を反映
    /// しないことがあるため、その場合はページ側の location で確認する。
    private enum MusePageState { case muse, notMuse, unknown }

    private func musePageState() async -> MusePageState {
        if isMuseHost(webView.url?.host) { return .muse }
        guard let href = await evaluateToString("location.href"),
              let url = URL(string: href) else { return .unknown }
        return isMuseHost(url.host) ? .muse : .notMuse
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
