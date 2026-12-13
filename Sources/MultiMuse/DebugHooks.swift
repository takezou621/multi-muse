import AppKit
import os
import WebKit
import MultiMuseCore

/// 起動引数による検証フック（すべて UserDefaults 引数ドメイン経由で渡す）:
/// - -MMSnapshotDir <dir>    : 各ペインの最初の didFinish から 3 秒後に pane{N}.png を保存
/// - -MMQuitAfterSnapshot YES: 4 枚そろったら終了
/// - -MMSelfTest write|read  : データストア分離と永続化の確認（cookie ベース）
/// - -MMSelfTestJS builtin   : モック HTML に対する注入/プローブ/抽出の自己検証
/// - -MMSelfTestDelivery builtin: モックで到達確認ループの時間計測を検証（設計 §7.2）
@MainActor
enum DebugHooks {
    static var snapshotDir: URL?
    static var quitAfterSnapshot = false
    static var selfTestMode: String?
    static var selfTestJSRequested = false
    static var selfTestDeliveryRequested = false
    private static var savedPanes: Set<PaneID> = []
    static let logger = Logger(subsystem: "com.multimuse.app", category: "debug")

    static func configure() {
        let d = UserDefaults.standard
        if let dir = d.string(forKey: "MMSnapshotDir") {
            let url = URL(fileURLWithPath: dir, isDirectory: true)
            try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
            snapshotDir = url
        }
        quitAfterSnapshot = d.bool(forKey: "MMQuitAfterSnapshot")
        selfTestMode = d.string(forKey: "MMSelfTest")
        selfTestJSRequested = d.string(forKey: "MMSelfTestJS") != nil
        selfTestDeliveryRequested = d.string(forKey: "MMSelfTestDelivery") != nil
    }

    static func start(appState: AppState) {
        if let mode = selfTestMode {
            Task { await runSelfTest(mode: mode, appState: appState) }
            return
        }
        if selfTestJSRequested {
            Task { await runSelfTestJS(appState: appState) }
            return
        }
        if selfTestDeliveryRequested {
            Task { await runSelfTestDelivery(appState: appState) }
        }
    }

    static func notifyDidFinish(pane: PaneController) {
        guard let dir = snapshotDir else { return }
        Task { await pane.takeSnapshotOnce(to: dir) }
    }

    static func didSaveSnapshot(paneID: PaneID) {
        savedPanes.insert(paneID)
        logger.info("snapshot saved pane=\(paneID.rawValue) (\(self.savedPanes.count)/4)")
        if savedPanes.count >= PaneID.allCases.count {
            saveWindowChrome()
            if quitAfterSnapshot {
                NSApp.terminate(nil)
            }
        }
    }

    /// screencapture には画面収録権限 (TCC) が必要。権限のない環境でもレイアウトを
    /// 検証できるよう、ウィンドウの chrome（ラベルバー + ブロードキャストバーなど
    /// アプリ内描画のビュー）を cacheDisplay で保存する。WebView 領域はプロセス外
    /// レイヤのため写らない（pane{N}.png がその補完）。
    static func saveWindowChrome() {
        guard let dir = snapshotDir else { return }
        // ポップアップではなくグリッドを host しているウィンドウを明示的に選ぶ
        guard let window = AppState.shared.grid.view.window, window.isVisible,
              let contentView = window.contentView else {
            logger.error("window chrome: grid window not found")
            return
        }
        let bounds = contentView.bounds
        let scale: CGFloat = 2
        guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil,
                                         pixelsWide: Int(bounds.width * scale),
                                         pixelsHigh: Int(bounds.height * scale),
                                         bitsPerSample: 8, samplesPerPixel: 4,
                                         hasAlpha: true, isPlanar: false,
                                         colorSpaceName: .deviceRGB,
                                         bytesPerRow: 0, bitsPerPixel: 0) else { return }
        rep.size = bounds.size
        contentView.cacheDisplay(in: bounds, to: rep)
        if let png = rep.representation(using: .png, properties: [:]) {
            try? png.write(to: dir.appendingPathComponent("window-chrome.png"))
            logger.info("window chrome saved")
        }
    }

    // MARK: - Cookie-based store isolation self test

    static func runSelfTest(mode: String, appState: AppState) async {
        if mode == "write" {
            for pane in appState.panes {
                guard let cookie = HTTPCookie(properties: [
                    .domain: "selftest.multimuse.invalid",
                    .path: "/",
                    .name: "mm",
                    .value: "p\(pane.config.id.rawValue)",
                    .expires: Date().addingTimeInterval(86_400),
                ]) else { continue }
                await setCookie(cookie, store: WebViewFactory.dataStore(for: pane.config))
            }
            print("SELFTEST write done")
            logger.info("selftest write done")
            NSApp.terminate(nil)
            return
        }
        if mode == "read" {
            let ids: [UUID] = await withCheckedContinuation { continuation in
                WKWebsiteDataStore.fetchAllDataStoreIdentifiers { continuation.resume(returning: $0) }
            }
            var results: [[String: Any]] = []
            var allOK = true
            for pane in appState.panes {
                let cookies: [HTTPCookie] = await withCheckedContinuation { continuation in
                    WebViewFactory.dataStore(for: pane.config).httpCookieStore.getAllCookies {
                        continuation.resume(returning: $0)
                    }
                }
                let mine = cookies.filter { $0.name == "mm" }
                let expected = "p\(pane.config.id.rawValue)"
                let ok = mine.count == 1 && mine[0].value == expected
                allOK = allOK && ok
                results.append(["pane": pane.config.id.rawValue, "ok": ok,
                                "values": mine.map { $0.value }])
                print("SELFTEST read pane\(pane.config.id.rawValue): \(ok ? "OK" : "FAIL") \(mine.map { $0.value })")
            }
            let expectedIDs = Set(PaneConfig.all.map { $0.dataStoreID })
            let idsOK = expectedIDs.isSubset(of: Set(ids))
            allOK = allOK && idsOK
            print("SELFTEST dataStoreIdentifiers: \(idsOK ? "OK" : "FAIL") count=\(ids.count)")
            if let dir = snapshotDir {
                let payload: [String: Any] = ["panes": results, "identifiersOK": idsOK, "allOK": allOK]
                if let data = try? JSONSerialization.data(withJSONObject: payload, options: [.prettyPrinted]) {
                    try? data.write(to: dir.appendingPathComponent("selftest.json"))
                }
            }
            // テスト用 cookie を削除してから終了
            for pane in appState.panes {
                let store = WebViewFactory.dataStore(for: pane.config)
                let cookies: [HTTPCookie] = await withCheckedContinuation { continuation in
                    store.httpCookieStore.getAllCookies { continuation.resume(returning: $0) }
                }
                for cookie in cookies where cookie.name == "mm"
                     && cookie.domain.contains("selftest.multimuse.invalid") {
                    await deleteCookie(cookie, store: store)
                }
            }
            exit(allOK ? 0 : 1)
        }
        logger.error("unknown MMSelfTest mode: \(mode)")
        exit(2)
    }

    private static func setCookie(_ cookie: HTTPCookie, store: WKWebsiteDataStore) async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            store.httpCookieStore.setCookie(cookie) { continuation.resume() }
        }
    }

    private static func deleteCookie(_ cookie: HTTPCookie, store: WKWebsiteDataStore) async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            store.httpCookieStore.delete(cookie) { continuation.resume() }
        }
    }

    // MARK: - JS mock self test

    /// モック HTML を pane1 の WebView に読み込み、実際の注入/プローブ/抽出 JS を実行して
    /// PASS/FAIL を出力し、成功なら 0、失敗なら 1 で終了する。
    static func runSelfTestJS(appState: AppState) async {
        let pane = appState.panes[0]
        var pass = 0
        var fail = 0

        func check(_ name: String, _ cond: Bool, _ detail: String = "") {
            if cond {
                pass += 1
                print("SELFTEST-JS \(name): PASS")
            } else {
                fail += 1
                print("SELFTEST-JS \(name): FAIL (\(detail))")
            }
        }

        /// 固定スリープではなく、目的の DOM 状態になるまでポーリングする（起動時の
        /// 4 ペイン同時読み込みでモックの commit が遅れることがあるため）。
        func waitFor(_ pane: PaneController, timeoutNanos: UInt64, ready: (PaneProbeSignals) -> Bool) async -> Bool {
            let deadline = Date().addingTimeInterval(Double(timeoutNanos) / 1_000_000_000)
            while Date() < deadline {
                if let json = await pane.evaluateToString(PaneStateProbe.jsSource),
                   let signals = PaneStateProbe.decode(json), ready(signals) {
                    return true
                }
                try? await Task.sleep(nanoseconds: 250_000_000)
            }
            return false
        }

        // 1. 標準モックを読み込み、チャット入力欄が出るまで待つ。
        //    baseURL を muse.ai にして、実アプリと同じ「muse.ai ページ」の前提を揃える
        //    （注入は muse.ai ホストに対してのみ許可されるため）。
        await pane.webView.loadHTMLString(MockChatHTML.standard, baseURL: URL(string: "https://muse.ai/mock-standard")!)
        let inputReady = await waitFor(pane, timeoutNanos: 8_000_000_000) {
            $0.chatInputPresent && $0.url.contains("mock-standard")
        }
        check("mock-loaded", inputReady, "チャット入力欄が見つかりません")

        // 2. 初期状態は入力待ち
        let s1 = await pane.probeState()
        check("probe-idle", s1 == .idle, "got \(s1?.rawValue ?? "nil")")

        // 3. 注入（テキストが入力欄に載り、送信ボタンが押される）
        let text = "セルフテスト送信メッセージ"
        let injected = await pane.injectText(text)
        check("inject-ok", injected.ok, injected.reason ?? "")
        let sent = await pane.evaluateToString("window.__lastSent || ''")
        check("injected-text", sent == text, "got \(sent ?? "nil")")

        // 4. 送信直後は生成中（停止ボタン表示）
        let generatingReady = await waitFor(pane, timeoutNanos: 3_000_000_000) { $0.stopButton }
        let s2 = await pane.probeState()
        check("probe-generating", generatingReady && s2 == .generating, "got \(s2?.rawValue ?? "nil")")

        // 5. 生成完了後は入力待ち（停止ボタンが消えるまで待つ）
        let idleReady = await waitFor(pane, timeoutNanos: 5_000_000_000) { !$0.stopButton && $0.chatInputPresent }
        let s3 = await pane.probeState()
        check("probe-idle-after", idleReady && s3 == .idle, "got \(s3?.rawValue ?? "nil")")

        // 6. 抽出（直近のアシスタント応答）
        let extracted = await pane.extractLatestResponse()
        let gotText = extracted.text.map { String($0.prefix(80)) } ?? extracted.reason ?? "nil"
        check("extract", extracted.ok && (extracted.text ?? "").contains("MOCK_REPLY: セルフテスト送信メッセージ"),
              "got \(gotText)")

        // 7. 抽出の優先度: 文書後方の低優先度セレクタ要素やボタンではなく、
        //    高優先度セレクタの応答本文を選ぶ
        await pane.webView.loadHTMLString(MockChatHTML.priorityVariant, baseURL: URL(string: "https://muse.ai/mock-priority")!)
        var prio: ExtractionResult?
        var lastAttempt: ExtractionResult?
        let prioDeadline = Date().addingTimeInterval(8)
        while Date() < prioDeadline {
            let r = await pane.extractLatestResponse()
            lastAttempt = r
            if r.ok && r.text == "優先度検証: 高優先度セレクタの応答。" {
                prio = r
                break
            }
            try? await Task.sleep(nanoseconds: 250_000_000)
        }
        let detail = prio ?? lastAttempt
        check("extract-priority", prio != nil,
              "got \((detail?.text ?? detail?.reason ?? "nil").prefix(40))")

        // 8. 状態トラップ: stop を含む無関係ラベル・Confirm password 等のダイアログ・
        //    非可視 thinking 標識のいずれも idle 判定を崩さない
        await pane.webView.loadHTMLString(MockChatHTML.stateTrapVariant, baseURL: URL(string: "https://muse.ai/mock-trap")!)
        let trapReady = await waitFor(pane, timeoutNanos: 8_000_000_000) {
            $0.chatInputPresent && $0.url.contains("mock-trap")
        }
        let trapState = await pane.probeState()
        check("probe-traps-idle", trapReady && trapState == .idle, "got \(trapState?.rawValue ?? "nil")")

        // 9. 承認ダイアログの正例（確定語そのもののボタン）
        await pane.webView.loadHTMLString(MockChatHTML.stateApprovalVariant, baseURL: URL(string: "https://muse.ai/mock-approval")!)
        let apprReady = await waitFor(pane, timeoutNanos: 8_000_000_000) {
            $0.chatInputPresent && $0.url.contains("mock-approval")
        }
        let apprState = await pane.probeState()
        check("probe-approval", apprReady && apprState == .approvalWaiting, "got \(apprState?.rawValue ?? "nil")")

        // 10. 英語の Stop ボタン（語境界一致の正例）
        await pane.webView.loadHTMLString(MockChatHTML.stateGeneratingVariant, baseURL: URL(string: "https://muse.ai/mock-gen")!)
        let genReady = await waitFor(pane, timeoutNanos: 8_000_000_000) {
            $0.chatInputPresent && $0.stopButton && $0.url.contains("mock-gen")
        }
        let genState = await pane.probeState()
        check("probe-generating-en", genReady && genState == .generating, "got \(genState?.rawValue ?? "nil")")

        // 11. 未ログイン風モック
        await pane.webView.loadHTMLString(MockChatHTML.loginVariant, baseURL: URL(string: "https://muse.ai/mock-login")!)
        let loginReady = await waitFor(pane, timeoutNanos: 8_000_000_000) {
            $0.loginForm && $0.url.contains("mock-login")
        }
        let s4 = await pane.probeState()
        check("probe-loggedout", loginReady && s4 == .loggedOut, "got \(s4?.rawValue ?? "nil")")

        let total = pass + fail
        print("SELFTEST-JS SUMMARY pass=\(pass) fail=\(fail) total=\(total)")
        exit(fail == 0 ? 0 : 1)
    }

    // MARK: - Delivery loop timing self test（設計 §7.2）

    private static let deliveryScenarios: [[String]] = [
        ["normal", "drop-first", "ignore-first-click", "late-render"],
        ["no-render", "late-composer", "silent", "no-submit"],
        ["approval", "login"],
    ]

    /// モックで到達確認ループを実時間（本番と同じ DeliveryTiming）で走らせ、
    /// t_appear / t_react / t_final と合否を出力する。4 ペイン × 3 バッチ。
    static func runSelfTestDelivery(appState: AppState) async {
        let coordination = appState.coordination
        let timing = DeliveryTiming.standard
        let text = "【multi-muse 到達確認セルフテスト】このメッセージには「OK」とだけ返答してください。"
        var notifications: [(String, String)] = []
        coordination.notifySink = { title, body in notifications.append((title, body)) }

        var pass = 0
        var fail = 0
        var failedModes: [String] = []

        func judge(_ mode: String, snapshot: Delivery.Snapshot?, sendCount: Int, notified: Bool) -> Bool {
            guard let s = snapshot else { return false }
            let tAppear = s.tAppear ?? TimeInterval(99)
            let tReact = s.tReact ?? TimeInterval(99)
            switch mode {
            case "normal":
                return s.phase == .delivered && s.attempts == 1 && sendCount == 1
                    && tAppear <= 3 && tReact <= 5
            case "drop-first":
                return s.phase == .delivered && s.attempts == 2 && sendCount == 2 && tReact <= 20
            case "ignore-first-click":
                return s.phase == .delivered && s.attempts == 1 && s.resubmits == 1
                    && sendCount == 1 && tReact <= 10
            case "late-render":
                return s.phase == .delivered && s.attempts == 1 && tAppear >= 6 && tAppear <= 8
            case "no-render":
                return s.phase == .delivered && s.attempts == 1 && !s.appearanceVerified
            case "late-composer":
                return s.phase == .delivered && tReact <= 16
            case "silent":
                return s.phase == .undelivered && s.issue == .noReaction && s.attempts == 1
                    && s.elapsed <= 56 && notified
            case "no-submit":
                return s.phase == .undelivered
                    && (s.issue == .sendNotConfirmed || s.issue == .sendButtonMissing)
                    && sendCount == 0 && s.elapsed <= 56 && notified
            case "approval":
                return s.phase == .undelivered && s.issue == .approvalWaiting && s.attempts == 0
                    && s.elapsed <= 56 && notified
            case "login":
                return s.phase == .undelivered && s.issue == .loggedOut && s.attempts == 0
                    && s.elapsed <= 56 && notified
            default:
                return false
            }
        }

        for batch in deliveryScenarios {
            // モックを読み込み、各ペインが目的の状態になるまで待つ
            for (index, mode) in batch.enumerated() {
                let pane = appState.panes[index]
                if mode == "login" {
                    await pane.webView.loadHTMLString(MockChatHTML.loginVariant,
                                                      baseURL: URL(string: "https://muse.ai/mock-delivery-login")!)
                } else {
                    await pane.webView.loadHTMLString(MockChatHTML.deliveryVariant,
                                                      baseURL: URL(string: "https://muse.ai/mock-delivery?mode=\(mode)")!)
                }
            }
            let readyDeadline = Date().addingTimeInterval(15)
            var ready = false
            while Date() < readyDeadline {
                var allReady = true
                for (index, mode) in batch.enumerated() {
                    let pane = appState.panes[index]
                    guard let json = await pane.evaluateToString(PaneStateProbe.jsSource),
                          let signals = PaneStateProbe.decode(json),
                          signals.url.contains("mock-delivery") else {
                        allReady = false
                        break
                    }
                    switch mode {
                    case "approval":
                        if !signals.approvalDialog { allReady = false }
                    case "login":
                        if !signals.loginForm { allReady = false }
                    case "late-composer":
                        break   // 初期は入力欄なし。ページが読めていれば良い
                    default:
                        if !signals.chatInputPresent { allReady = false }
                    }
                    if !allReady { break }
                }
                if allReady { ready = true; break }
                try? await Task.sleep(nanoseconds: 250_000_000)
            }
            if !ready {
                var urls: [String] = []
                for pane in appState.panes {
                    urls.append(await pane.evaluateToString("location.href") ?? "eval-failed")
                }
                print("SELFTEST-DELIVERY mock-not-ready urls=\(urls)")
                for mode in batch {
                    fail += 1
                    failedModes.append(mode)
                    print("SELFTEST-DELIVERY \(mode) outcome=<mock-not-ready> FAIL")
                }
                continue
            }

            // 本番と同じ入口（DeliveryCoordinator）で delivery を開始する
            for (index, _) in batch.enumerated() {
                let pane = appState.panes[index]
                _ = coordination.deliveries.start(pane: pane, text: text,
                                                  origin: .broadcast, requireEmptyInput: false)
            }

            // 終端待ち（deadline 55 秒 + ループ遅延の余裕）
            let finishDeadline = Date().addingTimeInterval(timing.deadline + 8)
            while Date() < finishDeadline {
                let done = batch.enumerated().allSatisfy { entry in
                    let snapshot = coordination.deliveries.deliveries[appState.panes[entry.offset].config.id]
                    return snapshot?.phase.isRunning == false
                }
                if done { break }
                try? await Task.sleep(nanoseconds: 500_000_000)
            }

            // 集計
            for (index, mode) in batch.enumerated() {
                let pane = appState.panes[index]
                let snapshot = coordination.deliveries.deliveries[pane.config.id]
                let sendCountRaw = await pane.evaluateToString("String(window.__sendCount || 0)", timeout: 5)
                let sendCount = Int(sendCountRaw ?? "0") ?? 0
                let notified = notifications.contains { title, _ in
                    title == "\(pane.config.label) 未達"
                }
                let outcome = snapshot?.phase == .delivered ? "delivered"
                    : (snapshot?.phase == .undelivered ? "undelivered" : "timeout")
                let ok = judge(mode, snapshot: snapshot, sendCount: sendCount, notified: notified)
                if ok { pass += 1 } else { fail += 1; failedModes.append(mode) }
                print("SELFTEST-DELIVERY \(mode) outcome=\(outcome) issue=\(snapshot?.issue?.rawValue ?? "-") "
                    + "attempts=\(snapshot?.attempts ?? -1) resubmits=\(snapshot?.resubmits ?? -1) "
                    + "sendCount=\(sendCount) "
                    + "t_appear=\(snapshot?.tAppear.map { String(format: "%.1f", $0) } ?? "-") "
                    + "t_react=\(snapshot?.tReact.map { String(format: "%.1f", $0) } ?? "-") "
                    + "t_final=\(snapshot.map { String(format: "%.1f", $0.elapsed) } ?? "-") "
                    + "notified=\(notified) \(ok ? "PASS" : "FAIL")")
            }
        }
        print("SELFTEST-DELIVERY SUMMARY pass=\(pass) fail=\(fail) total=\(pass + fail)")
        if !failedModes.isEmpty {
            print("SELFTEST-DELIVERY FAILED: \(failedModes.joined(separator: ","))")
        }
        exit(fail == 0 ? 0 : 1)
    }
}
