import XCTest
@testable import MultiMuseCore

final class NudgeSchedulerTests: XCTestCase {
    private let t0 = Date(timeIntervalSince1970: 1_000_000)

    func testFirstTickSendsImmediately() {
        var s = NudgeScheduler(config: NudgeConfig(intervalMinutes: 5, maxCount: 3, presetIndex: 0))
        XCTAssertEqual(s.tick(now: t0, state: .idle), .sent)
        XCTAssertEqual(s.sentCount, 1)
        XCTAssertEqual(s.remaining, 2)
    }

    func testIntervalSpacing() {
        var s = NudgeScheduler(config: NudgeConfig(intervalMinutes: 5, maxCount: 3, presetIndex: 0))
        XCTAssertEqual(s.tick(now: t0, state: .idle), .sent)
        XCTAssertEqual(s.tick(now: t0.addingTimeInterval(60), state: .idle), .noAction)
        XCTAssertEqual(s.tick(now: t0.addingTimeInterval(299), state: .idle), .noAction)
        XCTAssertEqual(s.tick(now: t0.addingTimeInterval(300), state: .idle), .sent)
        XCTAssertEqual(s.sentCount, 2)
    }

    func testCapStops() {
        var s = NudgeScheduler(config: NudgeConfig(intervalMinutes: 1, maxCount: 2, presetIndex: 0))
        XCTAssertEqual(s.tick(now: t0, state: .idle), .sent)
        XCTAssertTrue(s.tick(now: t0.addingTimeInterval(61), state: .idle) == .sent || s.stopped)
        // 上限到達後は送らない
        let outcome = s.tick(now: t0.addingTimeInterval(200), state: .idle)
        if case .stopped = outcome {} else if outcome != .noAction {
            XCTFail("上限後は送信しない: got \(outcome)")
        }
        XCTAssertTrue(s.finished)
        XCTAssertEqual(s.sentCount, 2)
    }

    func testStopsOnGenerating() {
        var s = NudgeScheduler(config: NudgeConfig(intervalMinutes: 5, maxCount: 5, presetIndex: 0))
        XCTAssertEqual(s.tick(now: t0, state: .idle), .sent)
        if case .stopped(let reason) = s.tick(now: t0.addingTimeInterval(10), state: .generating) {
            XCTAssertTrue(reason.contains("生成"), reason)
        } else {
            XCTFail("generating で停止するべき")
        }
        XCTAssertTrue(s.finished)
        // 停止後は再開しない
        XCTAssertEqual(s.tick(now: t0.addingTimeInterval(600), state: .idle), .noAction)
    }

    func testStopsOnApprovalAndLogout() {
        var s = NudgeScheduler(config: NudgeConfig(intervalMinutes: 5, maxCount: 5, presetIndex: 0))
        if case .stopped = s.tick(now: t0, state: .approvalWaiting) {} else { XCTFail() }
        var s2 = NudgeScheduler(config: NudgeConfig(intervalMinutes: 5, maxCount: 5, presetIndex: 0))
        if case .stopped = s2.tick(now: t0, state: .loggedOut) {} else { XCTFail() }
    }

    func testUnknownStateDoesNotSendUntilProbed() {
        var s = NudgeScheduler(config: NudgeConfig(intervalMinutes: 1, maxCount: 3, presetIndex: 0))
        XCTAssertEqual(s.tick(now: t0, state: .unknown), .noAction, "未プローブ（unknown）のうちには送らない")
        XCTAssertEqual(s.sentCount, 0)
        // 実状態（idle）が観測されてから送る
        XCTAssertEqual(s.tick(now: t0.addingTimeInterval(100), state: .idle), .sent)
        XCTAssertEqual(s.sentCount, 1)
    }

    func testUnknownGracePeriodStops() {
        var s = NudgeScheduler(config: NudgeConfig(intervalMinutes: 1, maxCount: 3, presetIndex: 0))
        XCTAssertEqual(s.tick(now: t0, state: .unknown), .noAction)
        XCTAssertEqual(s.tick(now: t0.addingTimeInterval(59), state: .unknown), .noAction)
        if case .stopped(let reason) = s.tick(now: t0.addingTimeInterval(60), state: .unknown) {
            XCTAssertTrue(reason.contains("判定できない"), reason)
        } else {
            XCTFail("unknown 継続では 60 秒後に停止するべき")
        }
        XCTAssertTrue(s.finished)
    }

    func testRemainingNeverNegative() {
        var s = NudgeScheduler(config: NudgeConfig(intervalMinutes: 1, maxCount: 1, presetIndex: 0))
        _ = s.tick(now: t0, state: .idle)
        XCTAssertEqual(s.remaining, 0)
    }

    func testConfigClamping() {
        let c = NudgeConfig(intervalMinutes: 0, maxCount: 0, presetIndex: 0)
        XCTAssertEqual(c.effectiveInterval, 60)
        XCTAssertEqual(c.effectiveMaxCount, 1)
    }
}
