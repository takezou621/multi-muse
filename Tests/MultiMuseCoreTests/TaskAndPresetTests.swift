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

    // MARK: - 完了判定の状態機械（H2/M5）

    /// generating → idle 遷移だけが生成完了として認められる。
    func testGenerationTransitionOnlyCompletesOnGeneratingToIdle() {
        XCTAssertTrue(TaskTracker.isGenerationTransition(from: .generating, to: .idle))
        XCTAssertFalse(TaskTracker.isGenerationTransition(from: .idle, to: .idle), "idle → idle は遷移ではない")
        XCTAssertFalse(TaskTracker.isGenerationTransition(from: .unknown, to: .idle))
        XCTAssertFalse(TaskTracker.isGenerationTransition(from: .generating, to: .approvalWaiting))
    }

    /// idle だけ（生成の観測なし）ではポーリングで完了にしない。これが誤完了の主要因。
    func testPollingCannotCompleteOnIdleOnly() {
        let sentAt = Date(timeIntervalSince1970: 1_000)
        XCTAssertFalse(TaskTracker.pollingCanComplete(state: .idle, lastGeneratingAt: nil,
                                                      idleSince: sentAt, sentAt: sentAt, now: sentAt.addingTimeInterval(30)),
                       "生成を一度も観測していない idle は完了にしない")
    }

    /// 送信前に観測された生成（lastGeneratingAt ≤ sentAt）はこのタスクの生成ではない。
    func testPollingRequiresGeneratingObservedAfterSend() {
        let sentAt = Date(timeIntervalSince1970: 1_000)
        XCTAssertFalse(TaskTracker.pollingCanComplete(state: .idle, lastGeneratingAt: sentAt.addingTimeInterval(-1),
                                                      idleSince: sentAt.addingTimeInterval(5),
                                                      sentAt: sentAt, now: sentAt.addingTimeInterval(30)),
                       "送信前の生成観測で完了にしない")
        XCTAssertTrue(TaskTracker.pollingCanComplete(state: .idle, lastGeneratingAt: sentAt.addingTimeInterval(1),
                                                     idleSince: sentAt.addingTimeInterval(2),
                                                     sentAt: sentAt, now: sentAt.addingTimeInterval(10)))
    }

    /// idle が一定秒続いていない（遷移直後の抽出を防ぐデバウンス）うちは完了にしない。
    func testPollingRequiresSustainedIdle() {
        let sentAt = Date(timeIntervalSince1970: 1_000)
        XCTAssertFalse(TaskTracker.pollingCanComplete(state: .idle, lastGeneratingAt: sentAt.addingTimeInterval(1),
                                                      idleSince: sentAt.addingTimeInterval(6),
                                                      sentAt: sentAt, now: sentAt.addingTimeInterval(8)),
                       "idle 直後（デバウンス内）は完了にしない")
        XCTAssertFalse(TaskTracker.pollingCanComplete(state: .idle, lastGeneratingAt: sentAt.addingTimeInterval(1),
                                                      idleSince: nil, sentAt: sentAt, now: sentAt.addingTimeInterval(30)),
                       "idle が観測されていなければ完了にしない")
        XCTAssertTrue(TaskTracker.pollingCanComplete(state: .idle, lastGeneratingAt: sentAt.addingTimeInterval(1),
                                                     idleSince: sentAt.addingTimeInterval(6),
                                                     sentAt: sentAt, now: sentAt.addingTimeInterval(11)),
                      "idle が閾値以上続いたら完了できる")
        XCTAssertFalse(TaskTracker.pollingCanComplete(state: .generating, lastGeneratingAt: sentAt.addingTimeInterval(1),
                                                      idleSince: sentAt.addingTimeInterval(6),
                                                      sentAt: sentAt, now: sentAt.addingTimeInterval(30)),
                       "生成中は完了にしない")
    }

    // MARK: - 生成未観測のフォールバック（N2）

    func testFallbackTimingRequiresSustainedIdleAndTimeSinceSend() {
        let sentAt = Date(timeIntervalSince1970: 1_000)
        XCTAssertTrue(TaskTracker.fallbackTimingSatisfied(state: .idle, idleSince: sentAt.addingTimeInterval(3),
                                                          sentAt: sentAt, now: sentAt.addingTimeInterval(15)))
        XCTAssertFalse(TaskTracker.fallbackTimingSatisfied(state: .idle, idleSince: sentAt.addingTimeInterval(3),
                                                           sentAt: sentAt, now: sentAt.addingTimeInterval(12)),
                       "送信から 15 秒未満は不可")
        XCTAssertFalse(TaskTracker.fallbackTimingSatisfied(state: .idle, idleSince: sentAt.addingTimeInterval(8),
                                                           sentAt: sentAt, now: sentAt.addingTimeInterval(16)),
                       "idle 持続 10 秒未満は不可")
        XCTAssertFalse(TaskTracker.fallbackTimingSatisfied(state: .idle, idleSince: nil,
                                                           sentAt: sentAt, now: sentAt.addingTimeInterval(60)),
                       "idle 未観測は不可")
        XCTAssertFalse(TaskTracker.fallbackTimingSatisfied(state: .generating, idleSince: sentAt,
                                                           sentAt: sentAt, now: sentAt.addingTimeInterval(60)),
                       "生成中は不可")
        XCTAssertFalse(TaskTracker.fallbackTimingSatisfied(state: .approvalWaiting, idleSince: sentAt,
                                                           sentAt: sentAt, now: sentAt.addingTimeInterval(60)))
    }

    /// 送信前から続く idle の持続は送信時刻から数える。
    func testFallbackTimingCountsIdleFromSendAtEarliest() {
        let sentAt = Date(timeIntervalSince1970: 1_000)
        XCTAssertTrue(TaskTracker.fallbackTimingSatisfied(state: .idle, idleSince: sentAt.addingTimeInterval(-100),
                                                          sentAt: sentAt, now: sentAt.addingTimeInterval(15)))
        XCTAssertFalse(TaskTracker.fallbackTimingSatisfied(state: .idle, idleSince: sentAt.addingTimeInterval(-100),
                                                           sentAt: sentAt, now: sentAt.addingTimeInterval(9),
                                                           minimumSinceSendSeconds: 0),
                       "送信前の idle を持続時間に算入しない")
    }

    func testFallbackAnswerAcceptsChangedResponse() {
        XCTAssertTrue(TaskTracker.fallbackAnswerAcceptable(extracted: "新しい回答です。", baseline: "古い回答",
                                                           sentText: "質問"))
        XCTAssertTrue(TaskTracker.fallbackAnswerAcceptable(
            extracted: "質問 への回答: はい。理由は三つあり、まず仕様上そう定義されているためです。",
            baseline: "古い回答", sentText: "質問"),
                      "送信文を引用していても、残りが十分長ければ回答とみなす")
        XCTAssertTrue(TaskTracker.fallbackAnswerAcceptable(
            extracted: "「要約して」とのことなので要約します。本文の主旨は、検証を自動化して手戻りを減らすことです。",
            baseline: "古い回答", sentText: "要約して"),
                      "送信文の語句を含む本物の長い回答は採用")
    }

    /// H1 の再発防止: ラベル付き・描画で変形した送信文のエコーで完了にしない。
    func testFallbackAnswerRejectsLabeledOrTransformedEcho() {
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: "You\n要約して", baseline: "古い回答",
                                                            sentText: "要約して"),
                       "話者ラベル + 改行付きエコー")
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: "あなた: 要約して", baseline: "古い回答",
                                                            sentText: "要約して"),
                       "話者ラベル付きエコー")
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: "行1\n\n行2", baseline: "古い回答",
                                                            sentText: "行1\n行2"),
                       "改行が変形したエコー")
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: "質問 への回答: はい。", baseline: "古い回答",
                                                            sentText: "質問"),
                       "送信文 + 短い残り（ラベル程度）はエコーとみなす")
    }

    func testFallbackCompletionIsMarked() {
        var record = TaskRecord(text: "q", sentAt: Date(), timeoutSeconds: 60,
                                entries: [TaskEntry(pane: PaneID.allCases[0], status: .pending),
                                          TaskEntry(pane: PaneID.allCases[1], status: .pending)])
        TaskTracker.update(record: &record, pane: PaneID.allCases[0], status: .done, answer: "a", at: Date(),
                           viaFallback: true)
        TaskTracker.update(record: &record, pane: PaneID.allCases[1], status: .done, answer: "b", at: Date())
        XCTAssertEqual(record.entries[0].viaFallback, true)
        XCTAssertNil(record.entries[1].viaFallback)
    }

    func testFallbackAnswerRejectsUnchangedOrMissing() {
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: "古い回答", baseline: "古い回答", sentText: "質問"))
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: "古い回答\n\n", baseline: "  古い回答", sentText: "質問"),
                       "正規化後に同じなら変化なし")
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: nil, baseline: "古い回答", sentText: "質問"))
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: "回答", baseline: nil, sentText: "質問"),
                       "基準が無いと変化を判定できない")
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: "  ", baseline: "古い回答", sentText: "質問"))
    }

    /// H2 の再発防止: 自分の送信文（ユーザー発言）の誤抽出で完了にしない。
    func testFallbackAnswerRejectsOwnSentText() {
        let sent = "次の文章を要約してください。\n本文です。"
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: sent, baseline: "古い回答", sentText: sent),
                       "送信文と一致")
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: "  " + sent + "\n\n\n\n", baseline: "古い回答",
                                                            sentText: sent),
                       "正規化後に送信文と一致")
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: "次の文章を要約してください。", baseline: "古い回答",
                                                            sentText: sent),
                       "送信文の一部（表示の切り詰め等）")
        XCTAssertFalse(TaskTracker.fallbackAnswerAcceptable(extracted: sent + "\n" + sent, baseline: "古い回答",
                                                            sentText: sent),
                       "送信文だけで構成")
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
