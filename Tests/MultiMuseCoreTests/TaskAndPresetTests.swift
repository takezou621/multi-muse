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

    /// 到達確認用の新フィールド（deliveryNote / lastSentAt）を持たない旧データとの互換。
    func testTaskEntryDecodesLegacyJSONWithoutDeliveryFields() throws {
        let json = """
        {"id":"11111111-1111-1111-1111-111111111111","text":"質問","sentAt":0,"timeoutSeconds":600,
         "entries":[{"pane":2,"status":"pending","answer":null,"finishedAt":null,
                     "baseline":"前回の回答","viaFallback":null}],"label":null}
        """
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .custom { decoder in
            Date(timeIntervalSinceReferenceDate: try decoder.singleValueContainer().decode(Double.self))
        }
        let record = try XCTUnwrap(try? decoder.decode(TaskRecord.self, from: Data(json.utf8)))
        XCTAssertEqual(record.entries.count, 1)
        XCTAssertNil(record.entries[0].deliveryNote)
        XCTAssertNil(record.entries[0].lastSentAt)
        XCTAssertEqual(record.entries[0].pane, .p2)
    }

    /// 新フィールド付きの往復。
    func testTaskEntryDeliveryFieldsRoundTrip() throws {
        let sentAt = Date(timeIntervalSinceReferenceDate: 500)
        let entry = TaskEntry(pane: .p3, status: .failed, deliveryNote: "承認待ちのため送信を保留中",
                              lastSentAt: sentAt)
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .custom { date, encoder in
            var container = encoder.singleValueContainer()
            try container.encode(date.timeIntervalSinceReferenceDate)
        }
        let data = try encoder.encode(TaskRecord(text: "質問", sentAt: Date(timeIntervalSinceReferenceDate: 0),
                                                 timeoutSeconds: 600, entries: [entry]))
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .custom { decoder in
            Date(timeIntervalSinceReferenceDate: try decoder.singleValueContainer().decode(Double.self))
        }
        let record = try XCTUnwrap(try? decoder.decode(TaskRecord.self, from: data))
        XCTAssertEqual(record.entries[0].deliveryNote, "承認待ちのため送信を保留中")
        XCTAssertEqual(record.entries[0].lastSentAt, sentAt)
    }

    /// N1 回帰: タスク完了判定の「送信以降」の基準について。
    /// 終端判定時刻（誤った deliveredAt の値）を基準にすると、短い生成では生成観測が
    /// 判定時刻より前になり pollingCanComplete はいつまでも真にならない。実際に
    /// 送信した時刻（delivery の lastSentAt）を基準にすれば真になる。
    func testPollingCompletionBasisIsActualSendTime() {
        let now = Date()
        let lastGeneratingAt = now.addingTimeInterval(-10)   // 生成は 10 秒前に観測
        let idleSince = now.addingTimeInterval(-5)
        // 基準を終端判定時刻（旧実装が deliveredAt に入れた値）にすると偽
        XCTAssertFalse(TaskTracker.pollingCanComplete(state: .idle,
                                                      lastGeneratingAt: lastGeneratingAt,
                                                      idleSince: idleSince,
                                                      sentAt: now, now: now),
                       "生成観測が判定時刻より前のため、判定時刻基準では真にならない")
        // 実際の送信時刻（lastSentAt）を基準にすれば真
        XCTAssertTrue(TaskTracker.pollingCanComplete(state: .idle,
                                                     lastGeneratingAt: lastGeneratingAt,
                                                     idleSince: idleSince,
                                                     sentAt: now.addingTimeInterval(-12), now: now),
                      "実際の送信（12 秒前）以降の生成（10 秒前）なので真")
    }

    /// N1 回帰: まだ送信していないエントリ（lastSentAt == nil）は完了判定から外す。
    /// record.sentAt を代用すると、delivery が待機中の間に前の回答を生んだ生成で
    /// 誤完了する。判定関数自体は lastSentAt を要求する形で呼び出し側が外す。
    func testPollingCompletionRequiresPostSendGeneration() {
        let now = Date()
        // 生成は送信より前に観測されたもの（待機中の前回の生成）
        XCTAssertFalse(TaskTracker.pollingCanComplete(state: .idle,
                                                      lastGeneratingAt: now.addingTimeInterval(-30),
                                                      idleSince: now.addingTimeInterval(-5),
                                                      sentAt: now.addingTimeInterval(-12), now: now),
                       "送信以降の生成を観測していないため偽")
    }

    /// L-a 回帰: 完了判定の「送信以降」の基準。lastSentAt を優先し、nil でも
    /// delivery が走っていなければ record.sentAt で代替、delivery が走っていれば
    /// 判定から外す（nil）。
    func testCompletionSentAtFallbacksToRecordSentAt() {
        let sent = Date(timeIntervalSinceReferenceDate: 1_000)
        let entrySent = sent.addingTimeInterval(5)
        XCTAssertEqual(TaskTracker.completionSentAt(entryLastSentAt: entrySent,
                                                    recordSentAt: sent, deliveryRunning: false),
                       entrySent, "lastSentAt を優先する")
        XCTAssertEqual(TaskTracker.completionSentAt(entryLastSentAt: nil,
                                                    recordSentAt: sent, deliveryRunning: false),
                       sent, "delivery がなければ record.sentAt で代替する")
        XCTAssertNil(TaskTracker.completionSentAt(entryLastSentAt: nil,
                                                  recordSentAt: sent, deliveryRunning: true),
                     "delivery がまだ走っていれば判定から外す")
    }

    /// L-b 回帰: delivery をタスクに結び付ける判定。batch の紐付けは origin に
    /// よらず優先し、pending タスクの検索はタスク配信（task）に限る。
    /// 無関係な delivery（broadcast・nudge・relay）の終端が pending タスクの状態を
    /// 変えないようにする。手動再送（manualResend）も検索対象から外す
    /// （N-2 回帰: 未達文の再送が batchID なしで pending タスクを failed にしない）。
    func testDeliveryTaskRecordIDLimitsFallbackToTaskOrigin() {
        let sentAt = Date(timeIntervalSinceReferenceDate: 0)
        let record = TaskRecord(text: "報告", sentAt: sentAt, timeoutSeconds: 600,
                                entries: [TaskEntry(pane: .p1, status: .pending),
                                          TaskEntry(pane: .p2, status: .pending)])
        let records = [record]
        // batch に紐付く場合は origin に限らず使う（一斉送信がタスク追跡で始まったもの）
        XCTAssertEqual(TaskTracker.deliveryTaskRecordID(records: records, pane: .p1,
                                                        batchTaskRecordID: record.id,
                                                        origin: .broadcast),
                       record.id)
        // batch なしのタスク配信は pending タスクを検索してよい
        XCTAssertEqual(TaskTracker.deliveryTaskRecordID(records: records, pane: .p1,
                                                        batchTaskRecordID: nil, origin: .task),
                       record.id)
        // 無関係な origin（手動再送を含む）は pending タスクを検索しない
        for origin in [DeliveryOrigin.broadcast, .nudge, .relay, .manualResend] {
            XCTAssertNil(TaskTracker.deliveryTaskRecordID(records: records, pane: .p1,
                                                          batchTaskRecordID: nil, origin: origin),
                         "\(origin) の delivery はタスクに紐付けない")
        }
        // タスク配信でも対象ペインの pending エントリがなければ nil
        XCTAssertNil(TaskTracker.deliveryTaskRecordID(records: records, pane: .p3,
                                                      batchTaskRecordID: nil, origin: .task))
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
        XCTAssertTrue(js.contains("execCommand('insertText'"))
        // 送信ボタン未出現時は合成 Enter を送らず、呼び出し側の resubmit に委ねる
        XCTAssertTrue(js.contains("no-send-target"))
        XCTAssertFalse(js.contains("KeyboardEvent"))
        XCTAssertTrue(ChatInjector.resubmitFunction.contains("KeyboardEvent"))
        let buttonOnlyJS = ChatInjector.resubmitJS(needle: "長文テスト", buttonOnly: true)
        XCTAssertTrue(buttonOnlyJS.contains("\"buttonOnly\":true"))
        XCTAssertTrue(buttonOnlyJS.contains("長文テスト"))
        let defaultResubJS = ChatInjector.resubmitJS(needle: "長文テスト")
        XCTAssertFalse(defaultResubJS.contains("\"buttonOnly\":true"))
    }
}
