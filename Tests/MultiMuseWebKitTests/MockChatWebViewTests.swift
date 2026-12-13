import XCTest
import WebKit
import MultiMuseCore

/// モック HTML を実際の WKWebView に読み込み、アプリが使う注入 / プローブ / 抽出 JS を
/// そのまま実行して検証する。swift test 環境で WKWebView が動かない場合は
/// `-MMSelfTestJS builtin`（アプリ起動引数）が正本の検証になる。
@MainActor
final class MockChatWebViewTests: XCTestCase {

    private func eval(_ webView: WKWebView, _ js: String,
                      completion: @escaping (String?) -> Void) {
        webView.evaluateJavaScript(js) { result, _ in
            completion(result as? String)
        }
    }

    func testInjectionProbeExtractionOnMockPage() {
        let done = expectation(description: "mock sequence")
        var probeIdleOK = false
        var injectOK = false
        var clearedOK = false
        var sentTextOK = false
        var generatingOK = false
        var idleAfterOK = false
        var extractOK = false
        var logoutOK = false
        var lastFailure = ""

        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let text = "テスト送信メッセージ"

        webView.loadHTMLString(MockChatHTML.standard, baseURL: nil)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
            // 1) 初期状態 → idle
            self.eval(webView, PaneStateProbe.jsSource) { json in
                if let json, let signals = PaneStateProbe.decode(json) {
                    probeIdleOK = PaneStateProbe.map(signals) == .idle
                } else { lastFailure = "probe1" }
                // 2) 注入（アプリ本体と同じ 2 フェーズ: 注入 → 事後確認）
                self.eval(webView, ChatInjector.js(text: text)) { inj in
                    if let inj,
                       let outcome = try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self,
                                                               from: Data(inj.utf8)) {
                        injectOK = outcome.ok && outcome.sendExecuted == true
                        if !injectOK { lastFailure = "inject: \(outcome.reason ?? "?")" }
                    } else { lastFailure = "inject-eval" }
                    // 3) 送信後、入力欄がクリアされたか（アプリと同じ 700ms 待ち）
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) {
                        self.eval(webView, ChatInjector.confirmClearedJS) { clearJSON in
                            if let clearJSON,
                               let clear = try? JSONDecoder().decode(ChatInjector.ClearCheck.self,
                                                                     from: Data(clearJSON.utf8)) {
                                clearedOK = !clear.present || clear.empty
                                if !clearedOK { lastFailure = "clear-check: \(clear)" }
                            } else { lastFailure = "clear-eval" }
                            // 4) テキストがモックの送信ハンドラに届いたか
                            self.eval(webView, "window.__lastSent || ''") { sent in
                                sentTextOK = (sent == text)
                                // 5) 送信直後 → generating（停止ボタン表示）
                                DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) {
                                    self.eval(webView, PaneStateProbe.jsSource) { json2 in
                                        if let json2, let signals = PaneStateProbe.decode(json2) {
                                            generatingOK = PaneStateProbe.map(signals) == .generating
                                        } else { lastFailure = "probe2" }
                                        // 6) 生成完了後 → idle
                                        DispatchQueue.main.asyncAfter(deadline: .now() + 2.6) {
                                            self.eval(webView, PaneStateProbe.jsSource) { json3 in
                                                if let json3, let signals = PaneStateProbe.decode(json3) {
                                                    idleAfterOK = PaneStateProbe.map(signals) == .idle
                                                } else { lastFailure = "probe3" }
                                                // 7) 直近応答の抽出
                                                self.eval(webView, ResponseExtractor.jsSource) { ex in
                                                    if let ex, let result = ResponseExtractor.parse(ex) as ExtractionResult? {
                                                        extractOK = result.ok && (result.text?.contains("MOCK_REPLY: \(text)") ?? false)
                                                        if !extractOK { lastFailure = "extract: \(result.text ?? result.reason ?? "?")" }
                                                    } else { lastFailure = "extract-eval" }
                                                    // 8) 未ログイン風モック → loggedOut
                                                    webView.loadHTMLString(MockChatHTML.loginVariant, baseURL: nil)
                                                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                                                        self.eval(webView, PaneStateProbe.jsSource) { json4 in
                                                            if let json4, let signals = PaneStateProbe.decode(json4) {
                                                                logoutOK = PaneStateProbe.map(signals) == .loggedOut
                                                            } else { lastFailure = "probe4" }
                                                            done.fulfill()
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        wait(for: [done], timeout: 30)
        XCTAssertTrue(probeIdleOK, "初期状態は idle（失敗: \(lastFailure)）")
        XCTAssertTrue(injectOK, "注入が成功する（\(lastFailure)）")
        XCTAssertTrue(clearedOK, "送信後に入力欄がクリアされる（\(lastFailure)）")
        XCTAssertTrue(sentTextOK, "注入テキストがモックに届く")
        XCTAssertTrue(generatingOK, "送信直後は generating")
        XCTAssertTrue(idleAfterOK, "生成完了後は idle")
        XCTAssertTrue(extractOK, "直近応答を抽出できる（\(lastFailure)）")
        XCTAssertTrue(logoutOK, "ログインフォームは loggedOut")
    }

    // MARK: - 状態プローブの誤検知トラップ（M3）

    /// モックページを読み、chatInputPresent が出るまでポーリングしてから 1 回プローブする。
    private func probeState(of webView: WKWebView, html: String, timeout: TimeInterval = 8) async throws -> PaneState? {
        webView.loadHTMLString(html, baseURL: nil)
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if let json = try await webView.evaluateJavaScript(PaneStateProbe.jsSource) as? String,
               let signals = PaneStateProbe.decode(json),
               signals.chatInputPresent || signals.loginForm {
                return PaneStateProbe.map(signals)
            }
            try await Task.sleep(nanoseconds: 250_000_000)
        }
        return nil
    }

    func testProbeIgnoresTrapElements() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let state = try await probeState(of: webView, html: MockChatHTML.stateTrapVariant)
        XCTAssertEqual(state, .idle,
                       "stop を含む無関係ラベル・Confirm password 等のダイアログ・非可視 thinking では idle のまま")
    }

    func testProbeDetectsApprovalDialogWithExactLabels() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let state = try await probeState(of: webView, html: MockChatHTML.stateApprovalVariant)
        XCTAssertEqual(state, .approvalWaiting, "確定語そのもののボタンは承認待ちとして検出する")
    }

    func testProbeDetectsEnglishStopButtonByWordBoundary() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let state = try await probeState(of: webView, html: MockChatHTML.stateGeneratingVariant)
        XCTAssertEqual(state, .generating, "\\bstop\\b は Stop ボタンに一致する")
    }

    // MARK: - 抽出のセレクタ優先度（H2）

    func testExtractorRespectsSelectorPriority() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        webView.loadHTMLString(MockChatHTML.priorityVariant, baseURL: nil)
        var json: String?
        let deadline = Date().addingTimeInterval(8)
        while Date() < deadline, json == nil {
            if let raw = try await webView.evaluateJavaScript(ResponseExtractor.jsSource) as? String {
                let r = ResponseExtractor.parse(raw)
                if r.ok {
                    json = raw
                    XCTAssertEqual(r.text, "優先度検証: 高優先度セレクタの応答。",
                                   "文書後方の低優先度セレクタ要素ではなく、高優先度セレクタの応答を選ぶ")
                }
            }
            if json == nil {
                try await Task.sleep(nanoseconds: 250_000_000)
            }
        }
        XCTAssertNotNil(json, "抽出に成功すること")
    }

    /// 緩い高優先度セレクタがスレッドラッパーに一致しても、内側の具体的な応答が
    /// 優先される（祖先のラッパーは包含フィルタで落とす）。
    func testExtractorDropsWrapperAncestors() async throws {
        let got = try await extractFromMock(MockChatHTML.wrapperVariant)
        XCTAssertEqual(got, "WRAPPER_TEST: 応答本文。",
                       "ラッパー（タイムスタンプ込み）ではなく内側の応答本文を返す")
    }

    /// 同じメッセージ内の名前ラベル（同じ緩いセレクタに一致）ではなく本文を返す（N1）。
    func testExtractorPrefersBodyOverNestedLabel() async throws {
        let got = try await extractFromMock(MockChatHTML.nestedLabelVariant)
        XCTAssertEqual(got, "NESTED_TEST: 本文です。", "アシスタント名ラベル \"Muse\" ではなく本文を返す")
    }

    /// 古いメッセージの高優先度要素より、最新メッセージの応答を返す（N1）。
    func testExtractorPrefersLatestMessageOverOlderHighPriority() async throws {
        let got = try await extractFromMock(MockChatHTML.latestMessageVariant)
        XCTAssertEqual(got, "LATEST_TEST: 新しい応答。", "古い data-role 応答ではなく最新メッセージの本文を返す")
    }

    /// モックを読み、抽出が成功するまでポーリングしてテキスト（失敗時は "reason:<理由>"）を返す。
    private func extractFromMock(_ html: String, timeout: TimeInterval = 8) async throws -> String? {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        webView.loadHTMLString(html, baseURL: nil)
        var last: String?
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if let raw = try await webView.evaluateJavaScript(ResponseExtractor.jsSource) as? String {
                let r = ResponseExtractor.parse(raw)
                if r.ok { return r.text }
                last = "reason:\(r.reason ?? "nil")"
            }
            try await Task.sleep(nanoseconds: 250_000_000)
        }
        return last
    }

    // MARK: - WKDownload 実ダウンロード（H1）

    /// WebDelegate と同じ委譲経路でダウンロードを起こし、DownloadNaming の宛先決定を
    /// 実際の WKDownload で検証するハーネス。
    @MainActor
    private final class DownloadHarness: NSObject, WKNavigationDelegate, WKDownloadDelegate {
        let directory: URL
        let preCreate: Bool
        private(set) var failed = false
        var onFinish: (() -> Void)?
        var onFail: ((Error) -> Void)?
        private var download: WKDownload?

        init(directory: URL, preCreate: Bool) {
            self.directory = directory
            self.preCreate = preCreate
        }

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
            decisionHandler(navigationResponse.canShowMIMEType ? .allow : .download)
        }

        func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
            self.download = download
            download.delegate = self
        }

        func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
            self.download = download
            download.delegate = self
        }

        func download(_ download: WKDownload,
                      decideDestinationUsing response: URLResponse,
                      suggestedFilename: String,
                      completionHandler: @escaping (URL?) -> Void) {
            let destination = DownloadNaming.uniqueDestination(in: directory, suggested: suggestedFilename) {
                FileManager.default.fileExists(atPath: $0.path)
            }
            // H1 の負例: 宛先を先に作ると WKDownload が失敗する挙動を再現する。
            if preCreate {
                FileManager.default.createFile(atPath: destination.path, contents: nil)
            }
            completionHandler(destination)
        }

        func downloadDidFinish(_ download: WKDownload) {
            onFinish?()
        }

        func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
            failed = true
            onFail?(error)
        }
    }

    /// data: URL への <a download> クリックで実際に WKDownload を走らせる。
    private func runMockDownload(payload: String, suggestedName: String, preCreate: Bool) async throws
        -> (failed: Bool, files: [String: String]) {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("mm-dl-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let b64 = Data(payload.utf8).base64EncodedString()
        let html = """
        <!doctype html><html><body>
        <a id="dl" href="data:text/plain;base64,\(b64)" download="\(suggestedName)">download</a>
        <script>document.getElementById('dl').click();</script>
        </body></html>
        """
        let harness = DownloadHarness(directory: dir, preCreate: preCreate)
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 400, height: 300))
        webView.navigationDelegate = harness
        let ended = expectation(description: "download ended")
        harness.onFinish = { ended.fulfill() }
        harness.onFail = { _ in ended.fulfill() }
        webView.loadHTMLString(html, baseURL: nil)
        await fulfillment(of: [ended], timeout: 15)

        var files: [String: String] = filesIn(dir)
        return (harness.failed, files)
    }

    /// 非同期コンテキストから NSEnumerator を直接回さないための同期ヘルパ。
    private nonisolated func filesIn(_ dir: URL) -> [String: String] {
        var files: [String: String] = [:]
        if let enumerator = FileManager.default.enumerator(at: dir, includingPropertiesForKeys: nil) {
            for case let url as URL in enumerator {
                files[url.lastPathComponent] = try? String(contentsOf: url, encoding: .utf8)
            }
        }
        return files
    }

    func testDownloadSucceedsWithFreshDestination() async throws {
        let result = try await runMockDownload(payload: "WKDownload mock payload",
                                               suggestedName: "report.txt", preCreate: false)
        XCTAssertFalse(result.failed, "既存ファイルのない宛先ではダウンロードが成功する")
        XCTAssertEqual(result.files.count, 1, "ファイルは 1 つだけ作られる: \(result.files)")
        XCTAssertEqual(result.files.values.first, "WKDownload mock payload")
    }

    func testDownloadFailsWhenDestinationPreExists() async throws {
        let result = try await runMockDownload(payload: "WKDownload mock payload",
                                               suggestedName: "report.txt", preCreate: true)
        XCTAssertTrue(result.failed, "先にファイルを作った宛先では WKDownload が失敗する（H1 の原因挙動）")
    }

    // MARK: - Delivery probe / resubmit（到達確認、設計 §7.1）

    /// モックを読み、delivery probe が ok かつ入力欄ありを返すまでポーリングして結果を返す
    /// （macOS 版の probe に host ガードはなく、読み込み前でも ok を返すため）。
    private func deliveryProbe(_ webView: WKWebView, needle: String,
                               timeout: TimeInterval = 8) async throws -> DeliveryProbeResult? {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if let json = try await webView.evaluateJavaScript(DeliveryProbe.js(needle: needle)) as? String,
               let result = DeliveryProbeResult.decode(json), result.ok, result.inputPresent {
                return result
            }
            try await Task.sleep(nanoseconds: 250_000_000)
        }
        return nil
    }

    /// input にテキストを入れるだけの補助（送信はしない）。
    private func setInputValue(_ webView: WKWebView, _ value: String) async throws {
        let literal = ChatInjector.jsonLiteral(value)
        _ = try await webView.evaluateJavaScript(
            "document.getElementById('input').value = \(literal); 'ok'")
    }

    private func loadDeliveryVariant(_ webView: WKWebView, mode: String) {
        webView.loadHTMLString(MockChatHTML.deliveryVariant,
                               baseURL: URL(string: "https://muse.ai/mock-delivery?mode=\(mode)")!)
    }

    /// 送信前は userMatches=0、送信後は 1 になること。userTotal（強い階層が捉えた
    /// ユーザー発言の総数、needle と無関係）もそれに沿って 0 → 1 になること。
    /// detectorBlind の絞り込み（N2）の前提になる値。
    func testDeliveryProbeCountsUserMessageBeforeAndAfterSend() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let text = "到達確認テストの送信文です"
        loadDeliveryVariant(webView, mode: "normal")
        let before = try await deliveryProbe(webView, needle: text)
        XCTAssertEqual(before?.userMatches, 0, "送信前はユーザー発言がない")
        XCTAssertEqual(before?.userTotal, 0, "送信前は強い階層のユーザー発言が 0")
        XCTAssertEqual(before?.assistantCount, 0)

        _ = try await webView.evaluateJavaScript(ChatInjector.js(text: text))
        let after = try await deliveryProbe(webView, needle: text)
        XCTAssertEqual(after?.userMatches, 1, "送信後は #chat にユーザー発言が出る")
        XCTAssertEqual(after?.userTotal, 1, "強い階層のユーザー発言の総数も 1 になる")
        XCTAssertEqual(after?.tier, "user")
    }

    /// アシスタント返答（MOCK_REPLY エコーを含む）は userMatches / looseMatches に数えないこと。
    /// アシスタント要素そのもの（子要素を持たない textContent のエコー）も弱い階層から除外する。
    func testDeliveryProbeDoesNotCountAssistantEcho() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let text = "到達確認テストの送信文です"
        loadDeliveryVariant(webView, mode: "normal")
        let before = try await deliveryProbe(webView, needle: text)
        XCTAssertEqual(before?.userMatches, 0)
        _ = try await webView.evaluateJavaScript(ChatInjector.js(text: text))
        // 返答（送信文を含む MOCK_REPLY）が出そろうまで待つ（停止 2 秒 + 返答描画）
        try await Task.sleep(nanoseconds: 3_400_000_000)
        let after = try await deliveryProbe(webView, needle: text)
        XCTAssertEqual(after?.userMatches, 1, "アシスタント要素の中の送信文は数えない")
        XCTAssertEqual(after?.looseMatches, 0, "アシスタント要素そのものも弱い階層で数えない")
        XCTAssertEqual(after?.userTotal, 1, "userTotal にアシスタント返答は数えない")
        XCTAssertEqual(after?.assistantCount, 1, "アシスタント返答は assistantCount で見える")
        XCTAssertNotEqual(after?.lastAssistantSig, "", "最後のアシスタント要素の指紋が取れる")
    }

    /// blockquote で描画された転送文（> が消える）に弱い階層で一致すること。
    func testDeliveryProbeMatchesBlockquoteRenderedRelay() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let needle = "転送テスト用の長めの本文です。引用された回答の一行目。"
        let html = """
        <!doctype html><html lang="ja"><body>
        <div id="chat"><blockquote><p>【転送】1号 の回答（12:00 時点）:<br>\(needle)<br>（以上、1号 から転送）</p></blockquote></div>
        <div id="composer"><textarea id="input"></textarea><button aria-label="送信">送信</button></div>
        </body></html>
        """
        webView.loadHTMLString(html, baseURL: URL(string: "https://muse.ai/mock-blockquote")!)
        let result = try await deliveryProbe(webView, needle: needle)
        XCTAssertEqual(result?.userMatches, 0, "強い階層には一致しない")
        XCTAssertGreaterThanOrEqual(result?.looseMatches ?? 0, 1, "弱い階層（p 要素）に一致する")
        XCTAssertEqual(result?.tier, "loose")
    }

    /// 短い needle は要素全体の指紋と完全一致したときだけ数えること。
    func testDeliveryProbeShortNeedleRequiresExactMatch() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let html = """
        <!doctype html><html lang="ja"><body>
        <div id="chat">
          <div class="user-message">続けてください</div>
          <div class="user-message">続けて</div>
        </div>
        <div id="composer"><textarea id="input"></textarea><button aria-label="送信">送信</button></div>
        </body></html>
        """
        webView.loadHTMLString(html, baseURL: URL(string: "https://muse.ai/mock-short")!)
        let result = try await deliveryProbe(webView, needle: "続けて")
        XCTAssertEqual(result?.userMatches, 1, "部分一致の「続けてください」は数えない")
        XCTAssertEqual(result?.looseMatches, 0, "短い needle は弱い階層を数えない")
    }

    /// 入力欄に注入済みの送信文が残っているとき inputHasNeedle が true になること。
    func testDeliveryProbeDetectsNeedleInInput() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let text = "入力欄に残るテスト文です"
        loadDeliveryVariant(webView, mode: "normal")
        _ = try await deliveryProbe(webView, needle: text)
        try await setInputValue(webView, text)
        let result = try await deliveryProbe(webView, needle: text)
        XCTAssertEqual(result?.inputPresent, true)
        XCTAssertEqual(result?.inputEmpty, false)
        XCTAssertEqual(result?.inputHasNeedle, true, "注入済み・未送信のテキストを見分けられる")
    }

    /// resubmit は書き込まずにクリックだけで送信し、一致しない入力欄では何もしないこと。
    func testResubmitClicksOnlyAndIgnoresMismatch() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let text = "再送クリックのテスト文です"
        loadDeliveryVariant(webView, mode: "normal")
        _ = try await deliveryProbe(webView, needle: text)
        try await setInputValue(webView, text)
        let js = ChatInjector.resubmitJS(needle: text)
        let json = try await webView.evaluateJavaScript(js) as? String
        let outcome = json.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(outcome?.ok, true, "一致する入力欄に対してクリックで送信する")
        XCTAssertEqual(outcome?.sendMethod, "button")
        // モックの受理確認（0.7 秒待って入力欄がクリアされる）
        try await Task.sleep(nanoseconds: 700_000_000)
        let count = try await webView.evaluateJavaScript("window.__sendCount || 0") as? Int
        XCTAssertEqual(count, 1, "送信が受理されている")
        let cleared = try await webView.evaluateJavaScript(ChatInjector.confirmClearedJS) as? String
        let clear = cleared.flatMap { try? JSONDecoder().decode(ChatInjector.ClearCheck.self, from: Data($0.utf8)) }
        XCTAssertTrue(clear.map { !$0.present || $0.empty } ?? false, "送信後に入力欄が空になっている")

        // 一致しない入力欄では何もしない
        try await setInputValue(webView, "別の文章に書き換えた")
        let json2 = try await webView.evaluateJavaScript(js) as? String
        let outcome2 = json2.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(outcome2?.ok, false)
        XCTAssertEqual(outcome2?.reason, "input-mismatch")
        let count2 = try await webView.evaluateJavaScript("window.__sendCount || 0") as? Int
        XCTAssertEqual(count2, 1, "書き換えられた入力欄では再送しない")
    }
}
