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
}
