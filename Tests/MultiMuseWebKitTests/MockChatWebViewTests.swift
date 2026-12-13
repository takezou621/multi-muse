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

    // MARK: - 長文・改行・レイアウト変化（2026-12-14 回帰）

    private func waitForInput(_ webView: WKWebView, timeout: TimeInterval = 8) async throws {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if let json = try await webView.evaluateJavaScript(PaneStateProbe.jsSource) as? String,
               let signals = PaneStateProbe.decode(json),
               signals.chatInputPresent {
                return
            }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        XCTFail("入力欄が時間内に現れませんでした")
    }

    /// 200 字超・改行を含む長文送信で textarea が伸び、ツールバーが下 72px へ移り、
    /// 送信ボタン出現も 550ms 遅れる React 型コンポーザで確実に送信できること。
    /// ページ上部の Send feedback やサイドバーの Send、Attach/Dictate は誤クリックしない。
    func testLongMultilineSendOnReactComposerWithMovedAndDelayedButton() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let longText = """
        【転送】1号 の回答（長文・改行回帰テスト）:
        > これは200字を超える長文と複数改行を含むメッセージの送信検証です。実機では約80字以上で textarea が縦に伸び、送信ボタンが近傍判定（上下40px）から外れるか出現が遅れて sendNotConfirmed になっていました。
        > 二行目の引用テキストとして、さらに十分な文字数を追加して複数行折り返しとレイアウト切替を確実に発生させます（ABCDE-12345）。
        （以上、1号 から転送）
        """
        XCTAssertGreaterThan(longText.count, 200, "テスト文は 200 字超であること")
        XCTAssertTrue(longText.contains("\n"), "テスト文は改行を含むこと")

        webView.loadHTMLString(MockChatHTML.reactVariant,
                               baseURL: URL(string: "https://muse.ai/mock-react-long")!)
        try await waitForInput(webView)

        let injJSON = try await webView.evaluateJavaScript(ChatInjector.js(text: longText)) as? String
        let inj = injJSON.flatMap { try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(inj?.ok, true)
        XCTAssertEqual(inj?.sendExecuted, false, "非同期レンダリング前は送信未実行を返す")
        XCTAssertEqual(inj?.reason, "no-send-target")

        // PaneController と同じポーリング手順: 途中は buttonOnly で早打ち Enter を防ぐ
        let scheduleNS: [UInt64] = [200_000_000, 300_000_000, 400_000_000, 600_000_000]
        var clicked: ChatInjector.ResubmitOutcome?
        var polls = 0
        for (idx, waitNS) in scheduleNS.enumerated() {
            try await Task.sleep(nanoseconds: waitNS)
            polls += 1
            let buttonOnly = idx < scheduleNS.count - 1
            let rjson = try await webView.evaluateJavaScript(
                ChatInjector.resubmitJS(needle: longText, buttonOnly: buttonOnly)) as? String
            let resub = rjson.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
            if resub?.ok == true {
                clicked = resub
                break
            }
            XCTAssertEqual(resub?.reason, "no-send-target", "ボタン出現前は no-send-target で待ち続ける")
        }

        XCTAssertEqual(clicked?.ok, true, "遅延・位置移動した送信ボタンをポーリングで押せる")
        XCTAssertEqual(clicked?.sendMethod, "button", "Enter フォールバックではなく送信ボタンをクリック")
        XCTAssertGreaterThanOrEqual(polls, 2, "550ms 遅延を複数回ポーリングで拾う")

        let clearJSON = try await webView.evaluateJavaScript(ChatInjector.confirmClearedJS) as? String
        let clear = clearJSON.flatMap { try? JSONDecoder().decode(ChatInjector.ClearCheck.self, from: Data($0.utf8)) }
        XCTAssertEqual(clear?.empty, true, "送信後に入力欄がクリアされている")

        let lastSent = try await webView.evaluateJavaScript("window.__lastSent || ''") as? String
        XCTAssertEqual(lastSent, longText, "200 字超・改行入りの全文が欠損なく送信される")
        let count = try await webView.evaluateJavaScript("window.__sendCount || 0") as? Int
        XCTAssertEqual(count, 1)
        let wrongClick = try await webView.evaluateJavaScript("window.__wrongClick || ''") as? String
        XCTAssertEqual(wrongClick, "", "Attach/Dictate/Send feedback/サイドバー Send を誤クリックしない")

        let probe = try await deliveryProbe(webView, needle: longText)
        XCTAssertEqual(probe?.userMatches, 1, "長文ユーザー発言が delivery probe で検知される")
    }

    /// コンポーザ内に送信ボタンが無いとき、ページ全体の Send feedback・サイドバー Send・
    /// 会話内の Send・Attach/Dictate/Stop へフォールバックして誤クリックしないこと。
    func testNoFallbackToPageWideSendButtons() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let html = """
        <!doctype html>
        <html lang="ja">
        <head><meta charset="utf-8"><style>
        #chat { height: 220px; }
        #composer { padding: 8px; border: 1px solid #ccc; }
        #input { width: 400px; height: 120px; }
        </style></head>
        <body>
        <header><button id="fb" type="button" aria-label="Send feedback">Send feedback</button></header>
        <aside><button id="sb" type="button" aria-label="Send">Send</button></aside>
        <div id="chat">
          <div data-role="assistant" class="markdown-body">
            応答本文 <button id="chat-send" type="button" aria-label="Send">Send</button>
          </div>
        </div>
        <div id="composer">
          <textarea id="input" placeholder="Message"></textarea>
          <button id="attach" type="button" aria-label="Attach file">Attach</button>
          <button id="dictate" type="button" aria-label="Dictate a message">Dictate</button>
          <button id="stop" type="button" aria-label="送信を停止">送信を停止</button>
        </div>
        <script>
        window.__wrong = '';
        ['fb', 'sb', 'chat-send', 'attach', 'dictate', 'stop'].forEach(function(id) {
          document.getElementById(id).addEventListener('click', function() { window.__wrong = id; });
        });
        </script>
        </body></html>
        """
        webView.loadHTMLString(html, baseURL: URL(string: "https://muse.ai/mock-no-send")!)
        try await waitForInput(webView)

        let text = String(repeating: "長文誤クリック防止テスト文章。", count: 16) + "\n2行目の検証テキスト。"
        let injJSON = try await webView.evaluateJavaScript(ChatInjector.js(text: text)) as? String
        let inj = injJSON.flatMap { try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(inj?.ok, true)
        XCTAssertEqual(inj?.sendExecuted, false)
        XCTAssertEqual(inj?.reason, "no-send-target")

        let rjson = try await webView.evaluateJavaScript(
            ChatInjector.resubmitJS(needle: text, buttonOnly: true)) as? String
        let resub = rjson.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(resub?.ok, false)
        XCTAssertEqual(resub?.reason, "no-send-target")

        let wrong = try await webView.evaluateJavaScript("window.__wrong || ''") as? String
        XCTAssertEqual(wrong, "", "無関係ボタンや除外ラベルを一切クリックしない")
    }

    /// 同一コンポーザ内で送信ボタンが textarea の右 120px 超に離れている場合でも
    /// 送信ボタンをクリックし、拡張レイアウト時の diagnoseJS にも含まれること。
    func testSendButtonFarHorizontallyInsideComposerAndDiagnose() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let html = """
        <!doctype html>
        <html lang="ja">
        <head><meta charset="utf-8"><style>
        #composer { display: flex; align-items: flex-end; gap: 12px; padding: 8px; }
        #input { width: 320px; height: 100px; }
        .tool { width: 48px; height: 36px; }
        </style></head>
        <body>
        <header><button id="fb" type="button" aria-label="Send feedback">Send feedback</button></header>
        <div id="composer">
          <div style="display: contents"><textarea id="input" placeholder="Message"></textarea></div>
          <button class="tool" id="attach" type="button" aria-label="Attach file">A</button>
          <button class="tool" id="mode" type="button" aria-label="Mode">M</button>
          <button class="tool" id="dictate" type="button" aria-label="Dictate a message">D</button>
          <button class="tool" id="send" type="button" aria-label="Send message">Send</button>
        </div>
        <script>
        window.__lastSent = '';
        window.__wrong = '';
        ['fb', 'attach', 'mode', 'dictate'].forEach(function(id) {
          document.getElementById(id).addEventListener('click', function() { window.__wrong = id; });
        });
        document.getElementById('send').addEventListener('click', function() {
          var t = document.getElementById('input');
          window.__lastSent = t.value;
          t.value = '';
        });
        </script>
        </body></html>
        """
        webView.loadHTMLString(html, baseURL: URL(string: "https://muse.ai/mock-wide")!)
        try await waitForInput(webView)

        let diagJSON = try await webView.evaluateJavaScript(ChatInjector.diagnoseJS) as? String
        XCTAssertNotNil(diagJSON)
        XCTAssertTrue(diagJSON?.contains("Send message") == true, "diagnose がコンポーザ内の離れた送信ボタンを拾う")
        XCTAssertFalse(diagJSON?.contains("Send feedback") == true, "diagnose がヘッダの Send feedback を拾わない")

        let longText = String(repeating: "横方向ツールバー配置テスト。", count: 18) + "\n改行あり長文。"
        let injJSON = try await webView.evaluateJavaScript(ChatInjector.js(text: longText)) as? String
        let inj = injJSON.flatMap { try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(inj?.ok, true)
        XCTAssertEqual(inj?.sendExecuted, true)
        XCTAssertEqual(inj?.sendMethod, "button")
        let sent = try await webView.evaluateJavaScript("window.__lastSent || ''") as? String
        XCTAssertEqual(sent, longText)
        let wrong = try await webView.evaluateJavaScript("window.__wrong || ''") as? String
        XCTAssertEqual(wrong, "")
    }

    /// P1 回帰: 会話末尾直上（上 20px 以内）・別 form・別入力欄近傍・resend/再送信/送信設定・
    /// inDifferentRegion 両方向（dialog 内入力欄 vs 外部 Send ボタン）を誤クリックせず、
    /// diagnoseJS にも会話・別 form・別入力欄のボタンを拾わないこと。
    func testNoWrongClickNearChatOtherFormOtherInputAndDifferentRegion() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let html = """
        <!doctype html>
        <html lang="ja">
        <head><meta charset="utf-8"><style>
        body { margin: 8px; }
        #chat { margin-bottom: 8px; }
        .assistant-tail { padding: 4px; background: #eee; }
        #other-form { display: inline-flex; gap: 4px; margin-bottom: 8px; }
        #sub-box { display: inline-flex; gap: 4px; margin-bottom: 8px; }
        #composer { padding: 8px; border: 1px solid #ccc; }
        #input { width: 420px; height: 110px; }
        </style></head>
        <body>
        <div id="chat">
          <div data-role="assistant" class="markdown-body assistant-tail">
            最新応答 <button id="chat-send" type="button" aria-label="Send">Send</button>
            <button id="chat-resend" type="button" aria-label="Resend">Resend</button>
          </div>
        </div>
        <form id="other-form">
          <input id="search-input" type="search" value="">
          <button id="other-form-send" type="submit" aria-label="Send">Send</button>
        </form>
        <div id="sub-box">
          <input id="sub-input" type="text" value="">
          <button id="sub-send" type="button" aria-label="Send">Send</button>
        </div>
        <div id="composer">
          <textarea id="input" placeholder="Message"></textarea>
          <button id="resend" type="button" aria-label="Resend">Resend</button>
          <button id="jp-resend" type="button" aria-label="再送信">再送信</button>
          <button id="send-cfg" type="button" aria-label="送信設定">送信設定</button>
          <button id="send-hist" type="button" aria-label="送信履歴">送信履歴</button>
        </div>
        <script>
        window.__wrong = '';
        ['chat-send', 'chat-resend', 'other-form-send', 'sub-send',
         'resend', 'jp-resend', 'send-cfg', 'send-hist'].forEach(function(id) {
          document.getElementById(id).addEventListener('click', function(e) {
            e.preventDefault();
            window.__wrong = id;
          });
        });
        </script>
        </body></html>
        """
        webView.loadHTMLString(html, baseURL: URL(string: "https://muse.ai/mock-near-guard")!)
        try await waitForInput(webView)

        let diagJSON = try await webView.evaluateJavaScript(ChatInjector.diagnoseJS) as? String ?? ""
        XCTAssertFalse(diagJSON.contains("chat-send") || diagJSON.contains("\"text\":\"Send\""),
                       "diagnoseJS は会話直上・別 form・別入力欄の Send ボタンを拾わない: \(diagJSON)")

        let text = String(repeating: "近傍誤クリック防止の長文テスト。", count: 16) + "\n2行目の本文。"
        let injJSON = try await webView.evaluateJavaScript(ChatInjector.js(text: text)) as? String
        let inj = injJSON.flatMap { try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(inj?.ok, true)
        XCTAssertEqual(inj?.sendExecuted, false)
        XCTAssertEqual(inj?.reason, "no-send-target")

        let rjson = try await webView.evaluateJavaScript(
            ChatInjector.resubmitJS(needle: text, buttonOnly: true)) as? String
        let resub = rjson.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(resub?.ok, false)
        XCTAssertEqual(resub?.reason, "no-send-target")

        let wrong = try await webView.evaluateJavaScript("window.__wrong || ''") as? String
        XCTAssertEqual(wrong, "", "会話直上・別 form・別入力欄・resend 系を一切誤クリックしない")

        // inDifferentRegion 両方向: dialog 内の入力欄から dialog 外の近傍 Send を押さない
        let dialogHTML = """
        <!doctype html>
        <html lang="ja"><head><meta charset="utf-8"><style>
        #outside-send { margin-bottom: 4px; }
        #dlg { border: 1px solid #888; padding: 8px; }
        #input { width: 320px; height: 80px; }
        </style></head><body>
        <button id="outside-send" type="button" aria-label="Send">Send</button>
        <div id="dlg" role="dialog">
          <textarea id="input" placeholder="Dialog input"></textarea>
        </div>
        <script>
        window.__wrong = '';
        document.getElementById('outside-send').addEventListener('click', function() {
          window.__wrong = 'outside-send';
        });
        </script>
        </body></html>
        """
        webView.loadHTMLString(dialogHTML, baseURL: URL(string: "https://muse.ai/mock-dialog-dir")!)
        try await waitForInput(webView)
        let dlgInjJSON = try await webView.evaluateJavaScript(ChatInjector.js(text: "ダイアログ内入力")) as? String
        let dlgInj = dlgInjJSON.flatMap { try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(dlgInj?.ok, true)
        XCTAssertEqual(dlgInj?.sendExecuted, false)
        XCTAssertEqual(dlgInj?.reason, "no-send-target")
        let dlgWrong = try await webView.evaluateJavaScript("window.__wrong || ''") as? String
        XCTAssertEqual(dlgWrong, "", "dialog 内の入力欄から外部の近傍 Send ボタンを誤クリックしない")
    }

    /// P1 回帰: contenteditable（既定 white-space: normal）への改行付き長文（200 字超）注入で、
    /// execCommand 成功経路および textContent フォールバック経路の双方が set-value-failed にならず送信できること。
    func testContentEditableLongMultilineInjectionAndFallback() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let longText = """
        【転送】1号 の回答（contenteditable 改行長文テスト）:
        > 1行目: contenteditable に改行と空行を含む 200 字超のテキストを注入したとき、innerText の改行正規化や white-space: normal によるスペース畳み込みで set-value-failed にならないことを確認します。

        > 2行目: 空行を挟んだ後続の引用テキスト（CE-MULTILINE-98765）です。十分な文字数を確保して長文回帰を検証します。
        （以上、1号 から転送）
        """
        XCTAssertGreaterThan(longText.count, 200)

        let html = """
        <!doctype html>
        <html lang="ja"><head><meta charset="utf-8"><style>
        #ce { width: 420px; min-height: 100px; border: 1px solid #999; white-space: normal; }
        </style></head><body>
        <div id="composer">
          <div id="ce" contenteditable="true" role="textbox"></div>
          <button id="send" type="button" aria-label="Send message">Send</button>
        </div>
        <script>
        window.__lastSent = '';
        window.__sendCount = 0;
        document.getElementById('send').addEventListener('click', function() {
          var ce = document.getElementById('ce');
          window.__sendCount++;
          window.__lastSent = ce.textContent || ce.innerText || '';
          ce.innerHTML = '';
        });
        </script>
        </body></html>
        """
        webView.loadHTMLString(html, baseURL: URL(string: "https://muse.ai/mock-ce-exec")!)
        try await waitForInput(webView)

        // 1) 通常経路（execCommand insertText）
        let inj1JSON = try await webView.evaluateJavaScript(ChatInjector.js(text: longText)) as? String
        let inj1 = inj1JSON.flatMap { try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(inj1?.ok, true, "contenteditable 通常経路で set-value-failed にならない: \(inj1JSON ?? "")")
        XCTAssertEqual(inj1?.sendExecuted, true)
        XCTAssertEqual(inj1?.sendMethod, "button")
        let count1 = try await webView.evaluateJavaScript("window.__sendCount || 0") as? Int
        XCTAssertEqual(count1, 1)
        let sent1 = try await webView.evaluateJavaScript("window.__lastSent || ''") as? String ?? ""
        XCTAssertTrue(sent1.contains("CE-MULTILINE-98765"), "後半まで欠損なく送信される")

        // 2) execCommand 失敗 → textContent フォールバック経路（white-space: normal）
        _ = try await webView.evaluateJavaScript("document.execCommand = function() { return false; }; 'ok'")
        let inj2JSON = try await webView.evaluateJavaScript(ChatInjector.js(text: longText)) as? String
        let inj2 = inj2JSON.flatMap { try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(inj2?.ok, true, "white-space: normal の textContent フォールバックでも set-value-failed にならない: \(inj2JSON ?? "")")
        XCTAssertEqual(inj2?.sendExecuted, true)
        XCTAssertEqual(inj2?.sendMethod, "button")
        let sent2 = try await webView.evaluateJavaScript("window.__lastSent || ''") as? String
        XCTAssertEqual(sent2, longText, "フォールバック経路でも改行込み全文が送信される")
    }

    /// P2 回帰: 2×2 実画面相当の小ペイン（450×360）で長文コンポーザの高さが vh*0.65 を超えても
    /// composerBoxes から脱落せず、near(b) の外（右 150px 超）にある送信ボタンを確実に押せること。
    func testSmallPane450x360LongMultilineComposerNotDropped() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 450, height: 360))
        let html = """
        <!doctype html>
        <html lang="ja"><head><meta charset="utf-8"><style>
        body { margin: 4px; }
        #composer { display: flex; flex-direction: column; padding: 12px; border: 1px solid #ccc; }
        #input { width: 160px; height: 140px; }
        #toolbar { margin-top: 72px; display: flex; justify-content: flex-end; gap: 8px; }
        #send { width: 64px; height: 32px; }
        </style></head><body>
        <div id="composer">
          <textarea id="input" placeholder="Message"></textarea>
          <div id="toolbar">
            <button id="attach" type="button" aria-label="Attach file">A</button>
            <button id="send" type="button" aria-label="Send message">Send</button>
          </div>
        </div>
        <script>
        window.__lastSent = '';
        document.getElementById('send').addEventListener('click', function() {
          var t = document.getElementById('input');
          window.__lastSent = t.value;
          t.value = '';
        });
        </script>
        </body></html>
        """
        webView.loadHTMLString(html, baseURL: URL(string: "https://muse.ai/mock-small-pane")!)
        try await waitForInput(webView)

        // レイアウト前提: #composer の高さが vh*0.65 (234) および ir.height+120 (260) を超え、
        // かつ #send が #input から右 140px 超離れている（composerBoxes 脱落なら near も外れる）
        let metricsJSON = try await webView.evaluateJavaScript("""
        JSON.stringify((function(){
          var ir = document.getElementById('input').getBoundingClientRect();
          var cr = document.getElementById('composer').getBoundingClientRect();
          var sr = document.getElementById('send').getBoundingClientRect();
          return { vh: window.innerHeight, ch: Math.round(cr.height), ih: Math.round(ir.height),
                   dx: Math.round(sr.left - ir.right) };
        })())
        """) as? String ?? ""
        let diagJSON = try await webView.evaluateJavaScript(ChatInjector.diagnoseJS) as? String ?? ""
        XCTAssertTrue(diagJSON.contains("\"inComposer\":true"),
                      "450x360 小ペインでもコンポーザ枠から脱落しない（metrics=\(metricsJSON) diag=\(diagJSON)）")

        let longText = String(repeating: "小ペイン長文テスト。", count: 22) + "\n2行目。"
        let injJSON = try await webView.evaluateJavaScript(ChatInjector.js(text: longText)) as? String
        let inj = injJSON.flatMap { try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(inj?.ok, true)
        XCTAssertEqual(inj?.sendExecuted, true, "小ペインでも送信ボタンを見失わず押せる（metrics=\(metricsJSON)）")
        XCTAssertEqual(inj?.sendMethod, "button")
        let sent = try await webView.evaluateJavaScript("window.__lastSent || ''") as? String
        XCTAssertEqual(sent, longText)
    }

    /// P2 回帰: コンポーザ内に disabled / aria-disabled="true" の送信ボタンが存在するとき、
    /// buttonOnly: false の最終ポーリングおよび Delivery の resubmit でも Enter フォールバックを抑止して
    /// no-send-target を返し、ボタンが有効化された後は通常どおりクリック送信できること。
    func testDisabledSendButtonSuppressesEnterFallbackAndResubmit() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let html = """
        <!doctype html>
        <html lang="ja"><head><meta charset="utf-8"></head><body>
        <div id="composer">
          <textarea id="input" placeholder="Message"></textarea>
          <button id="send" type="button" aria-label="Send message" disabled>Send</button>
        </div>
        <script>
        window.__enterCount = 0;
        window.__lastSent = '';
        document.getElementById('input').addEventListener('keydown', function(e) {
          if (e.key === 'Enter') { window.__enterCount++; }
        });
        document.getElementById('send').addEventListener('click', function() {
          var t = document.getElementById('input');
          window.__lastSent = t.value;
          t.value = '';
        });
        </script>
        </body></html>
        """
        webView.loadHTMLString(html, baseURL: URL(string: "https://muse.ai/mock-disabled-send")!)
        try await waitForInput(webView)

        let text = "disabled 送信ボタン時の Enter 抑止テスト"
        let injJSON = try await webView.evaluateJavaScript(ChatInjector.js(text: text)) as? String
        let inj = injJSON.flatMap { try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(inj?.ok, true)
        XCTAssertEqual(inj?.sendExecuted, false)
        XCTAssertEqual(inj?.reason, "no-send-target")

        // disabled のまま buttonOnly: false（最終ポーリング / Delivery resubmit 相当）を呼んでも Enter しない
        let r1JSON = try await webView.evaluateJavaScript(ChatInjector.resubmitJS(needle: text)) as? String
        let r1 = r1JSON.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(r1?.ok, false)
        XCTAssertEqual(r1?.reason, "no-send-target")
        let enter1 = try await webView.evaluateJavaScript("window.__enterCount || 0") as? Int
        XCTAssertEqual(enter1, 0, "disabled 送信ボタン存在時は Enter を送出しない")

        // aria-disabled="true" でも同様に Enter を抑止する
        _ = try await webView.evaluateJavaScript(
            "var b=document.getElementById('send'); b.disabled=false; b.setAttribute('aria-disabled','true'); 'ok'")
        let r2JSON = try await webView.evaluateJavaScript(ChatInjector.resubmitJS(needle: text)) as? String
        let r2 = r2JSON.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(r2?.ok, false)
        XCTAssertEqual(r2?.reason, "no-send-target")
        let enter2 = try await webView.evaluateJavaScript("window.__enterCount || 0") as? Int
        XCTAssertEqual(enter2, 0, "aria-disabled=\"true\" 送信ボタン存在時も Enter を送出しない")

        // 有効化後はボタンクリックで送信できる
        _ = try await webView.evaluateJavaScript(
            "var b=document.getElementById('send'); b.removeAttribute('aria-disabled'); 'ok'")
        let r3JSON = try await webView.evaluateJavaScript(ChatInjector.resubmitJS(needle: text)) as? String
        let r3 = r3JSON.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(r3?.ok, true)
        XCTAssertEqual(r3?.sendMethod, "button")
        let sent = try await webView.evaluateJavaScript("window.__lastSent || ''") as? String
        XCTAssertEqual(sent, text)
    }

    /// P2 回帰: 200 字超の長文で先頭 48 文字が一致していても、49 文字目以降の書き換え・
    /// 末尾追記・途中切れドラフトでは resubmit が input-mismatch を返し送信しないこと。
    func testResubmitTailFingerprintDetectsLateDraftEdit() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        loadDeliveryVariant(webView, mode: "normal")
        let longText = String(repeating: "長文指紋照合の先頭から続く本文です。", count: 12) + "末尾マーカーXYZ987。"
        XCTAssertGreaterThan(longText.count, 200)
        _ = try await deliveryProbe(webView, needle: longText)

        // 1) 後半書き換え（先頭 48 文字は完全一致）
        let editedTail = String(longText.dropLast(15)) + "ユーザーが書き換えた末尾。"
        try await setInputValue(webView, editedTail)
        let r1JSON = try await webView.evaluateJavaScript(ChatInjector.resubmitJS(needle: longText)) as? String
        let r1 = r1JSON.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(r1?.ok, false)
        XCTAssertEqual(r1?.reason, "input-mismatch", "後半書き換えは input-mismatch で送信しない")

        // 2) 末尾追記
        try await setInputValue(webView, longText + "ユーザー追記テキスト")
        let r2JSON = try await webView.evaluateJavaScript(ChatInjector.resubmitJS(needle: longText)) as? String
        let r2 = r2JSON.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(r2?.ok, false)
        XCTAssertEqual(r2?.reason, "input-mismatch", "末尾追記は input-mismatch で送信しない")

        // 3) 途中切れドラフト（先頭 80 文字だけ残存）
        try await setInputValue(webView, String(longText.prefix(80)))
        let r3JSON = try await webView.evaluateJavaScript(ChatInjector.resubmitJS(needle: longText)) as? String
        let r3 = r3JSON.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(r3?.ok, false)
        XCTAssertEqual(r3?.reason, "input-mismatch", "途中切れドラフトは input-mismatch で送信しない")

        let countBefore = try await webView.evaluateJavaScript("window.__sendCount || 0") as? Int
        XCTAssertEqual(countBefore, 0, "不一致ケースでは 1 回も送信されない")

        // 4) 全文一致なら送信成功
        try await setInputValue(webView, longText)
        let r4JSON = try await webView.evaluateJavaScript(ChatInjector.resubmitJS(needle: longText)) as? String
        let r4 = r4JSON.flatMap { try? JSONDecoder().decode(ChatInjector.ResubmitOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(r4?.ok, true)
        XCTAssertEqual(r4?.sendMethod, "button")
    }

    /// P3 回帰: execCommand フォールバック時に beforeinput が value 変更より前に発火し、
    /// input / change が value 変更後に発火すること。
    func testBeforeInputFiresBeforeValueMutationInFallback() async throws {
        let webView = WKWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 700))
        let html = """
        <!doctype html>
        <html lang="ja"><head><meta charset="utf-8"></head><body>
        <div id="composer">
          <textarea id="input"></textarea>
          <button id="send" type="button" aria-label="Send">Send</button>
        </div>
        <script>
        window.__events = [];
        document.execCommand = function() { return false; };
        var t = document.getElementById('input');
        ['beforeinput', 'input', 'change'].forEach(function(ev) {
          t.addEventListener(ev, function() {
            window.__events.push(ev + ':' + t.value);
          });
        });
        </script>
        </body></html>
        """
        webView.loadHTMLString(html, baseURL: URL(string: "https://muse.ai/mock-beforeinput")!)
        try await waitForInput(webView)

        let injJSON = try await webView.evaluateJavaScript(ChatInjector.js(text: "順序検証")) as? String
        let inj = injJSON.flatMap { try? JSONDecoder().decode(ChatInjector.InjectionOutcome.self, from: Data($0.utf8)) }
        XCTAssertEqual(inj?.ok, true)
        let events = try await webView.evaluateJavaScript("window.__events.join('|')") as? String
        XCTAssertEqual(events, "beforeinput:|input:順序検証|change:順序検証",
                       "beforeinput は value 変更前に発火し、input/change は変更後に発火する")
    }
}
