import AppKit
import os
import WebKit
import MultiMuseCore

/// 起動引数による検証フック（すべて UserDefaults 引数ドメイン経由で渡す）:
/// - -MMSnapshotDir <dir>    : 各ペインの最初の didFinish から 3 秒後に pane{N}.png を保存
/// - -MMQuitAfterSnapshot YES: 4 枚そろったら終了
/// - -MMSelfTest write|read  : データストア分離と永続化の確認（cookie ベース）
/// - -MMSelfTestJS builtin   : モック HTML に対する注入/プローブ/抽出の自己検証
@MainActor
enum DebugHooks {
    static var snapshotDir: URL?
    static var quitAfterSnapshot = false
    static var selfTestMode: String?
    static var selfTestJSRequested = false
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
    }

    static func start(appState: AppState) {
        if let mode = selfTestMode {
            Task { await runSelfTest(mode: mode, appState: appState) }
            return
        }
        if selfTestJSRequested {
            Task { await runSelfTestJS(appState: appState) }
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

        // 1. 標準モックを読み込み、チャット入力欄が出るまで待つ
        await pane.webView.loadHTMLString(MockChatHTML.standard, baseURL: nil)
        let inputReady = await waitFor(pane, timeoutNanos: 8_000_000_000) { $0.chatInputPresent }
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

        // 7. 未ログイン風モック
        await pane.webView.loadHTMLString(MockChatHTML.loginVariant, baseURL: nil)
        let loginReady = await waitFor(pane, timeoutNanos: 8_000_000_000) { $0.loginForm }
        let s4 = await pane.probeState()
        check("probe-loggedout", loginReady && s4 == .loggedOut, "got \(s4?.rawValue ?? "nil")")

        let total = pass + fail
        print("SELFTEST-JS SUMMARY pass=\(pass) fail=\(fail) total=\(total)")
        exit(fail == 0 ? 0 : 1)
    }
}
