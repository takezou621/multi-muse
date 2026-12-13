import XCTest
@testable import MultiMuseCore

/// 到達確認の状態機械（DeliveryTracker）のテスト。
/// 観測列は Tests/Fixtures/delivery_scenarios.json（Python の test_delivery.py と共有）で
/// 定義し、同じ表を両方の実装が通すことで macOS / Omarchy の同等性を検証する。
final class DeliveryTrackerTests: XCTestCase {

    // MARK: - Fixture

    private struct ScenarioFixture: Decodable {
        var scenarios: [Scenario]
        struct Scenario: Decodable {
            var name: String
            var requireEmptyInput: Bool?
            var baseline: DeliveryBaseline?
            var steps: [Step]
            var expect: Expect

            struct Step: Decodable {
                var t: Double
                var paneState: String?
                var isLoading: Bool?
                var probe: DeliveryProbeResult?
                var expectAction: String
                var expectRequireEmpty: Bool?
                var expectPhase: DeliveryPhase?
                var expectIssue: DeliveryIssue?
                var injectResult: ChatInjector.SendResult?
                var resubmitOk: Bool?
            }

            struct Expect: Decodable {
                var phase: DeliveryPhase
                var attempts: Int?
                var resubmits: Int?
                var appearanceVerified: Bool?
                var duplicateSuspected: Bool?
                var issue: DeliveryIssue?
                var elapsed: Double?
                var tAppear: Double?
                var tReact: Double?
                var expectNoAppear: Bool?
                /// H1: resubmit の前に baseline が確定していることを検証する
                var baseline: DeliveryBaseline?
            }
        }
    }

    private static func loadFixture() -> ScenarioFixture {
        let url = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()   // Tests/MultiMuseCoreTests/
            .deletingLastPathComponent()   // Tests/
            .deletingLastPathComponent()   // repo root
            .appendingPathComponent("Tests/Fixtures/delivery_scenarios.json")
        do {
            return try JSONDecoder().decode(ScenarioFixture.self, from: Data(contentsOf: url))
        } catch {
            fatalError("delivery_scenarios.json を読めません: \(error)")
        }
    }

    /// シナリオを実行し、アクション列と最終状態を検証する。
    private func runScenario(_ name: String, file: StaticString = #filePath, line: UInt = #line) {
        let fixture = Self.loadFixture()
        guard let scenario = fixture.scenarios.first(where: { $0.name == name }) else {
            XCTFail("シナリオ \(name) が fixture にありません", file: file, line: line)
            return
        }
        let startedAt = Date(timeIntervalSinceReferenceDate: 0)
        let delivery = Delivery(pane: .p1, origin: .broadcast, text: "到達確認テストの送信文",
                                requireEmptyInput: scenario.requireEmptyInput ?? false,
                                startedAt: startedAt)
        if let baseline = scenario.baseline {
            delivery.setBaseline(baseline)
        }
        for step in scenario.steps {
            let when = startedAt.addingTimeInterval(step.t)
            let obs = DeliveryObservation(now: when,
                                          paneState: step.paneState.flatMap(PaneState.init(rawValue:)),
                                          probe: step.probe,
                                          isLoading: step.isLoading ?? false)
            let action = delivery.next(obs)
            let context = "[\(name)] t=\(step.t)"
            switch step.expectAction {
            case "wait":
                XCTAssertEqual(action, .wait, context, file: file, line: line)
            case "inject":
                guard case .inject(let requireEmpty) = action else {
                    XCTFail("\(context): inject を期待したが \(action)", file: file, line: line)
                    return
                }
                if let expected = step.expectRequireEmpty {
                    XCTAssertEqual(requireEmpty, expected, "\(context) requireEmptyInput", file: file, line: line)
                }
            case "resubmit":
                XCTAssertEqual(action, .resubmit, context, file: file, line: line)
            case "finishDelivered":
                XCTAssertEqual(action, .finishDelivered, context, file: file, line: line)
            case "finishUndelivered":
                guard case .finishUndelivered(let issue) = action else {
                    XCTFail("\(context): finishUndelivered を期待したが \(action)", file: file, line: line)
                    return
                }
                if let expected = step.expectIssue {
                    XCTAssertEqual(issue, expected, "\(context) issue", file: file, line: line)
                }
            default:
                XCTFail("\(context): 未知の期待アクション \(step.expectAction)", file: file, line: line)
            }
            if action == .wait {
                if let expected = step.expectPhase {
                    XCTAssertEqual(delivery.phase, expected, "\(context) phase", file: file, line: line)
                }
                if let expected = step.expectIssue {
                    XCTAssertEqual(delivery.issue, expected, "\(context) issue", file: file, line: line)
                }
            }
            // アクションの効果を適用する
            if case .inject = action, let result = step.injectResult {
                delivery.recordInjection(result, at: when)
            }
            if case .resubmit = action {
                delivery.recordResubmit(ok: step.resubmitOk ?? true, at: when)
            }
        }
        // 最終状態
        let expected = scenario.expect
        let snapshot = delivery.snapshot()
        XCTAssertEqual(delivery.phase, expected.phase, "[\(name)] phase", file: file, line: line)
        if let v = expected.attempts {
            XCTAssertEqual(delivery.attempts, v, "[\(name)] attempts", file: file, line: line)
        }
        if let v = expected.resubmits {
            XCTAssertEqual(delivery.resubmits, v, "[\(name)] resubmits", file: file, line: line)
        }
        if let v = expected.appearanceVerified {
            XCTAssertEqual(delivery.appearanceVerified, v, "[\(name)] appearanceVerified", file: file, line: line)
        }
        if let v = expected.duplicateSuspected {
            XCTAssertEqual(delivery.duplicateSuspected, v, "[\(name)] duplicateSuspected", file: file, line: line)
        }
        if let issue = expected.issue {
            XCTAssertEqual(delivery.issue, issue, "[\(name)] issue", file: file, line: line)
        } else {
            XCTAssertNil(delivery.issue, "[\(name)] issue は nil", file: file, line: line)
        }
        if let v = expected.elapsed {
            XCTAssertEqual(snapshot.elapsed, v, accuracy: 0.001, "[\(name)] elapsed", file: file, line: line)
        }
        if let v = expected.tAppear {
            XCTAssertEqual(snapshot.tAppear ?? -1, v, accuracy: 0.001, "[\(name)] tAppear", file: file, line: line)
        }
        if let v = expected.tReact {
            XCTAssertEqual(snapshot.tReact ?? -1, v, accuracy: 0.001, "[\(name)] tReact", file: file, line: line)
        }
        if expected.expectNoAppear == true {
            XCTAssertNil(delivery.appearedAt, "[\(name)] 出現を検知していないこと", file: file, line: line)
        }
        if let expectedBaseline = expected.baseline {
            XCTAssertEqual(delivery.baseline, expectedBaseline, "[\(name)] baseline", file: file, line: line)
        }
        // 未達の通知は 55 秒 deadline + ループ遅延を含めて 60 秒以内
        if delivery.phase == .undelivered {
            XCTAssertLessThanOrEqual(snapshot.elapsed, 56.0, "[\(name)] 未達通知までの秒数", file: file, line: line)
        }
    }

    // MARK: - 共有シナリオ表

    func testNormalDelivered() { runScenario("normal-delivered") }
    func testLateAppearance6s() { runScenario("late-appearance-6s") }
    func testDisappearReinjectThenNotAppeared() { runScenario("disappear-reinject-then-not-appeared") }
    func testSendNotExecutedResubmits() { runScenario("send-not-executed-resubmits") }
    func testSendNotConfirmedThenAppears() { runScenario("send-not-confirmed-then-appears") }
    func testAppearanceNoReaction() { runScenario("appearance-no-reaction") }
    func testReactionWithoutAppearance() { runScenario("reaction-without-appearance") }
    func testWaitApproval() { runScenario("wait-approval") }
    func testWaitLoggedOut() { runScenario("wait-logged-out") }
    func testGeneratingThenIdleInjects() { runScenario("generating-then-idle-injects") }
    func testWaitOffChat() { runScenario("wait-off-chat") }
    func testWaitLoading() { runScenario("wait-loading") }
    func testWaitDraft() { runScenario("wait-draft") }
    func testDuplicateSuspected() { runScenario("duplicate-suspected") }
    func testLastBlockFallback() { runScenario("last-block-fallback") }
    func testJsMismatchImmediate() { runScenario("js-mismatch-immediate") }
    func testResubmitFromStaleInput() { runScenario("resubmit-from-stale-input") }
    func testDetectorBlindNoReinject() { runScenario("detector-blind-no-reinject") }
    func testExistingConversationReinjects() { runScenario("existing-conversation-reinjects") }
    func testResubmitFailedWaitsInterval() { runScenario("resubmit-failed-waits-interval") }
    func testProbeJsMismatchImmediate() { runScenario("probe-js-mismatch-immediate") }
    func testEvaluateFailedWaitsAppearTimeout() { runScenario("evaluate-failed-waits-appear-timeout") }

    // MARK: - 直接テスト

    /// DeliveryProbeResult が欠けたキーを許容してデコードすること。
    func testProbeResultToleratesMissingKeys() {
        let result = DeliveryProbeResult.decode(#"{"ok": true}"#)
        XCTAssertNotNil(result)
        XCTAssertTrue(result?.ok ?? false)
        XCTAssertEqual(result?.inputPresent, false)
        XCTAssertEqual(result?.inputEmpty, true)
        XCTAssertEqual(result?.userMatches, 0)
        XCTAssertEqual(result?.userTotal, 0)
        XCTAssertNil(result?.lastAssistantSig)
        XCTAssertEqual(result?.samples, [])
        let failure = DeliveryProbeResult.decode(#"{"ok": false, "reason": "not-muse-host"}"#)
        XCTAssertEqual(failure?.reason, "not-muse-host")
        XCTAssertNil(DeliveryProbeResult.decode("not-json"))
    }

    /// スナップショットが実際に送信した時刻（lastSentAt）を持つこと（N1 回帰）。
    /// タスクの完了判定はこの時刻を「送信以降」の基準にする。
    func testSnapshotRecordsLastSentAt() {
        let startedAt = Date(timeIntervalSinceReferenceDate: 0)
        let delivery = Delivery(pane: .p1, origin: .broadcast, text: "テスト",
                                requireEmptyInput: false, startedAt: startedAt)
        XCTAssertNil(delivery.snapshot().lastSentAt, "送信前は nil")
        delivery.recordInjection(ChatInjector.SendResult(ok: true),
                                 at: startedAt.addingTimeInterval(1.2))
        XCTAssertEqual(delivery.snapshot().lastSentAt, startedAt.addingTimeInterval(1.2),
                       "注入 ok の時刻が入る")
        // 注入前の失敗では記録されない
        let beforeInject = Delivery(pane: .p2, origin: .broadcast, text: "テスト",
                                    requireEmptyInput: false, startedAt: startedAt)
        beforeInject.recordInjection(ChatInjector.SendResult(ok: false, reason: "no-input"),
                                     at: startedAt.addingTimeInterval(1))
        XCTAssertNil(beforeInject.snapshot().lastSentAt)
    }

    /// relay から見て「書き込み済みの可能性がある」注入結果（M-1 回帰）。
    /// evaluate-failed は書き込みの成否が不明だが実際には送信されている可能性が
    /// あるので relay を再試行（defer）せず delivery に任せる。cancellable は
    /// この否定と一致する。
    func testWroteOrPossiblySent() {
        XCTAssertFalse(Delivery.wroteOrPossiblySent(nil))
        XCTAssertTrue(Delivery.wroteOrPossiblySent(ChatInjector.SendResult(ok: true)))
        XCTAssertTrue(Delivery.wroteOrPossiblySent(
            ChatInjector.SendResult(ok: false, reason: "send-not-executed")))
        XCTAssertTrue(Delivery.wroteOrPossiblySent(
            ChatInjector.SendResult(ok: false, reason: "send-not-confirmed")))
        XCTAssertTrue(Delivery.wroteOrPossiblySent(
            ChatInjector.SendResult(ok: false, reason: "evaluate-failed")),
            "書き込み済みの可能性があるため relay を再試行しない")
        XCTAssertFalse(Delivery.wroteOrPossiblySent(
            ChatInjector.SendResult(ok: false, reason: "no-input")))
        XCTAssertFalse(Delivery.wroteOrPossiblySent(
            ChatInjector.SendResult(ok: false, reason: "not-muse-host")))
    }

    /// relay の見送りで delivery を止めてよいかの判定（N3 回帰）。
    /// evaluate-failed（タイムアウトを含む評価失敗）は書き込みまで至ったか不明なので
    /// 「結果不明」として扱い、delivery を止めない（baseline で出現・反応を追跡できる）。
    func testCancellableFirstInjection() {
        XCTAssertTrue(Delivery.cancellable(firstInjection: nil), "注入結果がなければ止めてよい")
        XCTAssertFalse(Delivery.cancellable(firstInjection: ChatInjector.SendResult(ok: true)))
        XCTAssertFalse(Delivery.cancellable(
            firstInjection: ChatInjector.SendResult(ok: false, reason: "send-not-executed")))
        XCTAssertFalse(Delivery.cancellable(
            firstInjection: ChatInjector.SendResult(ok: false, reason: "send-not-confirmed")))
        XCTAssertFalse(Delivery.cancellable(
            firstInjection: ChatInjector.SendResult(ok: false, reason: "evaluate-failed")),
            "結果不明（タイムアウト含む）は止めない")
        XCTAssertTrue(Delivery.cancellable(
            firstInjection: ChatInjector.SendResult(ok: false, reason: "no-input")),
            "注入前に確定した失敗は止めてよい")
        XCTAssertTrue(Delivery.cancellable(
            firstInjection: ChatInjector.SendResult(ok: false, reason: "not-muse-host")))
    }

    /// 待機理由 → relay 見送り reason コードの写像（M5 回帰）。
    /// probeFailed は「注入前の probe 失敗」で書き込みを試みていないため、
    /// 書き込みの成否不明の注入時 evaluate-failed とは別コードにする（N-3 回帰）。
    /// 承認待ちは pane-busy（実行待ち）と別コードにして上限カウントの対象にする（N-1b 回帰）。
    func testDeferralReasonMapping() {
        XCTAssertEqual(Delivery.deferralReason(for: .draftPresent), "input-not-empty")
        XCTAssertEqual(Delivery.deferralReason(for: .generating), "pane-generating")
        XCTAssertEqual(Delivery.deferralReason(for: .approvalWaiting), "pane-approval-waiting",
                       "承認待ちは実行待ち（pane-busy / pane-queued）と別コード")
        XCTAssertEqual(Delivery.deferralReason(for: .loggedOut), "pane-logged-out")
        XCTAssertEqual(Delivery.deferralReason(for: .offChat), "host-unknown")
        XCTAssertEqual(Delivery.deferralReason(for: .loading), "host-unknown")
        XCTAssertEqual(Delivery.deferralReason(for: .probeFailed), "probe-failed",
                       "注入前の probe 失敗は注入時の evaluate-failed と別コード")
        XCTAssertNil(Delivery.deferralReason(for: .injectFailed))
        XCTAssertNil(Delivery.deferralReason(for: .sendButtonMissing))
        XCTAssertNil(Delivery.deferralReason(for: .sendNotConfirmed))
        XCTAssertNil(Delivery.deferralReason(for: .notAppeared))
        XCTAssertNil(Delivery.deferralReason(for: .noReaction))
        XCTAssertNil(Delivery.deferralReason(for: .jsMismatch))
    }

    /// N-1 / N-1b 回帰: relay の上限カウント判定は reason コードに対してだけ効く。
    /// - deferralReason が返すすべてのコードは見送り再試行の対象。
    /// - 上限カウントの対象外は pane-queued（delivery の実行待ち）だけで、
    ///   承認待ち・生成中・probe 失敗はカウント対象（無限再試行を防ぐ）。
    /// - 日本語の表示文言はコードと一致しないのでカウント対象になる（判定には
    ///   コードを渡すこと。日本語文を渡す実装だと pane-queued の除外が壊れる）。
    func testDeferralReasonsAlignWithRelayGuard() {
        XCTAssertFalse(RelayGuard.countsTowardDeferralLimit(reason: "pane-queued"),
                       "実行待ちだけが上限カウントの対象外")
        for issue in DeliveryIssue.allCases {
            guard let reason = Delivery.deferralReason(for: issue) else { continue }
            XCTAssertTrue(RelayGuard.isRetriable(reason: reason),
                          "\(reason) は見送り再試行の対象")
            XCTAssertTrue(RelayGuard.countsTowardDeferralLimit(reason: reason),
                          "\(reason) は上限カウントの対象（無限再試行を防ぐ）")
        }
        XCTAssertTrue(RelayGuard.countsTowardDeferralLimit(reason: "承認待ちのため送信を保留中"),
                      "日本語文はコードと一致しないのでカウント対象になる")
        XCTAssertTrue(RelayGuard.isRetriable(reason: "probe-failed"))
        XCTAssertFalse(RelayGuard.isRetriable(reason: "not-muse-host"),
                       "恒久的な拒否は再試行しない")
    }

    /// 見送り reason コードの表示文言（N-1b / N-3 回帰）。
    /// キュー待ちが「承認待ち」と誤表示されないこと、probe-failed が
    /// evaluate-failed の文言（ページの評価に失敗しました）と別であること。
    func testDeferralReasonJapanese() {
        XCTAssertEqual(ChatInjector.SendResult(ok: false, reason: "pane-queued").failureReasonJP,
                       "他の送信の完了を待っています")
        XCTAssertEqual(ChatInjector.SendResult(ok: false, reason: "pane-approval-waiting").failureReasonJP,
                       "承認待ちのため送信を保留中")
        XCTAssertEqual(ChatInjector.SendResult(ok: false, reason: "probe-failed").failureReasonJP,
                       "ページ状態を確認できません")
        XCTAssertNotEqual(ChatInjector.SendResult(ok: false, reason: "probe-failed").failureReasonJP,
                          ChatInjector.SendResult(ok: false, reason: "evaluate-failed").failureReasonJP)
    }

    /// 再送クリックは maxResubmits で打ち止めになること。
    func testResubmitBudgetExhausted() {
        let startedAt = Date(timeIntervalSinceReferenceDate: 0)
        let delivery = Delivery(pane: .p1, origin: .broadcast, text: "テスト",
                                requireEmptyInput: false, startedAt: startedAt)
        delivery.setBaseline(DeliveryBaseline())
        let needleProbe = DeliveryProbeResult(ok: true, inputPresent: true, inputEmpty: false,
                                              inputHasNeedle: true)
        delivery.recordInjection(ChatInjector.SendResult(ok: true), at: startedAt.addingTimeInterval(0.5))
        XCTAssertEqual(delivery.next(DeliveryObservation(now: startedAt.addingTimeInterval(3),
                                                         paneState: .idle, probe: needleProbe, isLoading: false)),
                       .resubmit)
        delivery.recordResubmit(ok: true, at: startedAt.addingTimeInterval(3))
        XCTAssertEqual(delivery.next(DeliveryObservation(now: startedAt.addingTimeInterval(5),
                                                         paneState: .idle, probe: needleProbe, isLoading: false)),
                       .resubmit)
        delivery.recordResubmit(ok: true, at: startedAt.addingTimeInterval(5))
        // 予算を使い切った後は resubmit しない。出現タイムアウト後は
        // 送信文が入力欄に残っているので「送信未確認」の issue が立つ
        XCTAssertEqual(delivery.next(DeliveryObservation(now: startedAt.addingTimeInterval(13.5),
                                                         paneState: .idle, probe: needleProbe, isLoading: false)),
                       .wait)
        XCTAssertEqual(delivery.resubmits, 2)
        XCTAssertEqual(delivery.attempts, 1)
        XCTAssertEqual(delivery.issue, .sendNotConfirmed)
    }

    /// P2 回帰: ボタン出現待ちポーリング（1.5s）+ クリア待ち（0.7s）= 2.2s を超える
    /// 余裕を injectionReserveSeconds（3.0s）として確保すること。
    func testStandardInjectionReserveCoversPollingAndClearWait() {
        XCTAssertEqual(DeliveryTiming.standard.injectionReserveSeconds, 3.0)
        XCTAssertGreaterThan(DeliveryTiming.standard.injectionReserveSeconds, 2.2)
    }

    /// 待機中に観測した generating は反応と数えない（送信後のみ反応とみなす）。
    func testPreSendGeneratingIsNotReaction() {
        let startedAt = Date(timeIntervalSinceReferenceDate: 0)
        let delivery = Delivery(pane: .p1, origin: .broadcast, text: "テスト",
                                requireEmptyInput: false, startedAt: startedAt)
        delivery.setBaseline(DeliveryBaseline())
        XCTAssertEqual(delivery.next(DeliveryObservation(now: startedAt.addingTimeInterval(1),
                                                         paneState: .generating,
                                                         probe: DeliveryProbeResult(ok: true, inputPresent: true),
                                                         isLoading: false)),
                       .wait)
        XCTAssertNil(delivery.reaction)
        XCTAssertFalse(delivery.isTerminal)
    }

    /// 終端後の recordInjection / recordResubmit は何も変えない（遅着きの結果で
    /// phase・attempts・resubmits を壊さない）。
    func testTerminalIgnoresRecords() {
        let startedAt = Date(timeIntervalSinceReferenceDate: 0)
        let delivery = Delivery(pane: .p1, origin: .broadcast, text: "テスト",
                                requireEmptyInput: false, startedAt: startedAt)
        delivery.setBaseline(DeliveryBaseline())
        delivery.next(DeliveryObservation(now: startedAt.addingTimeInterval(0.5),
                                          paneState: .idle,
                                          probe: DeliveryProbeResult(ok: true, inputPresent: true),
                                          isLoading: false))
        // 注入して反応を観測し delivered に確定させる
        let injected = delivery.next(DeliveryObservation(now: startedAt.addingTimeInterval(1),
                                                         paneState: .idle,
                                                         probe: DeliveryProbeResult(ok: true, inputPresent: true),
                                                         isLoading: false))
        guard case .inject = injected else {
            return XCTFail("inject を期待したが \(injected)")
        }
        delivery.recordInjection(ChatInjector.SendResult(ok: true), at: startedAt.addingTimeInterval(1))
        XCTAssertEqual(delivery.next(DeliveryObservation(now: startedAt.addingTimeInterval(1.5),
                                                         paneState: .generating,
                                                         probe: DeliveryProbeResult(ok: true, inputPresent: true),
                                                         isLoading: false)),
                       .finishDelivered)
        let attemptsBefore = delivery.attempts
        let resubmitsBefore = delivery.resubmits

        // 終端後に遅着きの注入結果と resubmit 結果が届いても無視される
        delivery.recordInjection(ChatInjector.SendResult(ok: true), at: startedAt.addingTimeInterval(10))
        delivery.recordInjection(ChatInjector.SendResult(ok: false, reason: "js-mismatch"),
                                 at: startedAt.addingTimeInterval(10.5))
        delivery.recordResubmit(ok: true, at: startedAt.addingTimeInterval(11))
        XCTAssertEqual(delivery.phase, .delivered)
        XCTAssertEqual(delivery.attempts, attemptsBefore, "終端後の recordInjection で attempts が増えない")
        XCTAssertEqual(delivery.resubmits, resubmitsBefore, "終端後の recordResubmit で resubmits が増えない")
        XCTAssertEqual(delivery.issue, nil, "終端後の遅着きの失敗で issue が書き換わらない")
    }
}
