import XCTest
@testable import MultiMuseCore

final class PaneStateProbeTests: XCTestCase {
    private func decode(_ json: String) -> PaneProbeSignals? {
        PaneStateProbe.decode(json)
    }

    func testDecodeFromJSONString() throws {
        let json = """
        {"stopButton":true,"typingIndicator":false,"loginForm":false,"approvalDialog":false,
         "approvalSamples":[],"sendButton":false,"chatInputPresent":true,"chatInputEmpty":true,
         "url":"https://muse.ai/","samples":["stop:停止"]}
        """
        let s = try XCTUnwrap(decode(json))
        XCTAssertTrue(s.stopButton)
        XCTAssertTrue(s.chatInputPresent)
        XCTAssertEqual(PaneStateProbe.map(s), .generating)
    }

    func testDecodeGarbageReturnsNil() {
        XCTAssertNil(decode("not json"))
    }

    func testLoggedOutHasTopPriority() {
        var s = PaneProbeSignals()
        s.loginForm = true
        s.approvalDialog = true
        s.stopButton = true
        s.chatInputPresent = true
        s.sendButton = true
        XCTAssertEqual(PaneStateProbe.map(s), .loggedOut)
    }

    func testApprovalDialogBeatsGenerating() {
        var s = PaneProbeSignals()
        s.approvalDialog = true
        s.stopButton = true
        XCTAssertEqual(PaneStateProbe.map(s), .approvalWaiting)
    }

    func testGeneratingByStopButtonOrTypingIndicator() {
        var s = PaneProbeSignals()
        s.stopButton = true
        XCTAssertEqual(PaneStateProbe.map(s), .generating)
        var s2 = PaneProbeSignals()
        s2.typingIndicator = true
        XCTAssertEqual(PaneStateProbe.map(s2), .generating)
    }

    func testIdleRequiresChatInput() {
        var s = PaneProbeSignals()
        s.chatInputPresent = true
        s.sendButton = true
        XCTAssertEqual(PaneStateProbe.map(s), .idle)
        // 空欄時は送信ボタンが無い実 DOM でも、入力欄があれば入力待ち
        s.sendButton = false
        XCTAssertEqual(PaneStateProbe.map(s), .idle)
        var s2 = PaneProbeSignals()
        s2.sendButton = true
        XCTAssertEqual(PaneStateProbe.map(s2), .unknown)
    }

    func testEmptySignalsAreUnknown() {
        XCTAssertEqual(PaneStateProbe.map(PaneProbeSignals()), .unknown)
    }

    func testJapaneseLabels() {
        XCTAssertEqual(PaneState.unknown.japanese, "不明")
        XCTAssertEqual(PaneState.generating.japanese, "生成中")
        XCTAssertEqual(PaneState.approvalWaiting.japanese, "承認待ち")
        XCTAssertEqual(PaneState.loggedOut.japanese, "未ログイン")
        XCTAssertEqual(PaneState.idle.japanese, "入力待ち")
    }
}
