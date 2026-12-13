import XCTest
@testable import MultiMuseCore

final class HistoryRecordTests: XCTestCase {
    func testRoundTripAllKinds() throws {
        let records: [HistoryRecord] = [
            HistoryRecord(kind: .send(targets: [.p1, .p2], text: "報告してください",
                                     results: [PaneSendOutcome(pane: .p1, ok: true, detail: "送信ボタン"),
                                               PaneSendOutcome(pane: .p2, ok: false, detail: "入力欄が見つかりません")])),
            HistoryRecord(kind: .answer(pane: .p3, characters: 120, preview: "進捗は…")),
            HistoryRecord(kind: .stateChange(pane: .p4, from: .generating, to: .idle)),
            HistoryRecord(kind: .nudge(pane: .p2, action: "送信 1/3")),
            HistoryRecord(kind: .relay(from: .p2, to: .p1, characters: 80, auto: true)),
            HistoryRecord(kind: .taskUpdate(taskID: UUID(), pane: .p1, status: .done)),
            HistoryRecord(kind: .delivery(pane: .p2, origin: .broadcast, outcome: "delivered",
                                          attempts: 1, resubmits: 0, elapsed: 2.4,
                                          note: "表示・反応あり")),
            HistoryRecord(kind: .delivery(pane: .p3, origin: .nudge, outcome: "undelivered",
                                          attempts: 0, resubmits: 0, elapsed: 55.0,
                                          note: "承認待ち")),
        ]
        let jsonl = records.compactMap { HistoryCodec.encodeLine($0) }.joined(separator: "\n")
        XCTAssertTrue(jsonl.contains("\n"), "JSONL は行で分かれる")
        let decoded = HistoryCodec.decode(jsonl)
        XCTAssertEqual(decoded.count, records.count)
        XCTAssertEqual(decoded, records)
    }

    func testDecodeIgnoresBrokenLines() {
        let good = HistoryCodec.encodeLine(HistoryRecord(kind: .nudge(pane: .p1, action: "x")))!
        let decoded = HistoryCodec.decode("broken line\n\(good)\n{bad json\n")
        XCTAssertEqual(decoded.count, 1)
    }

    func testSummaries() throws {
        let rec = HistoryRecord(kind: .stateChange(pane: .p3, from: .unknown, to: .idle))
        XCTAssertTrue(rec.summary().contains("3号 状態: 不明 → 入力待ち"))
        XCTAssertEqual(rec.kindName(), "状態")
        let answer = HistoryRecord(kind: .answer(pane: .p1, characters: 42, preview: "テスト"))
        XCTAssertTrue(answer.summary().contains("42 文字"))
    }

    /// .delivery のサマリと種別名（設計 §4.2 の形式）。
    func testDeliverySummaryAndKindName() {
        let delivered = HistoryRecord(kind: .delivery(pane: .p2, origin: .broadcast, outcome: "delivered",
                                                      attempts: 1, resubmits: 0, elapsed: 2.4,
                                                      note: "表示・反応あり"))
        XCTAssertTrue(delivered.summary().contains("2号 到達確認: 到達"))
        XCTAssertTrue(delivered.summary().contains("表示・反応あり"))
        XCTAssertTrue(delivered.summary().contains("ブロードキャスト"))
        XCTAssertEqual(delivered.kindName(), "到達")
        let undelivered = HistoryRecord(kind: .delivery(pane: .p3, origin: .nudge, outcome: "undelivered",
                                                        attempts: 1, resubmits: 2, elapsed: 55.0,
                                                        note: "承認待ち"))
        XCTAssertEqual(undelivered.summary(),
                       "3号 到達確認: 未達（承認待ち、注入 1 回、55.0 秒、ナッジ）・再送クリック 2 回")
        XCTAssertEqual(undelivered.kindName(), "到達")
    }

    func testMarkdownExport() throws {
        let records: [HistoryRecord] = [
            HistoryRecord(kind: .send(targets: [.p1], text: "状態は?", results: [PaneSendOutcome(pane: .p1, ok: true)])),
            HistoryRecord(kind: .answer(pane: .p1, characters: 10, preview: "正常です")),
        ]
        let md = HistoryCodec.markdown(records: records)
        XCTAssertTrue(md.contains("# multi-muse 履歴"))
        XCTAssertTrue(md.contains("1号"))
        XCTAssertTrue(md.contains("> 正常です"))
    }
}
