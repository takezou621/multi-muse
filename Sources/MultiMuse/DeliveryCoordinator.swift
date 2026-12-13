import Foundation
import MultiMuseCore

/// ペインごとの到達確認ループの統括（設計 §5.3）。
/// - 1 ペインで同時に走る delivery は 1 件（反応の帰属を一意にするため）。追加は FIFO。
/// - delivery probe と既存の状態プローブ（CoordinationController.probe）を交互に呼び、
///   Delivery.next() のアクションを実行する。
/// - deadline は tick からの watchdog でも強制する（evaluateJavaScript が戻らない
///   ケースでも未達通知を出せるようにする二重化）。
/// - 終端時の副作用（履歴・通知・バッジ・タスク連携・バッチ集計）は
///   CoordinationController 側の onFirstInjection / onFinish で行う。
@MainActor
@Observable
final class DeliveryCoordinator {
    /// UI が観測するスナップショット（ペインごとの最新状態）
    public private(set) var deliveries: [PaneID: Delivery.Snapshot] = [:]

    /// 最初の注入が完了した（ok / 失敗いずれも）。バッチの下書きクリア判定に使う。
    @ObservationIgnored var onFirstInjection: ((PaneID, ChatInjector.SendResult) -> Void)?
    /// 終端（delivered / undelivered）に 1 回だけ呼ばれる。cancelled は呼ばない。
    @ObservationIgnored var onFinish: ((PaneID, Delivery.Snapshot) -> Void)?
    /// 既存の状態プローブ（state・lastGeneratingAt・履歴の更新）。run ループから呼ぶ。
    @ObservationIgnored var stateProbe: ((PaneController) async -> Void)?

    @ObservationIgnored private let timing = DeliveryTiming.standard
    @ObservationIgnored private var active: [UUID: Delivery] = [:]
    @ObservationIgnored private var runningPane: [PaneID: UUID] = [:]
    @ObservationIgnored private var queued: [PaneID: [UUID]] = [:]
    @ObservationIgnored private var panes: [PaneID: PaneController] = [:]
    @ObservationIgnored private var reported: Set<UUID> = []
    /// 未達になったペインの送信文（手動再送に使う）
    @ObservationIgnored private(set) var lastUndeliveredText: [PaneID: String] = [:]
    /// 最初の注入結果を待つ呼び出し（relay 用）
    @ObservationIgnored private var firstInjectionWaiters: [UUID: [CheckedContinuation<ChatInjector.SendResult, Never>]] = [:]

    /// delivery を登録し、ペインが空いていれば直ちに実行する。空いていなければ FIFO に積む。
    @discardableResult
    public func start(pane: PaneController, text: String, origin: DeliveryOrigin,
                      requireEmptyInput: Bool, batchID: UUID? = nil) -> UUID {
        panes[pane.config.id] = pane
        let delivery = Delivery(pane: pane.config.id, origin: origin, text: text,
                                requireEmptyInput: requireEmptyInput, startedAt: Date(), timing: timing)
        delivery.batchID = batchID
        active[delivery.id] = delivery
        if runningPane[pane.config.id] == nil {
            runningPane[pane.config.id] = delivery.id
            publish(delivery)
            Task { await run(delivery.id) }
        } else {
            // キュー待ちの delivery は publish しない（ペインのスナップショットが
            // 実行中の delivery で上書きされるのを防ぐ。集計は onFinish の snapshot）。
            queued[pane.config.id, default: []].append(delivery.id)
        }
        return delivery.id
    }

    /// 最初の注入結果だけを同期的に待つ（relay 用）。その後の確認はバックグラウンドで続く。
    /// 注入に至らないまま終端した場合はその結果（注入なしの失敗）を返す。
    /// ペインの前の delivery が実行中でキューに積まれるときは待たせず、
    /// 見送り（pane-queued、再試行対象・上限カウント対象外）として即時に返す。
    public func startAwaitingFirstInjection(pane: PaneController, text: String,
                                            origin: DeliveryOrigin) async -> (UUID, ChatInjector.SendResult) {
        let id = start(pane: pane, text: text, origin: origin, requireEmptyInput: true)
        guard let delivery = active[id] else {
            return (id, ChatInjector.SendResult(ok: false, reason: "delivery-not-injected"))
        }
        if runningPane[delivery.pane] != delivery.id {
            // キュー待ちは relay の await を止めない（deadline は消費しない）。relay は
            // 従来どおり見送り（クールダウン後の再試行）として扱える reason で即解放する。
            // キューは前の delivery が終端すれば進むので必ず解消する待ち = 上限カウント
            // の対象外（RelayGuard.deferralLimitExemptReasons）。
            queued[delivery.pane]?.removeAll { $0 == id }
            active.removeValue(forKey: id)
            return (id, ChatInjector.SendResult(ok: false, reason: "pane-queued"))
        }
        if let result = delivery.firstInjectionResult {
            return (id, result)
        }
        let result = await withCheckedContinuation { (continuation: CheckedContinuation<ChatInjector.SendResult, Never>) in
            firstInjectionWaiters[id, default: []].append(continuation)
        }
        return (id, result)
    }

    /// 注入を試みていない delivery を静かに止める（relay の見送り・確定失敗時）。
    /// 書き込みまで至った（または evaluate-failed で書き込みまで至ったか不明な）
    /// 場合は止めない（Delivery.cancellable 参照）。
    public func cancel(_ id: UUID) {
        guard let delivery = active[id], !delivery.isTerminal, !delivery.cancelled else { return }
        guard Delivery.cancellable(firstInjection: delivery.firstInjectionResult) else { return }
        delivery.cancel()
        if delivery.phase == .waitingReady, delivery.firstInjectionResult == nil,
           deliveries[delivery.pane]?.id == delivery.id {
            deliveries[delivery.pane] = nil
            panes[delivery.pane]?.delivery = nil
        }
    }

    /// 未達だったペインへ同じテキストを手動再送する（ラベルバーのチップから）。
    @discardableResult
    public func resend(pane: PaneController) -> UUID? {
        guard let text = lastUndeliveredText[pane.config.id] else { return nil }
        return start(pane: pane, text: text, origin: .manualResend, requireEmptyInput: true)
    }

    /// 未達ペインの送信文（クリップボード退避用）。
    public func undeliveredText(for paneID: PaneID) -> String? {
        lastUndeliveredText[paneID]
    }

    /// 実行中・キュー待ちの delivery がそのペインにあるか。
    /// タスク完了判定の「送信していないエントリは判定から外す」に使う。
    public func hasDelivery(on paneID: PaneID) -> Bool {
        if runningPane[paneID] != nil { return true }
        return !(queued[paneID]?.isEmpty ?? true)
    }

    /// tick から呼ぶ deadline の強制。ループが評価で止まっていても終端させる。
    /// キュー待ちの delivery は対象外（deadline は実行開始から数える）。
    public func watchdog(now: Date) {
        let running = Set(runningPane.values)
        for delivery in active.values where running.contains(delivery.id)
            && !delivery.isTerminal && !delivery.cancelled {
            if now.timeIntervalSince(delivery.startedAt) >= timing.deadline {
                delivery.finishUndelivered(delivery.issue ?? defaultIssue(delivery), at: now)
                finishAndReport(delivery)
            }
        }
    }

    // MARK: - Run loop

    private func run(_ id: UUID) async {
        guard let delivery = active[id], let pane = panes[delivery.pane] else {
            finishAndReportQuietly(id)
            return
        }
        delivery.begin(at: Date())
        publish(delivery)
        defer {
            // 終端・停止済みの delivery は以後誰からも参照されないので
            // 二重報告ガードの reported も掃除する（N8）
            active.removeValue(forKey: id)
            reported.remove(id)
            runningPane[delivery.pane] = nil
            if let next = queued[delivery.pane]?.first {
                queued[delivery.pane]?.removeFirst()
                runningPane[delivery.pane] = next
                Task { await run(next) }
            }
        }
        while !delivery.isTerminal, !delivery.cancelled {
            let now = Date()
            if now.timeIntervalSince(delivery.startedAt) >= timing.deadline {
                delivery.finishUndelivered(delivery.issue ?? defaultIssue(delivery), at: now)
                break
            }
            await stateProbe?(pane)
            let probe = await pane.probeDelivery(needle: delivery.text)
            let obs = DeliveryObservation(now: Date(), paneState: pane.state,
                                          probe: probe, isLoading: pane.isLoading)
            let action = delivery.next(obs)
            // deadline までの残り時間が注入 1 回分（クリア待ち込み）に足りないときは
            // 注入・再送を始めない。半端な注入のまま deadline を迎えると未達通知に
            // 到達確認が乗らない。終端はループ冒頭と watchdog の deadline 判定に任せる。
            let tooLateForInjection: Bool = {
                switch action {
                case .inject, .resubmit:
                    return obs.now.timeIntervalSince(delivery.startedAt)
                        >= timing.deadline - timing.injectionReserveSeconds
                default:
                    return false
                }
            }()
            if !tooLateForInjection {
                switch action {
                case .inject(let requireEmpty):
                    // baseline は最初の注入直前のこの観測から 1 回だけ採る（next() が
                    // .inject を返すのは probe が有効なときなので、ここでは必ず採れる）。
                    if delivery.baseline == nil, let probe = probe {
                        delivery.setBaseline(DeliveryBaseline(probe: probe))
                    }
                    let result = await pane.injectText(delivery.text, requireEmptyInput: requireEmpty)
                    delivery.recordInjection(result, at: Date())
                    // 最初の注入だけを上位に知らせる。再注入（attempts > 1）で
                    // lastSendResults と statusMessage を書き戻さない（N7）。
                    if delivery.attempts == 1 {
                        onFirstInjection?(delivery.pane, result)
                    }
                    resumeWaiters(delivery.id)
                case .resubmit:
                    let outcome = await pane.resubmit(needle: delivery.text)
                    delivery.recordResubmit(ok: outcome.ok, at: Date())
                case .wait, .finishDelivered, .finishUndelivered:
                    break
                }
            }
            publish(delivery)
            if delivery.isTerminal || delivery.cancelled { break }
            // 待機理由が立った時点で、最初の注入を待つ呼び出し（relay）に見送りを
            // 返す。注入が完了している（firstInjectionResult あり）場合は
            // recordInjection で解放済みなので何もしない。55 秒の deadline を待たせない。
            if !delivery.isTerminal, !delivery.cancelled,
               delivery.firstInjectionResult == nil,
               let issue = delivery.issue, Delivery.deferralReason(for: issue) != nil {
                resumeWaiters(delivery.id)
            }
            let interval = pollInterval(for: delivery, at: Date())
            try? await Task.sleep(nanoseconds: UInt64(interval * 1_000_000_000))
        }
        if delivery.cancelled {
            if deliveries[delivery.pane]?.id == delivery.id {
                deliveries[delivery.pane] = nil
                panes[delivery.pane]?.delivery = nil
            }
            resumeWaiters(delivery.id)
        } else if delivery.isTerminal {
            finishAndReport(delivery)
        }
    }

    private func pollInterval(for delivery: Delivery, at now: Date) -> TimeInterval {
        if let sent = delivery.lastSentAt, now.timeIntervalSince(sent) < timing.fastWindowSeconds {
            return timing.fastPollInterval
        }
        return timing.pollInterval
    }

    private func defaultIssue(_ delivery: Delivery) -> DeliveryIssue {
        if let issue = delivery.issue { return issue }
        switch delivery.phase {
        case .awaitingReaction: return .noReaction
        case .awaitingAppearance: return .notAppeared
        default: return .probeFailed
        }
    }

    private func finishAndReport(_ delivery: Delivery) {
        guard !reported.contains(delivery.id) else { return }
        reported.insert(delivery.id)
        resumeWaiters(delivery.id)
        publish(delivery)
        if delivery.phase == .undelivered {
            lastUndeliveredText[delivery.pane] = delivery.text
        } else if delivery.phase == .delivered {
            // 前の未達文は解消されたので掃除する（再送メニューと退避が古い文を
            // 参照し続けないようにする）
            lastUndeliveredText[delivery.pane] = nil
        }
        onFinish?(delivery.pane, delivery.snapshot())
    }

    /// 登録だけして実行できなかった（ペイン不明など）場合の後片付け。
    private func finishAndReportQuietly(_ id: UUID) {
        guard let delivery = active[id] else { return }
        active.removeValue(forKey: id)
        runningPane[delivery.pane] = nil
        deliveries[delivery.pane] = nil
    }

    private func resumeWaiters(_ id: UUID) {
        guard let waiters = firstInjectionWaiters[id], !waiters.isEmpty else { return }
        firstInjectionWaiters[id] = nil
        let delivery = active[id]
        let result: ChatInjector.SendResult
        if let injected = delivery?.firstInjectionResult {
            result = injected
        } else if let issue = delivery?.issue, let reason = Delivery.deferralReason(for: issue) {
            result = ChatInjector.SendResult(ok: false, reason: reason)
        } else {
            result = ChatInjector.SendResult(ok: false, reason: "delivery-not-injected")
        }
        for waiter in waiters {
            waiter.resume(returning: result)
        }
    }

    private func publish(_ delivery: Delivery) {
        let snapshot = delivery.snapshot()
        deliveries[delivery.pane] = snapshot
        panes[delivery.pane]?.delivery = snapshot
    }
}
