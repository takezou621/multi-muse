import XCTest
@testable import MultiMuseCore

/// 異常レポート（CrashReport）の純粋ロジックのテスト。
/// 機密が含まれないこと（トークン入り URL はホスト名だけ、絶対パスは ~ 置換）を
/// 重点的に検証する。Omarchy 版 tests/test_crash_report.py と同じ観点。
final class CrashReportTests: XCTestCase {

    private func makeReport(
        kind: String = CrashReportConstants.kindWebProcess,
        occurredAt: Date = Date(timeIntervalSince1970: 1_766_000_000.123),
        pane: Int? = 1,
        reason: String? = "crashed",
        url: String? = "https://muse.ai/chat?token=SECRET&session=abc",
        restarts: Int? = nil,
        mediaDisabledReason: String? = nil,
        traceback: String? = nil) -> CrashReport {
        CrashReportBuilder.build(
            kind: kind, occurredAt: occurredAt, appVersion: "0.1.0",
            platform: CrashReportConstants.platformMacOS,
            osVersion: "macOS 26.2", engineVersion: "WKWebView",
            pane: pane, reason: reason, url: url, restarts: restarts,
            mediaDisabledReason: mediaDisabledReason, traceback: traceback,
            home: "/Users/kawai", user: "kawai")
    }

    // MARK: - ホスト名抽出

    func testTokenURLYieldsHostOnly() {
        XCTAssertEqual(
            CrashReportBuilder.hostOnly(url: "https://muse.ai/chat?token=SECRET&x=1"),
            "muse.ai")
    }

    func testPortAndFragmentDropped() {
        XCTAssertEqual(CrashReportBuilder.hostOnly(url: "http://example.com:8080/a/b#f"),
                       "example.com")
    }

    func testNonHTTPDropped() {
        XCTAssertNil(CrashReportBuilder.hostOnly(url: "file:///Users/kawai/secret.txt"))
        XCTAssertNil(CrashReportBuilder.hostOnly(url: ""))
        XCTAssertNil(CrashReportBuilder.hostOnly(url: "not a url"))
    }

    // MARK: - サニタイズ

    func testReplaceHome() {
        let out = CrashReportBuilder.replaceHome(
            "File \"/Users/kawai/dev/multi-muse/app.swift\", line 3",
            home: "/Users/kawai")
        XCTAssertFalse(out.contains("/Users/kawai"))
        XCTAssertTrue(out.contains("~/dev/multi-muse/app.swift"))
    }

    func testClippedAppendsMarker() {
        let clipped = CrashReportBuilder.clipped(String(repeating: "a", count: 100), limit: 10)
        XCTAssertTrue(clipped.hasPrefix(String(repeating: "a", count: 10)))
        XCTAssertTrue(clipped.contains("切り詰め"))
    }

    func testBuildSanitizesTracebackAndURL() {
        let tb = "Traceback:\n"
            + "  File \"/Users/kawai/secret/x.swift\", line 3\n"
            + "  POST https://api.example.com/v1/chat?token=SECRET&sid=abc\n"
            + "  headers: {\"Authorization\": \"Bearer TOK_SECRET\"}\n"
            + "  owner=kawai@corp.example password=hunter2\n"
            + "  log at \"/System/Volumes/Data/Users/kawai/Library/log.txt\"\n"
        let report = makeReport(traceback: tb)
        let text = report.markdown()
        // トレースバック内の URL クエリトークン・資格情報・ユーザー名・ホームパス
        // （データボリューム経由を含む）が本文（トレースバック + 併記 JSON）に出ないこと
        XCTAssertNotNil(report.traceback)
        XCTAssertFalse(text.contains("/Users/kawai"))
        XCTAssertFalse(text.contains("SECRET"))
        XCTAssertFalse(text.contains("TOK_SECRET"))
        XCTAssertFalse(text.contains("hunter2"))
        XCTAssertFalse(text.contains("kawai@corp.example"))
        XCTAssertFalse(text.contains("/System/Volumes/Data"))
        XCTAssertTrue(text.contains("https://api.example.com"))
        XCTAssertTrue(text.contains("[MASKED]"))
        XCTAssertTrue(text.contains("[user]"))
        XCTAssertEqual(report.urlHost, "muse.ai")
    }

    func testSanitizeShortensURLAndMasksSecrets() {
        let out = CrashReportBuilder.sanitize(
            "GET https://api.example.com/v1?token=SECRET\n"
            + "Authorization: Bearer TOK_123\n"
            + "cookie=abc123",
            home: "/Users/testuser", user: "testuser")
        XCTAssertFalse(out.contains("SECRET"))
        XCTAssertFalse(out.contains("TOK_123"))
        XCTAssertFalse(out.contains("abc123"))
        XCTAssertTrue(out.contains("https://api.example.com"))
        XCTAssertTrue(out.contains("[MASKED]"))
    }

    func testSanitizeMasksQuotedJSONAndDictKeys() {
        // JSON / dict 形式（キー直後にクォートがある形式）の資格情報キーもマスクする
        let out = CrashReportBuilder.sanitize(
            "{\"password\": \"hunter2\", \"token\": \"SECRET\", \"cookie\": \"sid=xyz\"}\n"
            + "{'token': 'abc', 'api_key': 'KEY-VALUE'}\n"
            + "\"authorization\": \"Bearer XYZ\"",
            home: "/Users/testuser", user: "testuser")
        XCTAssertFalse(out.contains("hunter2"))
        XCTAssertFalse(out.contains("SECRET"))
        XCTAssertFalse(out.contains("sid=xyz"))
        XCTAssertFalse(out.contains("abc"))
        XCTAssertFalse(out.contains("KEY-VALUE"))
        XCTAssertFalse(out.contains("XYZ"))
        // キー名自体はデバッグ用に残る
        XCTAssertTrue(out.contains("\"password\""))
        XCTAssertTrue(out.contains("[MASKED]"))
    }

    func testReplaceUsernameMasksHostAndHyphenSuffixes() {
        // 後方境界に . や - が続く場合も置換する（ホスト名・マシン名の取りこぼし防止）
        let out = CrashReportBuilder.replaceUsername(
            "host kawai.local kawai-laptop kawai.taro@example.com", user: "kawai")
        XCTAssertFalse(out.contains("kawai"))
        XCTAssertEqual(out, "host [user].local [user]-laptop [user].taro@example.com")
    }

    func testReplaceHomeBoundaryDoesNotCorruptSimilarPaths() {
        // /home/user2 の一部として /home/user を誤置換しない
        let out = CrashReportBuilder.replaceHome(
            "/home/user2/x /home/user/y", home: "/home/user")
        XCTAssertTrue(out.contains("/home/user2/x"))
        XCTAssertTrue(out.contains("~/y"))
    }

    func testReplaceHomeDataVolumeVariant() {
        // macOS のデータボリューム経由のパスもホームとみなして ~ に置換する
        let out = CrashReportBuilder.replaceHome(
            "/System/Volumes/Data/Users/kawai/Library/log", home: "/Users/kawai")
        XCTAssertEqual(out, "~/Library/log")
    }

    // MARK: - Markdown / JSON

    func testMarkdownContainsExpectedFields() {
        let text = makeReport(restarts: 5).markdown()
        XCTAssertTrue(text.contains("発生日時"))
        XCTAssertTrue(text.contains("0.1.0"))
        XCTAssertTrue(text.contains("macOS"))
        XCTAssertTrue(text.contains("ペイン: 1"))
        XCTAssertTrue(text.contains("crashed"))
        XCTAssertTrue(text.contains("再読込"))
        XCTAssertTrue(text.contains("```json"), "JSON を併記する")
    }

    func testMarkdownHasNoSecretsOrAbsoluteHome() {
        let report = makeReport(
            mediaDisabledReason: "/Users/kawai 配下の判定",
            traceback: "File \"/Users/kawai/secret/x.swift\", line 3")
        let text = report.markdown()
        XCTAssertFalse(text.contains("SECRET"))
        XCTAssertFalse(text.contains("/Users/kawai"))
        XCTAssertTrue(text.contains("muse.ai"))
        XCTAssertTrue(text.contains("~/secret/x.swift"))
    }

    func testMarkdownFenceNotBrokenByBackticks() {
        // トレースバックに ``` が混ざってもコードブロックを壊さない（フェンスを
        // 本文中の最長連続より長くする）。フェンス行は偶数個で閉じる。
        let report = makeReport(traceback: "ValueError: ``` nested ```\n  File \"x.swift\"")
        let text = report.markdown()
        let fenceLines = text.split(separator: "\n").filter {
            $0.hasPrefix("```")
        }
        XCTAssertGreaterThanOrEqual(fenceLines.count, 2)
        XCTAssertEqual(fenceLines.count % 2, 0, "フェンスは必ず閉じる")
        XCTAssertTrue(text.hasSuffix("`"), "本文は閉じフェンスで終わる")
    }

    func testClipMarkdownClosesOpenFence() {
        let text = "head\n```json\n" + String(repeating: "x", count: 5000)
        let out = CrashReportBuilder.clipMarkdown(text, limit: 100)
        XCTAssertTrue(out.contains("切り詰め"))
        XCTAssertTrue(out.hasSuffix("```"), "開いたコードブロックを閉じる")
        // 切り詰めない場合はそのまま
        XCTAssertEqual(CrashReportBuilder.clipMarkdown(text, limit: 99999), text)
    }

    func testClipMarkdownNestedShorterFenceDoesNotClose() {
        // 本文内の行頭フェンス（外側より短い）で偶奇が逆転しない
        // （CommonMark: 開いているフェンスより長いフェンス行でのみ閉じる）
        let text = "head\n````\n```\n" + String(repeating: "x", count: 5000)
        let out = CrashReportBuilder.clipMarkdown(text, limit: 20)
        XCTAssertTrue(out.hasSuffix("````"),
                      "外側の 4 連フェンスのまま開いているので 4 連で閉じる")
    }

    func testClipMarkdownAlreadyClosedByLongerFence() {
        // 本文内でより長いフェンスで閉じているなら、閉じフェンスを補わない
        let text = "head\n```\nA\n`````\nB\n" + String(repeating: "y", count: 5000)
        let out = CrashReportBuilder.clipMarkdown(text, limit: 20)
        XCTAssertFalse(out.hasSuffix("`"), "閉じた後は補わない")
        XCTAssertTrue(out.contains("切り詰め"))
    }

    func testReasonIsClipped() throws {
        let report = makeReport(reason: String(repeating: "x", count: 500))
        let reason = try XCTUnwrap(report.reason)
        XCTAssertLessThanOrEqual(reason.count, 220)
        XCTAssertTrue(reason.hasPrefix(String(repeating: "x", count: 200)))
    }

    func testJSONKeysAreSnakeCase() throws {
        // JSON キーは Omarchy 版（snake_case）と揃える
        let doc = try XCTUnwrap(JSONSerialization.jsonObject(
            with: Data(makeReport().jsonText().utf8)) as? [String: Any])
        XCTAssertNotNil(doc["occurred_at"])
        XCTAssertNotNil(doc["app_version"])
        XCTAssertNotNil(doc["os_version"])
        XCTAssertNotNil(doc["engine_version"])
        XCTAssertNotNil(doc["url_host"])
        XCTAssertNil(doc["occurredAt"], "camelCase のキーは使わない")
        XCTAssertNil(doc["urlHost"], "camelCase のキーは使わない")
    }

    func testJSONRoundtrip() throws {
        let report = makeReport()
        let doc = try XCTUnwrap(try JSONDecoder().decode(
            CrashReport.self, from: Data(report.jsonText().utf8)))
        XCTAssertEqual(doc, report)
        XCTAssertEqual(doc.urlHost, "muse.ai")
        XCTAssertNil(doc.traceback)
    }

    // MARK: - タイトル

    func testTitleFormat() {
        XCTAssertEqual(
            makeReport().issueTitle(),
            "[crash-report] macOS pane1 web-process-terminated (crashed)")
    }

    func testTitleHasNoInternalCodename() {
        let title = makeReport(kind: CrashReportConstants.kindUncaught,
                               pane: nil, reason: "NSRangeException",
                               url: nil).issueTitle()
        XCTAssertFalse(title.contains("号"))
        XCTAssertEqual(title, "[crash-report] macOS uncaught-exception (NSRangeException)")
    }

    // MARK: - ファイル名

    func testStemFormatAndSanitization() {
        let stem = makeReport().fileNameStem()
        XCTAssertTrue(stem.hasPrefix("crash-"))
        XCTAssertTrue(stem.contains("web-process-terminated"))
        XCTAssertTrue(stem.contains("pane1"))
        let weird = makeReport(kind: "weird/kind name").fileNameStem()
        XCTAssertFalse(weird.contains("/"))
        XCTAssertFalse(weird.contains(" "))
    }

    func testStemIsUTCAndTimezoneIndependent() {
        // 同一時刻でもタイムゾーン表記が違えば同じ stem になる（UTC で整形する。
        // ローカルタイムゾーンの DST 戻しで名前順 = 時刻順の前提が壊れないように）
        func report(_ occurredAt: String) -> CrashReport {
            CrashReport(kind: CrashReportConstants.kindWebProcess,
                        occurredAt: occurredAt, appVersion: "0.1.0",
                        platform: "macOS", osVersion: "macOS 26.2",
                        engineVersion: "WKWebView", pane: 1)
        }
        let utc = report("2025-12-17T19:33:20.123Z").fileNameStem()
        XCTAssertTrue(utc.hasPrefix("crash-20251217-193320-123-"))
        let tokyo = report("2025-12-18T04:33:20.123+09:00").fileNameStem()
        XCTAssertEqual(utc, tokyo)
    }

    // MARK: - 保持削除

    func testPruneKeepsNewest() {
        let stems = (0..<25).map {
            String(format: "crash-20261213-0000%02d-00-web-process-terminated-pane1", $0)
        }
        let targets = CrashReportStore.pruneTargets(stems: stems, keep: 20)
        XCTAssertEqual(targets.count, 5)
        // 削除対象は最も古い 5 件（誤って新しい方を消しても通らない厳密検証）
        XCTAssertEqual(Set(targets), Set(stems.prefix(5)))
    }

    func testPruneUnderLimitReturnsEmpty() {
        XCTAssertEqual(CrashReportStore.pruneTargets(stems: ["a", "b"], keep: 20), [])
        XCTAssertEqual(CrashReportStore.pruneTargets(stems: [], keep: 20), [])
    }

    func testPruneDeduplicates() {
        XCTAssertEqual(CrashReportStore.pruneTargets(stems: ["x", "x", "y"], keep: 1), ["x"])
    }

    // MARK: - 送信抑制

    func testFirstSendAllowed() {
        XCTAssertTrue(CrashReportStore.shouldSend(
            lastSent: [:], kind: CrashReportConstants.kindWebProcess, pane: 1, now: 1000))
    }

    func testSecondSendWithinWindowSuppressed() {
        var last: [String: Double] = [:]
        CrashReportStore.markSent(lastSent: &last,
                                  kind: CrashReportConstants.kindWebProcess,
                                  pane: 1, now: 1000)
        XCTAssertFalse(CrashReportStore.shouldSend(
            lastSent: last, kind: CrashReportConstants.kindWebProcess, pane: 1, now: 1599))
        XCTAssertTrue(CrashReportStore.shouldSend(
            lastSent: last, kind: CrashReportConstants.kindWebProcess, pane: 1, now: 1600))
    }

    func testOtherPaneAndKindNotSuppressed() {
        var last: [String: Double] = [:]
        CrashReportStore.markSent(lastSent: &last,
                                  kind: CrashReportConstants.kindWebProcess,
                                  pane: 1, now: 1000)
        XCTAssertTrue(CrashReportStore.shouldSend(
            lastSent: last, kind: CrashReportConstants.kindWebProcess, pane: 2, now: 1001))
        XCTAssertTrue(CrashReportStore.shouldSend(
            lastSent: last, kind: CrashReportConstants.kindCrashLoop, pane: 1, now: 1001))
    }

    func testNilPaneUsesPane0Key() {
        var last: [String: Double] = [:]
        CrashReportStore.markSent(lastSent: &last,
                                  kind: CrashReportConstants.kindUncaught,
                                  pane: nil, now: 100)
        XCTAssertEqual(last[CrashReportConstants.kindUncaught + ":pane0"], 100)
        XCTAssertFalse(CrashReportStore.shouldSend(
            lastSent: last, kind: CrashReportConstants.kindUncaught, pane: nil, now: 101))
    }
}
