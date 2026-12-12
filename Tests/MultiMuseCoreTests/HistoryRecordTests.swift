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
