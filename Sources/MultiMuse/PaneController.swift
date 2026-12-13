import AppKit
import WebKit
import MultiMuseCore

/// 複数の非構造化 Task から先に来た 1 つだけを continuation に渡すゲート。
/// MainActor 分離のため resume の競合は起こらない。
@MainActor
private final class FirstResumeGate {
    private var resumed = false
    private let continuation: CheckedContinuation<String?, Never>

    init(_ continuation: CheckedContinuation<String?, Never>) {
        self.continuation = continuation
    }

    func resume(returning value: String?) {
        guard !resumed else { return }
        resumed = true
        continuation.resume(returning: value)
    }
}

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
    /// 到達確認の進行状況（DeliveryCoordinator が更新する。ラベルバー・結果バーの表示用）
    var delivery: Delivery.Snapshot?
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

    // Web コンテンツプロセス異常終了の再読込ポリシー（即 reload のクラッシュループ防止）
    @ObservationIgnored var crashPolicy = CrashReloadPolicy()
    @ObservationIgnored var crashLoopStopped = false
    @ObservationIgnored var pendingCrashReload: DispatchWorkItem?
    /// 現行の遅延再読込を識別するトークン（WorkItem 自己参照の循環を避ける）
    @ObservationIgnored var pendingCrashReloadToken: UUID?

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

    /// 手動再読込（ラベルバー・メニュー・⌘R・OAuth 完了後など）。
    /// クラッシュポリシーをリセットし、待機中の自動再読込を取り消す。
    func reload() {
        cancelPendingCrashReload()
        crashPolicy.reset()
        crashLoopStopped = false
        webView.reload()
        touch()
    }

    /// Web コンテンツプロセス終了への自動対処。即 reload せず、バックオフつきで
    /// 遅延再読込する（手動 reload とは区別し、ポリシーはリセットしない）。
    /// 60 秒窓内に 5 回を超えると自動再読込を停止し、ステータス + 通知 + 集約レポート。
    /// 停止済み（親ペイン・ポップアップ）では何もしない。
    func handleWebProcessTerminated(popup: PopupWindowController?) {
        let isPopup = popup != nil
        if isPopup ? popup!.crashLoopStopped : crashLoopStopped {
            return   // 停止済みでは二重に報告しない
        }
        let target = popup?.webView ?? webView
        let now = ProcessInfo.processInfo.systemUptime   // 単調時計（時刻巻き戻りに強い）
        let decision = isPopup
            ? popup!.crashPolicy.record(now: now)
            : crashPolicy.record(now: now)
        CrashReporter.shared.reportWebProcessTerminated(
            pane: config.id.rawValue, reason: "terminated",
            url: target.url?.absoluteString, restarts: decision.total)

        if decision.action == .stop {
            // 停止したはずなのに待機中タイマーが発火して自動再読込しないよう、
            // 必ず既存の WorkItem を取り消す
            if isPopup {
                popup!.cancelPendingCrashReload()
            } else {
                cancelPendingCrashReload()
            }
            let message = isPopup
                ? "ポップアップの Web プロセスの異常終了が繰り返されるため自動再読込を停止しました"
                    + "（60 秒窓内 \(decision.windowCount) 回 / 累計 \(decision.total) 回）。"
                    + "このポップアップを閉じて開き直すと復旧できます。"
                : "Web プロセスの異常終了が繰り返されるため自動再読込を停止しました"
                    + "（60 秒窓内 \(decision.windowCount) 回 / 累計 \(decision.total) 回）。"
                    + "再読み込みボタンで復旧できます。"
            statusMessage = message
            CrashReporter.shared.notify("multi-muse 異常レポート", message)
            CrashReporter.shared.reportCrashLoopStopped(
                pane: config.id.rawValue, url: target.url?.absoluteString,
                restarts: decision.total)
            if isPopup {
                popup!.crashLoopStopped = true
            } else {
                crashLoopStopped = true
            }
            return
        }
        // 新しくスケジュールする前に既存の WorkItem を必ずキャンセルする
        // （待機中に再度終了すると古い WorkItem が生き残り二重リロードするため）
        if isPopup {
            popup!.cancelPendingCrashReload()
        } else {
            cancelPendingCrashReload()
            // Omarchy 版と同じ待機中表示（ポップアップにはステータスバーがない）
            statusMessage = "Web プロセスが異常終了（累計 \(decision.total) 回）。"
                + "\(Int(decision.delay)) 秒後に自動で再読み込みします"
        }
        let targetIsPopup = isPopup
        // WorkItem 自身をクロージャ内で強参照すると work → closure → work の循環で
        // リークする（DispatchWorkItem は実行後・キャンセル後もクロージャを保持する）。
        // そのため WorkItem はキャプチャせず、トークン比較で「自分がまだ現行の
        // 遅延再読込か」を判定する。
        let token = UUID()
        let work = DispatchWorkItem { [weak self, weak popup] in
            guard let self else { return }
            if targetIsPopup {
                // ポップアップ用の WorkItem が親ペインへフォールバックしない
                // （ポップアップ解放後の誤リロード防止）
                guard let popup, popup.pendingCrashReloadToken == token else { return }
                popup.pendingCrashReload = nil
                popup.pendingCrashReloadToken = nil
                popup.webView.reload()
                self.statusMessage = "Web プロセス終了後に自動で再読み込みしました"
            } else {
                guard self.pendingCrashReloadToken == token else { return }
                self.pendingCrashReload = nil
                self.pendingCrashReloadToken = nil
                self.webView.reload()
                self.statusMessage = "Web プロセス終了後に自動で再読み込みしました"
            }
        }
        if isPopup {
            popup!.pendingCrashReload = work
            popup!.pendingCrashReloadToken = token
        } else {
            pendingCrashReload = work
            pendingCrashReloadToken = token
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + decision.delay, execute: work)
    }

    func cancelPendingCrashReload() {
        pendingCrashReload?.cancel()
        pendingCrashReload = nil
        pendingCrashReloadToken = nil
    }

    /// ポップアップの手動再読込（⌘R の keyWindow 相当）。
    /// ポリシーをリセットし、待機中の自動再読込を取り消す。
    func reloadPopup(_ popup: PopupWindowController) {
        popup.cancelPendingCrashReload()
        popup.crashPolicy.reset()
        popup.crashLoopStopped = false
        popup.webView.reload()
    }

    func goHome() {
        load(PaneConfig.homeURL)
    }

    func load(_ url: URL) {
        // 手動ナビゲーション扱い: 待機中の自動再読込を取り消し、クラッシュポリシーと
        // 停止状態をリセットする（ホームへ戻った数秒後に自動再読込が割り込まないように）
        cancelPendingCrashReload()
        crashPolicy.reset()
        crashLoopStopped = false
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
    /// timeout を指定すると sleep と競争させ、戻らなければ nil（WKWebView の評価には
    /// 組み込みのタイムアウトがないため、到達確認ループで使う）。
    /// withTaskGroup は子タスクの完了を暗黙に待ってしまう（WKWebView の評価は Task
    /// キャンセルで止まらない）ため、非構造化 Task で競争させ、先に来た方を
    /// 1 回だけ resume する continuation で返す。
    func evaluateToString(_ js: String, timeout: TimeInterval? = nil) async -> String? {
        guard let timeout else {
            return await withCheckedContinuation { (continuation: CheckedContinuation<String?, Never>) in
                webView.evaluateJavaScript(js) { result, error in
                    if error != nil {
                        continuation.resume(returning: nil)
                    } else {
                        continuation.resume(returning: result as? String)
                    }
                }
            }
        }
        return await withCheckedContinuation { (continuation: CheckedContinuation<String?, Never>) in
            let gate = FirstResumeGate(continuation)
            Task { @MainActor [weak self] in
                guard let self else { gate.resume(returning: nil); return }
                gate.resume(returning: await self.evaluateToString(js))
            }
            Task { @MainActor in
                try? await Task.sleep(nanoseconds: UInt64(timeout * 1_000_000_000))
                gate.resume(returning: nil)
            }
        }
    }

    /// 状態プローブ JS を実行して生のシグナルを返す（state は更新しない）。
    /// 転送先の入力欄状態の確認など、state への反映なしにシグナルだけ欲しい場合に使う。
    /// delivery ループからも呼ぶため、JS が戻らなくてもタイムアウトで観測不能にする。
    func probeSignals() async -> PaneProbeSignals? {
        guard let json = await evaluateToString(PaneStateProbe.jsSource, timeout: 5) else { return nil }
        return PaneStateProbe.decode(json)
    }

    /// 状態プローブを実行し PaneController.state を更新する。
    @discardableResult
    func probeState() async -> PaneState? {
        guard let signals = await probeSignals() else { return nil }
        state = PaneStateProbe.map(signals)
        return state
    }

    /// 同一ペインへの注入系操作（inject / resubmit）を直列化するための末尾。
    /// 並行注入は入力欄の二重書き込み・二重送信になる。完了 Task が操作を
    /// 保持し続けないよう、自分が末尾の間だけ鎖を保持する。
    @ObservationIgnored private var injectionTail: (id: Int, task: Task<Void, Never>)?
    @ObservationIgnored private var injectionTailID = 0

    /// 注入系操作を injectionTail の鎖に乗せて実行する（呼び出しは MainActor 上）。
    private func enqueueInjection<T>(_ op: @escaping () async -> T) async -> T {
        let previous = injectionTail?.task
        injectionTailID += 1
        let myID = injectionTailID
        let work = Task { () -> T in
            await previous?.value
            let result = await op()
            if self.injectionTail?.id == myID { self.injectionTail = nil }
            return result
        }
        let gate = Task { _ = await work.value }
        injectionTail = (myID, gate)
        return await work.value
    }

    /// delivery probe を実行して出現・反応の観測を返す（到達確認ループ用）。
    /// 評価に失敗した場合は nil（観測不能として扱う）。
    func probeDelivery(needle: String) async -> DeliveryProbeResult? {
        guard let json = await evaluateToString(DeliveryProbe.js(needle: needle), timeout: 5) else {
            return nil
        }
        return DeliveryProbeResult.decode(json)
    }

    /// 入力欄に残った送信文を送り直す（クリックのみ。書き込みはしない）。
    /// injectionTail の直列化に乗せ、キュー内で host 判定を通してから実行する。
    @discardableResult
    func resubmit(needle: String) async -> ChatInjector.ResubmitOutcome {
        let outcome = await enqueueInjection { await self.performResubmit(needle: needle) }
        lastActivityAt = Date()
        return outcome
    }

    private func performResubmit(needle: String) async -> ChatInjector.ResubmitOutcome {
        switch await musePageState() {
        case .notMuse:
            return ChatInjector.ResubmitOutcome(ok: false, reason: "not-muse-host")
        case .unknown:
            return ChatInjector.ResubmitOutcome(ok: false, reason: "host-unknown")
        case .muse:
            break
        }
        if let json = await evaluateToString(ChatInjector.resubmitJS(needle: needle), timeout: 5),
           let outcome = try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self,
                                                   from: Data(json.utf8)) {
            return outcome
        }
        return ChatInjector.ResubmitOutcome(ok: false, reason: "evaluate-failed")
    }

    /// ブロードキャスト / ナッジ / 転送の共通入口。同一ペインへの注入を直列化し、
    /// ページに入力欄があれば書き込んで送信操作をし、事後条件（入力欄のクリア）を
    /// 確認してから結果を返す。
    @discardableResult
    func injectText(_ text: String, requireEmptyInput: Bool = false) async -> ChatInjector.SendResult {
        let result = await enqueueInjection { await self.performInject(text, requireEmptyInput: requireEmptyInput) }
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
            if let json = await evaluateToString(ChatInjector.confirmClearedJS, timeout: 5),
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
        if let json = await evaluateToString(ChatInjector.js(text: text), timeout: 5),
           let outcome = try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self,
                                                   from: Data(json.utf8)) {
            if !outcome.ok {
                result = ChatInjector.SendResult(ok: false, reason: outcome.reason ?? "unknown")
            } else {
                var sendMethod = outcome.sendMethod
                var sendExecuted = outcome.sendExecuted == true
                var resubmitFailureReason: String?
                if !sendExecuted {
                    // 送信ボタンがまだ現れていない（入力反映・長文レイアウト切替の非同期待ち）。
                    // 途中は buttonOnly で送信ボタン出現だけをポーリングし（Enter 早打ち防止）、
                    // 最後の試行だけ Enter フォールバックを許す。再注入はしない。
                    let waitScheduleNS: [UInt64] = [200_000_000, 300_000_000, 400_000_000, 600_000_000]
                    for (idx, waitNS) in waitScheduleNS.enumerated() {
                        if Task.isCancelled { break }
                        try? await Task.sleep(nanoseconds: waitNS)
                        if Task.isCancelled { break }
                        if await musePageState() != .muse {
                            resubmitFailureReason = "send-not-executed"
                            break
                        }
                        let buttonOnly = idx < waitScheduleNS.count - 1
                        let rjson = await evaluateToString(
                            ChatInjector.resubmitJS(needle: text, buttonOnly: buttonOnly), timeout: 5)
                        guard let rjson,
                              let resub = try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self,
                                                                    from: Data(rjson.utf8)) else {
                            resubmitFailureReason = "evaluate-failed"
                            break
                        }
                        if resub.ok {
                            sendMethod = resub.sendMethod
                            sendExecuted = true
                            break
                        }
                        if resub.reason != "no-send-target" {
                            resubmitFailureReason = (resub.reason == "evaluate-failed")
                                ? "evaluate-failed" : "send-not-executed"
                            break
                        }
                    }
                }
                if !sendExecuted {
                    // テキストは書き込み済みなので、キャンセルや input-mismatch を含め
                    // evaluate-failed 以外は send-not-executed に正規化する
                    // （delivery / relay が未書き込みと誤認して再注入・二重送信しないため）。
                    result = ChatInjector.SendResult(ok: false,
                                                     reason: resubmitFailureReason ?? "send-not-executed",
                                                     inputSelector: outcome.inputSelector,
                                                     candidates: outcome.candidates ?? 0)
                } else {
                    // チャット UI は送信後に非同期で入力欄をクリアする。少し待って事後確認する。
                    if !Task.isCancelled {
                        try? await Task.sleep(nanoseconds: 700_000_000)
                    }
                    if Task.isCancelled {
                        // 送信操作は実行済みなので未書き込み扱い（cancelled）にしない。
                        result = ChatInjector.SendResult(ok: false, reason: "send-not-confirmed",
                                                         sendMethod: sendMethod,
                                                         inputSelector: outcome.inputSelector,
                                                         candidates: outcome.candidates ?? 0)
                    } else if let clearJSON = await evaluateToString(ChatInjector.confirmClearedJS, timeout: 5),
                       let clear = try? JSONDecoder().decode(ChatInjector.ClearCheck.self,
                                                             from: Data(clearJSON.utf8)),
                       clear.present, !clear.empty {
                        result = ChatInjector.SendResult(ok: false, reason: "send-not-confirmed",
                                                         sendMethod: sendMethod,
                                                         inputSelector: outcome.inputSelector,
                                                         candidates: outcome.candidates ?? 0)
                    } else {
                        result = ChatInjector.SendResult(ok: true,
                                                         sendMethod: sendMethod,
                                                         inputSelector: outcome.inputSelector,
                                                         candidates: outcome.candidates ?? 0)
                    }
                }
            }
        } else {
            result = ChatInjector.SendResult(ok: false, reason: "evaluate-failed")
        }
        return result
    }

    /// 注入先のページ状態。WKWebView.url は読み込み方式によっては baseURL を反映
    /// しないことがあるため、その場合はページ側の location で確認する。
    /// delivery ループからも呼ぶため、location の取得にタイムアウトを付ける
    /// （取得できなければ host-unknown = 再試行対象）。
    private func musePageState() async -> MusePageCheck {
        if isMuseHost(webView.url?.host) { return .muse }
        return classifyMusePage(href: await evaluateToString("location.href", timeout: 5))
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
