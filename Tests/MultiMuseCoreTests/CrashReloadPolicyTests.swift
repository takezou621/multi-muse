import XCTest
@testable import MultiMuseCore

/// Web コンテンツプロセス異常終了の再読込ポリシー（CrashReloadPolicy）のテスト。
/// Omarchy 版 tests/test_crash_policy.py と同じ観点（バックオフ・窓内上限・reset）。
final class CrashReloadPolicyTests: XCTestCase {

    func testBackoffSequence() {
        var policy = CrashReloadPolicy()
        let t0 = 1000.0
        let delays = (0..<5).map { policy.record(now: t0 + Double($0) * 2).delay }
        XCTAssertEqual(delays, [1, 2, 4, 8, 16])
    }

    func testDelayCap() {
        var policy = CrashReloadPolicy()
        var t = 0.0
        var lastDelay: TimeInterval?
        // 窓外に離しながら 12 回クラッシュさせる（待ちの間は再読込が起きる想定）
        for _ in 0..<12 {
            let decision = policy.record(now: t)
            if decision.action == .stop { break }
            lastDelay = decision.delay
            t += 61   // 窓をまたぐ（窓内カウントは 1 に戻る）
        }
        XCTAssertEqual(lastDelay, 30, "2^(n-1) が上限を超えた後は上限に張り付く")
    }

    func testSixthCrashInWindowStops() {
        var policy = CrashReloadPolicy()
        let t0 = 500.0
        let actions = (0..<6).map { policy.record(now: t0 + Double($0) * 3).action }
        XCTAssertEqual(Array(actions[0..<5]), Array(repeating: .reload, count: 5))
        XCTAssertEqual(actions[5], .stop)
    }

    func testStopDecisionReportsWindowAndTotal() {
        var policy = CrashReloadPolicy()
        let t0 = 0.0
        for i in 0..<5 {
            let decision = policy.record(now: t0 + Double(i))
            XCTAssertEqual(decision.windowCount, i + 1)
            XCTAssertEqual(decision.total, i + 1)
        }
        let decision = policy.record(now: t0 + 5)
        XCTAssertEqual(decision.action, .stop)
        XCTAssertEqual(decision.windowCount, 6)
        XCTAssertEqual(decision.total, 6)
        XCTAssertEqual(decision.delay, 0, "stop 時に delay は使わない")
    }

    func testWindowResetAllowsReloadAgain() {
        var policy = CrashReloadPolicy()
        let t0 = 0.0
        for i in 0..<5 {
            XCTAssertEqual(policy.record(now: t0 + Double(i)).action, .reload)
        }
        // 60 秒より前の記録はすべて窓の外（スライディング窓）。
        // 十分離れれば窓内カウントは 1 に戻り、再読込が許される
        let decision = policy.record(now: t0 + 180)
        XCTAssertEqual(decision.action, .reload)
        XCTAssertEqual(decision.windowCount, 1)
        XCTAssertEqual(decision.total, 6)
    }

    func testResetClearsEverything() {
        var policy = CrashReloadPolicy()
        for i in 0..<4 { _ = policy.record(now: Double(i)) }
        policy.reset()
        let decision = policy.record(now: 100)
        XCTAssertEqual(decision.action, .reload)
        XCTAssertEqual(decision.delay, 1, "reset 後は最初の待ちに戻る")
        XCTAssertEqual(decision.total, 1)
        XCTAssertEqual(decision.windowCount, 1)
    }

    func testManualReloadSemantics() {
        // stop 後に手動再読込で reset → また通常運用に戻る
        var policy = CrashReloadPolicy()
        for i in 0..<6 { _ = policy.record(now: Double(i)) }
        XCTAssertEqual(policy.record(now: 6).action, .stop)
        policy.reset()
        XCTAssertEqual(policy.record(now: 100).action, .reload)
    }

    func testSlowCrashesKeepBackoffGrowing() {
        // 窓が切れても累計でバックオフは進む（安定しない限り待ちが短く戻らない）
        var policy = CrashReloadPolicy()
        var t = 0.0
        var delays: [TimeInterval] = []
        for _ in 0..<3 {
            let decision = policy.record(now: t)
            delays.append(decision.delay)
            t += 61
        }
        XCTAssertEqual(delays, [1, 2, 4])
    }

    func testCustomLimits() {
        var policy = CrashReloadPolicy(windowSeconds: 10, maxReloadsPerWindow: 1,
                                       baseDelay: 0.5, maxDelay: 2)
        XCTAssertEqual(policy.record(now: 0).delay, 0.5)
        XCTAssertEqual(policy.record(now: 1).action, .stop)
        // 窓外で再開後、累計 3 回目のバックオフは 0.5 * 2^2（上限 2）
        XCTAssertEqual(policy.record(now: 11).delay, 2)
    }

    func testBoundaryExactlyWindowIsOutside() {
        var policy = CrashReloadPolicy()
        policy.record(now: 0)
        // now - t == windowSeconds は窓の外（< windowSeconds だけを窓内とする）
        let decision = policy.record(now: 60)
        XCTAssertEqual(decision.windowCount, 1)
    }
}
