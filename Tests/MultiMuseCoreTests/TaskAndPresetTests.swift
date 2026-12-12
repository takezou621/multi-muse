import XCTest
@testable import MultiMuseCore

final class TaskTrackerTests: XCTestCase {
    func testUpdatePendingEntry() {
        var record = TaskRecord(text: "報告", sentAt: Date(), timeoutSeconds: 600,
                                entries: [TaskEntry(pane: .p1, status: .pending), TaskEntry(pane: .p2, status: .pending)])
        TaskTracker.update(record: &record, pane: .p1, status: .done, answer: "完了しました", at: Date())
        XCTAssertEqual(record.entries[0].status, .done)
        XCTAssertEqual(record.entries[0].answer, "完了しました")
        XCTAssertNotNil(record.entries[0].finishedAt)
        XCTAssertEqual(record.entries[1].status, .pending)
        XCTAssertFalse(record.isComplete)
    }

    func testUpdateIgnoresSecondWrite() {
        var record = TaskRecord(text: "報告", sentAt: Date(), timeoutSeconds: 600,
                                entries: [TaskEntry(pane: .p1, status: .pending)])
        TaskTracker.update(record: &record, pane: .p1, status: .done, answer: "a", at: Date())
        TaskTracker.update(record: &record, pane: .p1, status: .failed, answer: nil, at: Date())
        XCTAssertEqual(record.entries[0].status, .done, "pending 以外への上書きはしない")
    }

    func testTimeout() {
        let sentAt = Date(timeIntervalSince1970: 0)
        var record = TaskRecord(text: "報告", sentAt: sentAt, timeoutSeconds: 600,
                                entries: [TaskEntry(pane: .p1, status: .pending), TaskEntry(pane: .p2, status: .done, answer: "x")])
        // 期限内は変化なし
        XCTAssertTrue(TaskTracker.applyTimeouts(record: &record, now: sentAt.addingTimeInterval(599)).isEmpty)
        // 期限後は pending のみ timeout
        let changed = TaskTracker.applyTimeouts(record: &record, now: sentAt.addingTimeInterval(601))
        XCTAssertEqual(changed, [.p1])
        XCTAssertEqual(record.entries[0].status, .timeout)
        XCTAssertEqual(record.entries[1].status, .done)
        XCTAssertTrue(record.isComplete)
    }

    func testStatusCounts() {
        let record = TaskRecord(text: "x", sentAt: Date(), timeoutSeconds: 600, entries: [
            TaskEntry(pane: .p1, status: .done),
            TaskEntry(pane: .p2, status: .failed),
            TaskEntry(pane: .p3, status: .timeout),
            TaskEntry(pane: .p4, status: .pending),
        ])
        let c = record.statusCounts
        XCTAssertEqual(c.done, 1)
        XCTAssertEqual(c.failed, 2)
        XCTAssertEqual(c.pending, 1)
    }
}

final class PresetCodecTests: XCTestCase {
    func testDefaultsEncodeDecode() throws {
        XCTAssertEqual(Preset.defaults.count, 3)
        XCTAssertTrue(Preset.defaults[2].text.contains("問題なし"))
        let json = try XCTUnwrap(PresetCodec.encode(Preset.defaults))
        let decoded = try XCTUnwrap(PresetCodec.decode(json))
        XCTAssertEqual(decoded, Preset.defaults)
    }

    func testShortLabel() {
        let p = Preset(text: "現在の進捗と次アクションをこのチャットで報告してください。")
        XCTAssertEqual(p.shortLabel.count, 15) // 14 文字 + …
        XCTAssertTrue(p.shortLabel.hasSuffix("…"))
    }
}

final class ChatInjectorParseTests: XCTestCase {
    func testParseSuccess() throws {
        let r = ChatInjector.parse("""
        {"ok":true,"reason":null,"sendMethod":"button","inputSelector":"textarea","candidates":1}
        """)
        XCTAssertTrue(r.ok)
        XCTAssertEqual(r.sendMethod, "button")
        XCTAssertNil(r.failureReasonJP)
        XCTAssertEqual(r.methodLabel, "送信ボタン")
    }

    func testParseFailureWithJapaneseReason() throws {
        let r = ChatInjector.parse("""
        {"ok":false,"reason":"no-input"}
        """)
        XCTAssertFalse(r.ok)
        XCTAssertEqual(r.failureReasonJP, "入力欄が見つかりません")
    }

    func testJsonLiteralEscaping() {
        let literal = ChatInjector.jsonLiteral("改行\n含む \"引用\" テキスト")
        XCTAssertTrue(literal.hasPrefix("\""))
        XCTAssertTrue(literal.hasSuffix("\""))
        XCTAssertFalse(literal.contains("\n"), "JSON リテラル内に生の改行を含めない")
    }

    func testJSEmbedsText() {
        let js = ChatInjector.js(text: "TEST123")
        XCTAssertTrue(js.contains("TEST123"))
        XCTAssertTrue(js.contains("insertText"))
        XCTAssertTrue(js.contains("KeyboardEvent"))
    }
}
