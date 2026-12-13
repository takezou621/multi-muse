import AppKit
import os
import UserNotifications
import MultiMuseCore

/// タスク記録の保持。@Observable で結果パネルに反映する。
@MainActor
@Observable
final class TaskStore {
    var records: [TaskRecord] = []
    private let maxRecords = 20

    func begin(text: String, targets: [PaneID], timeoutSeconds: Double = 600) -> TaskRecord {
        let record = TaskRecord(text: text, sentAt: Date(), timeoutSeconds: timeoutSeconds,
                                entries: targets.map { TaskEntry(pane: $0, status: .pending) })
        records.insert(record, at: 0)
        if records.count > maxRecords {
            records.removeLast(records.count - maxRecords)
        }
        return record
    }

    func update(id: UUID, mutate: (inout TaskRecord) -> Void) {
        guard let index = records.firstIndex(where: { $0.id == id }) else { return }
        var record = records[index]
        mutate(&record)
        records[index] = record
    }

    /// 期限切れの pending エントリに timeout を適用する。変化があった record の ID と pane を返す。
    func applyTimeouts(now: Date) -> [(UUID, [PaneID])] {
        var changes: [(UUID, [PaneID])] = []
        for index in records.indices {
            var record = records[index]
            let changed = TaskTracker.applyTimeouts(record: &record, now: now)
            if !changed.isEmpty {
                records[index] = record
                changes.append((record.id, changed))
            }
        }
        return changes
    }
}

/// ブロードキャスト・プリセット・ナッジ・転送・タスク収集・通知・履歴の統括。
@MainActor
@Observable
final class CoordinationController {
    @ObservationIgnored weak var appState: AppState?

    // ブロードキャストバーの UI 状態
    var draft = ""
    var targets: Set<PaneID> = Set(PaneID.allCases)
    var trackAsTask = false
    var isSending = false
    var lastSendSummary: String?
    var lastSendResults: [PaneID: ChatInjector.SendResult] = [:]
    /// 失敗ペインがあったときのクリップボードフォールバック用テキスト
    var clipboardFallbackText: String?
    var showPresetsHelp = false

    @ObservationIgnored let presetStore = PresetStore()
    @ObservationIgnored let history: HistoryStore
    let tasks = TaskStore()
    /// ペインごとの到達確認ループ（設計 §5.3）
    @ObservationIgnored let deliveries = DeliveryCoordinator()
    /// セルフテスト用の通知記録（設定中は通常の通知の代わりにこちらへ渡す）
    @ObservationIgnored var notifySink: ((String, String) -> Void)?

    @ObservationIgnored private var timer: Timer?
    @ObservationIgnored private var tickCounter = 0
    @ObservationIgnored private var notificationsAuthorized = false
    /// ペインごとの最終自動転送時刻（同一生成への二重転送防止）。
    /// relay が実際に注入を試みた（成功または明示的失敗）ときだけ記録する。
    /// 見送り（下書きあり・生成中）では記録せず、relayDeferredUntil のクールダウン
    /// 後に tick が再試行する。
    @ObservationIgnored private var lastRelayAt: [PaneID: Date] = [:]
    /// 転送を見送ったペイン（転送先）の再試行待ち時刻。
    @ObservationIgnored private var relayDeferredUntil: [PaneID: Date] = [:]
    /// この生成に対して relay を spawn 済みの時刻（転送元ペインごと）。
    /// lastRelayAt は注入後にしか記録されないため、同 tick 内の二重 spawn や
    /// relayBlockReason 待機中の毎秒 spawn をこれで防ぐ。見送り時は解除して
    /// クールダウン後の再試行を可能にする。
    @ObservationIgnored private var relayStartedAt: [PaneID: Date] = [:]
    /// 同一生成あたりの見送り回数（上限に達したら転送を断念して再試行を止める）。
    /// カウントは生成（generating 観測時刻）に紐付け、新しい生成ではリセットする。
    @ObservationIgnored private var relayDeferralCount: [PaneID: Int] = [:]
    @ObservationIgnored private var relayDeferralGeneration: [PaneID: Date] = [:]
    /// processPendingTasks の再入防止
    @ObservationIgnored private var isProcessingTasks = false
    /// 一斉送信バッチ（全ペインの delivery が終端した時点でサマリ・履歴・退避を更新する）
    private struct DeliveryBatch {
        let text: String
        let targets: [PaneID]
        let taskRecordID: UUID?
        var pendingFirstInjection: Set<PaneID>
        var preInjectionFailure = false
        var pendingFinish: Set<PaneID>
        /// 各ペインの終端スナップショット。後から start された delivery で
        /// deliveries[pane] が上書きされても集計に影響しないように保存する。
        var finishSnapshots: [PaneID: Delivery.Snapshot] = [:]
    }
    @ObservationIgnored private var deliveryBatches: [UUID: DeliveryBatch] = [:]
    /// relay の delivery が未達になったとき履歴に note を残すための文脈
    @ObservationIgnored private var relayDeliveryContext: [UUID: (from: PaneID, to: PaneID, auto: Bool)] = [:]
    @ObservationIgnored private let logger = Logger(subsystem: "com.multimuse.app", category: "coordination")

    init() {
        self.history = HistoryStore()
    }

    func attach(appState: AppState) {
        self.appState = appState
        deliveries.stateProbe = { [weak self] pane in
            await self?.probe(pane: pane)
        }
        deliveries.onFirstInjection = { [weak self] paneID, result in
            self?.handleDeliveryFirstInjection(paneID: paneID, result: result)
        }
        deliveries.onFinish = { [weak self] paneID, snapshot in
            self?.handleDeliveryFinished(paneID: paneID, snapshot: snapshot)
        }
        startTimer()
    }

    func requestNotificationAuthorization() {
        Task {
            do {
                let granted = try await UNUserNotificationCenter.current()
                    .requestAuthorization(options: [.alert, .sound, .badge])
                notificationsAuthorized = granted
                if !granted {
                    logger.info("notification authorization denied")
                }
            } catch {
                notificationsAuthorized = false
                logger.error("notification authorization failed: \(error.localizedDescription)")
            }
        }
    }

    private func startTimer() {
        timer?.invalidate()
        let t = Timer(timeInterval: 1, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in self?.tick() }
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    // MARK: - Tick (state probe / nudge / task timeout)

    func tick() {
        guard let appState else { return }
        tickCounter += 1
        let now = Date()

        // 到達確認の deadline 強制（JS 評価が戻らなくても未達通知を出せるようにする）
        deliveries.watchdog(now: now)

        // 状態プローブ: 各ペインを 3 秒ごと（位相をずらして）評価
        for pane in appState.panes {
            if (tickCounter + pane.config.id.rawValue) % 3 == 0 {
                Task { await self.probe(pane: pane) }
            }
        }

        // ナッジスケジューラ
        for pane in appState.panes where pane.nudgeActive {
            let outcome = pane.nudge.tick(now: now, state: pane.state)
            switch outcome {
            case .sent:
                if let text = presetText(for: pane.nudge.config.presetIndex) {
                    // macOS 版も Omarchy 版と同じ下書き保護（requireEmptyInput）に揃える。
                    // 送信の成否と到達は delivery が確認し、終端時に履歴へ記録する。
                    _ = deliveries.start(pane: pane, text: text, origin: .nudge, requireEmptyInput: true)
                }
                history.append(.nudge(pane: pane.config.id,
                                      action: "送信 \(pane.nudge.sentCount)/\(pane.nudge.config.effectiveMaxCount)"))
            case .stopped(let reason):
                pane.nudgeActive = false
                pane.statusMessage = reason
                history.append(.nudge(pane: pane.config.id, action: reason))
            case .noAction:
                break
            }
            if pane.nudge.finished, pane.nudgeActive {
                pane.nudgeActive = false
            }
        }

        // 生成完了の確定: generating→idle 遷移を観測済みで idle が一定秒続いたら、
        // 自動転送とタスク回答の抽出を行う（遷移直後の抽出は誤検知の元なので遅らせる）。
        for pane in appState.panes where pane.pendingGenerationComplete {
            guard pane.state == .idle, let idleSince = pane.idleSince,
                  now.timeIntervalSince(idleSince) >= TaskTracker.completionMinimumIdleSeconds else { continue }
            pane.pendingGenerationComplete = false
            // 見送りクールダウン中は relay の再 spawn を待つ（回答抽出は止めない）。
            if pane.autoRelayEnabled && pane.config.id != .p1,
               now >= (relayDeferredUntil[.p1] ?? .distantPast), let generating = pane.lastGeneratingAt {
                spawnAutoRelay(from: pane.config.id, generating: generating, now: now)
            }
            Task { await self.completeTaskEntry(pane: pane) }
        }

        // タスク収集: pending のタスクがある間は毎秒、入力待ちペインの回答抽出を試みる
        // バックストップ。完了には「送信後に生成を観測 + idle の持続」まで要求する
        // （idle + 基準差分だけでは、生成が起きていない抽出ドリフトを誤完了させる）。
        // 短い生成の観測は送信直後の連続プローブ（probeRapidly）が担う。
        if !isProcessingTasks, tasks.records.contains(where: { !$0.isComplete }) {
            isProcessingTasks = true
            Task { [weak self] in
                await self?.processPendingTasks()
                self?.isProcessingTasks = false
            }
        }

        // 自動転送の取りこぼし補完: 直近 60 秒内に生成を観測し、その生成以降まだ
        // 転送を試みていなければ転送する（遷移検知は 3 秒ごとのプローブが前提のため）。
        // こちらも idle の持続を要求する。見送りからの再試行（クールダウン 8 秒 +
        // 事前確認約 6 秒 × 上限 3 回 + 断念）がウィンドウ内で確定するよう 60 秒に
        // 広げている。ウィンドウを過ぎたら転送は断念済みか、無答の生成として
        // 見送りメッセージのまま終わる（黙って欠落はしない）。
        for pane in appState.panes where pane.autoRelayEnabled && pane.config.id != .p1 {
            guard pane.state == .idle, let generating = pane.lastGeneratingAt else { continue }
            guard let idleSince = pane.idleSince,
                  now.timeIntervalSince(idleSince) >= TaskTracker.completionMinimumIdleSeconds else { continue }
            if let lastRelay = lastRelayAt[pane.config.id], generating <= lastRelay { continue }
            guard Date().timeIntervalSince(generating) <= 60 else { continue }
            // 見送りクールダウン中は relay の再 spawn を待つ
            guard now >= (relayDeferredUntil[.p1] ?? .distantPast) else { continue }
            spawnAutoRelay(from: pane.config.id, generating: generating, now: now)
        }

        // タスクのタイムアウト
        for (taskID, panes) in tasks.applyTimeouts(now: now) {
            for pane in panes {
                history.append(.taskUpdate(taskID: taskID, pane: pane, status: .timeout))
            }
        }
    }

    /// タスク追跡の送信直後の短い生成は、delivery ループの 0.5 秒ポーリングが
    /// probe(pane:) 経由で観測する（旧 probeRapidly の代わり）。
    func probe(pane: PaneController) async {
        guard appState != nil else { return }
        let old = pane.state
        guard let new = await pane.probeState() else { return }
        if new == .generating {
            pane.lastGeneratingAt = Date()
        }
        // idle の持続計測（デバウンス用）。非 idle を観測したらリセットする。
        if new == .idle {
            if old != .idle { pane.idleSince = Date() }
        } else {
            pane.idleSince = nil
        }
        guard new != old else { return }
        pane.lastActivityAt = Date()
        history.append(.stateChange(pane: pane.config.id, from: old, to: new))
        logger.info("pane \(pane.config.id.rawValue): \(old.rawValue) -> \(new.rawValue)")

        if TaskTracker.isGenerationTransition(from: old, to: new) {
            // 通知と注意表示は遷移検知の直後にする。自動転送・回答抽出の確定は
            // idle が数秒続いてから tick で行う（直後の抽出は DOM 未確定のことがある）。
            pane.pendingGenerationComplete = true
            pane.pendingAttention = true
            notify(title: "\(pane.config.label) 生成完了",
                   body: "\(pane.config.label) の応答が完了しました")
            updateBadge()
        } else if new == .approvalWaiting {
            pane.pendingAttention = true
            notify(title: "\(pane.config.label) 承認待ち",
                   body: "\(pane.config.label) で承認が必要な操作が検出された可能性があります")
            updateBadge()
        }
    }

    // MARK: - Broadcast

    /// 選択ペインへ一斉送信。送信の成否と到達はペインごとの delivery が確認し、
    /// 全ペインが終端した時点でサマリ・履歴・クリップボード退避を更新する。
    func sendBroadcast(_ text: String) async {
        guard let appState, !text.isEmpty, !targets.isEmpty, !isSending else { return }
        // 同じテキストのバッチが進行中（全ペインの終端まで残る）なら、
        // 同じ文の二重送信になるので弾く。別テキストの送信は FIFO で直列化される。
        if deliveryBatches.values.contains(where: { $0.text == text }) {
            lastSendSummary = "同じテキストの送信が到達確認中です"
            return
        }
        isSending = true
        defer { isSending = false }

        let targetList = PaneID.allCases.filter { targets.contains($0) }
        let taskRecord: TaskRecord? = trackAsTask ? tasks.begin(text: text, targets: targetList) : nil
        if let record = taskRecord {
            // 送信前の直近応答を基準として記録し、抽出結果が変化したときだけ完了扱いにする
            for id in targetList {
                let pane = appState.panes[id.index]
                let baseline = await pane.extractLatestResponse().text
                tasks.update(id: record.id) { rec in
                    if let i = rec.entries.firstIndex(where: { $0.pane == id }) {
                        rec.entries[i].baseline = baseline
                    }
                }
            }
        }

        let batchID = UUID()
        deliveryBatches[batchID] = DeliveryBatch(text: text, targets: targetList,
                                                 taskRecordID: taskRecord?.id,
                                                 pendingFirstInjection: Set(targetList),
                                                 pendingFinish: Set(targetList))
        for id in targetList {
            let pane = appState.panes[id.index]
            // 生成中のペインへは即時に注入せず、delivery が入力待ちになるまで待つ。
            // 短い生成の観測は delivery の 0.5 秒ポーリングが担う（probeRapidly の代替）。
            _ = deliveries.start(pane: pane, text: text,
                                 origin: taskRecord != nil ? .task : .broadcast,
                                 requireEmptyInput: false, batchID: batchID)
        }
    }

    /// delivery の最初の注入結果の反映（lastSendResults とバッチの下書きクリア判定）。
    private func handleDeliveryFirstInjection(paneID: PaneID, result: ChatInjector.SendResult) {
        guard let appState else { return }
        lastSendResults[paneID] = result
        let pane = appState.panes[paneID.index]
        if result.ok {
            pane.statusMessage = "送信しました（\(result.methodLabel)）・到達確認中"
        } else {
            pane.statusMessage = result.failureReasonJP ?? "送信に失敗しました"
        }
        if let batchID = deliveries.deliveries[paneID]?.batchID,
           var batch = deliveryBatches[batchID] {
            batch.pendingFirstInjection.remove(paneID)
            // 入力欄への書き込みまで至ったか。ここは Delivery.wroteOrPossiblySent
            // （evaluate-failed も含む）と意図的に異なる: evaluate-failed は書き込みの
            // 成否が不明なので「書き込み確定」とは数えず、preInjectionFailure を立てて
            // バッチの下書きクリアを見送る。書き込まれていなかった場合に、ユーザーが
            // 下書き欄に残した本文（送信文のコピー）を誤って消さないための保守的な判定。
            let wrote = result.ok || result.reason == "send-not-executed" || result.reason == "send-not-confirmed"
            if !wrote { batch.preInjectionFailure = true }
            deliveryBatches[batchID] = batch
            if batch.pendingFirstInjection.isEmpty, !batch.preInjectionFailure, draft == batch.text {
                // 送信したテキストと一致する下書きだけを消す。全ペインの最初の注入が
                // 終わるまでの間にユーザーが書いた別の下書きは消さない。
                draft = ""
            }
        }
    }

    /// delivery の終端（終端 1 件につき 1 回）。履歴・通知・バッジ・タスク連携・バッチ集計。
    private func handleDeliveryFinished(paneID: PaneID, snapshot: Delivery.Snapshot) {
        guard let appState else { return }
        let pane = appState.panes[paneID.index]
        let issue = snapshot.issue
        let note: String?
        let outcome: String
        if snapshot.phase == .delivered {
            outcome = "delivered"
            var n = snapshot.appearanceVerified ? "表示・反応あり" : "反応のみ（表示未確認）"
            if snapshot.duplicateSuspected { n += "・二重送信の疑い" }
            note = n
        } else {
            outcome = "undelivered"
            note = issue?.shortJP
        }
        history.append(.delivery(pane: paneID, origin: snapshot.origin, outcome: outcome,
                                 attempts: snapshot.attempts, resubmits: snapshot.resubmits,
                                 elapsed: snapshot.elapsed, note: note))
        logger.info("delivery \(paneID.rawValue): \(outcome) attempts=\(snapshot.attempts) resubmits=\(snapshot.resubmits) elapsed=\(snapshot.elapsed, format: .fixed(precision: 1)) issue=\(snapshot.issue?.rawValue ?? "-")")

        switch snapshot.phase {
        case .delivered:
            pane.statusMessage = snapshot.appearanceVerified ? "届いた・反応あり" : "反応あり（表示未確認）"
            if snapshot.duplicateSuspected {
                notify(title: "\(pane.config.label) 二重送信の疑い",
                       body: "同じメッセージが複数回表示された可能性があります")
            }
            markTaskDelivered(paneID: paneID, snapshot: snapshot)
        case .undelivered:
            pane.statusMessage = "未達: \(issue?.japanese ?? "理由不明")"
            pane.pendingAttention = true
            updateBadge()
            notify(title: "\(pane.config.label) 未達",
                   body: "\(issue?.japanese ?? "理由不明")（\(Int(snapshot.elapsed))秒、注入\(snapshot.attempts)回）")
            markTaskUndelivered(paneID: paneID, issue: issue, batchID: snapshot.batchID,
                                origin: snapshot.origin)
        default:
            break
        }

        // relay の未達は relay の履歴にも残す（lastRelayAt は戻さない＝再転送が連鎖しない）
        if snapshot.phase == .undelivered, let ctx = relayDeliveryContext.removeValue(forKey: snapshot.id) {
            history.append(.relay(from: ctx.from, to: ctx.to, characters: 0, auto: ctx.auto,
                                  note: "未達: \(issue?.japanese ?? "理由不明")"))
        }

        // relay の delivery が届いたときの文脈はもう不要（終端 1 件につき 1 回の解放）
        else if snapshot.phase == .delivered {
            relayDeliveryContext.removeValue(forKey: snapshot.id)
        }

        // バッチ内の全ペインが終端したらサマリ・送信履歴・退避を更新する
        if let batchID = snapshot.batchID, var batch = deliveryBatches[batchID] {
            batch.pendingFinish.remove(paneID)
            batch.finishSnapshots[paneID] = snapshot
            deliveryBatches[batchID] = batch
            if batch.pendingFinish.isEmpty {
                finishDeliveryBatch(batchID)
            }
        }
    }

    /// 到達確認をタスクエントリに結び付ける（バッチ → タスク、なければ pending の最新タスク）。
    /// pending タスクの検索はタスク配信（.task / .manualResend）の delivery に限る
    /// （TaskTracker.deliveryTaskRecordID 参照）。
    private func deliveryTaskRecordID(paneID: PaneID, batchID: UUID?, origin: DeliveryOrigin) -> UUID? {
        TaskTracker.deliveryTaskRecordID(records: tasks.records, pane: paneID,
                                         batchTaskRecordID: batchID.flatMap { deliveryBatches[$0]?.taskRecordID },
                                         origin: origin)
    }

    private func markTaskUndelivered(paneID: PaneID, issue: DeliveryIssue?, batchID: UUID?,
                                     origin: DeliveryOrigin) {
        guard let recordID = deliveryTaskRecordID(paneID: paneID, batchID: batchID, origin: origin) else { return }
        var applied = false
        tasks.update(id: recordID) { record in
            applied = TaskTracker.update(record: &record, pane: paneID, status: .failed,
                                         answer: nil, at: Date())
            if applied, let i = record.entries.firstIndex(where: { $0.pane == paneID }) {
                record.entries[i].deliveryNote = issue?.japanese
            }
        }
        if applied {
            history.append(.taskUpdate(taskID: recordID, pane: paneID, status: .failed))
        }
    }

    private func markTaskDelivered(paneID: PaneID, snapshot: Delivery.Snapshot) {
        guard let recordID = deliveryTaskRecordID(paneID: paneID, batchID: snapshot.batchID,
                                                  origin: snapshot.origin) else { return }
        tasks.update(id: recordID) { record in
            if let i = record.entries.firstIndex(where: { $0.pane == paneID }),
               record.entries[i].status == .pending {
                // 完了判定の基準は「実際に送信した時刻」（delivery の lastSentAt）。
                // 終端判定時刻を入れると短い生成では生成観測がそれより前になり、
                // pollingCanComplete がいつまでも真にならない。
                record.entries[i].lastSentAt = snapshot.lastSentAt
            }
        }
    }

    private func finishDeliveryBatch(_ batchID: UUID) {
        guard let appState, let batch = deliveryBatches.removeValue(forKey: batchID) else { return }
        var outcomes: [PaneSendOutcome] = []
        var failures: [PaneID] = []
        for id in batch.targets {
            // 終端時に保存したスナップショットを使う（同ペインの後続 delivery が
            // deliveries[id] を上書きしていても集計が狂わない）
            let snapshot = batch.finishSnapshots[id] ?? deliveries.deliveries[id]
            let ok = snapshot?.phase == .delivered
            outcomes.append(PaneSendOutcome(pane: id, ok: ok,
                                            detail: snapshot?.issue?.japanese
                                                ?? (ok ? "届いた" : "確認中")))
            if !ok { failures.append(id) }
        }
        history.append(.send(targets: batch.targets, text: batch.text, results: outcomes))
        let okCount = outcomes.filter { $0.ok }.count
        if failures.isEmpty {
            lastSendSummary = "到達 \(okCount)/\(outcomes.count)（全ペインに届きました）"
            if draft == batch.text { draft = "" }
            clipboardFallbackText = nil
        } else {
            let details = failures.compactMap { id -> String? in
                // 終端時に保存したスナップショットから読む（同ペインの後続 delivery が
                // deliveries[id] を上書きしていてもサマリが狂わない）
                guard let snapshot = batch.finishSnapshots[id], snapshot.phase == .undelivered else { return nil }
                return "\(id.rawValue)号: \(snapshot.issue?.shortJP ?? "未達")"
            }
            lastSendSummary = "到達 \(okCount)/\(outcomes.count)・未達 \(failures.count)"
                + (details.isEmpty ? "" : "（\(details.joined(separator: "・"))）")
            clipboardFallbackText = batch.text
            appState.focus(failures[0])
        }
    }

    func copyFallbackToClipboard() {
        guard let text = clipboardFallbackText else { return }
        let board = NSPasteboard.general
        board.clearContents()
        board.setString(text, forType: .string)
        lastSendSummary = "テキストをクリップボードにコピーしました。失敗したペインに手動で貼り付けてください。"
    }

    // MARK: - Presets

    func presetText(for index: Int) -> String? {
        let list = presetStore.presets
        guard !list.isEmpty else { return nil }
        return list[min(max(index, 0), list.count - 1)].text
    }

    func sendPreset(_ preset: Preset) {
        Task { await sendBroadcast(preset.text) }
    }

    // MARK: - Relay

    /// 同一生成への relay を二重 spawn せずに起動する。
    /// lastRelayAt は注入を試みた後にしか記録されないため、spawn 済みマーカー
    /// （relayStartedAt）で同 tick 内の二重 spawn と、relayBlockReason 待機中の
    /// 毎秒 spawn を防ぐ。見送り回数は生成時刻で世代管理するため、ここでは
    /// リセットしない（見送りで relayStartedAt が消えても世代を跨げない）。
    private func spawnAutoRelay(from: PaneID, generating: Date, now: Date) {
        if let started = relayStartedAt[from], started >= generating { return }
        relayStartedAt[from] = now
        Task { await self.relay(from: from, to: .p1, auto: true, generating: generating) }
    }

    /// 再試行の対象になる relay 失敗種別と見送り上限の判定は RelayGuard
    /// （MultiMuseCore、omarchy の core/relay.py と対応）に置く。

    /// ペインの直近応答を抽出して別ペインへ引用付きで送る。
    /// 転送先の入力欄に下書きがある（または生成中）場合は上書きしない: 数秒間隔で
    /// 再試行し、それでも空にならなければ転送を見送って UI と履歴に残す。
    /// lastRelayAt は注入を実際に試みたときだけ記録する（見送りは再試行対象のまま）。
    /// generating は自動転送時の生成観測時刻（見送り回数の世代管理に使う）。
    func relay(from: PaneID, to: PaneID, auto: Bool, generating: Date? = nil) async {
        guard let appState, from != to else { return }
        let source = appState.panes[from.index]
        let destination = appState.panes[to.index]
        let extraction = await source.extractLatestResponse()
        guard extraction.ok, let text = extraction.text else {
            source.statusMessage = "転送失敗: 直近の応答を取得できませんでした"
            history.append(.relay(from: from, to: to, characters: 0, auto: auto,
                                  note: "直近の応答を取得できませんでした"))
            return
        }
        // 下書き保護（事前確認）: 転送先の状態を JS で確認し、空の入力欄が得られるまで
        // 待つ。確定判断は注入キュー内でも行う（requireEmptyInput）ため、ここでの
        // 見送りは早期の UI/履歴通知が主目的。
        if let blocked = await relayBlockReason(destination) {
            deferRelay(from: from, to: to, destination: destination, source: source,
                       reason: blocked.code, reasonJP: blocked.jp, auto: auto, generating: generating)
            return
        }
        let quoted = ResponseExtractor.quotedRelay(text: text, sourceLabel: source.config.label, at: Date())
        // 最初の注入結果だけを待ち、その後の到達確認は delivery がバックグラウンドで続ける。
        // 未達になったら履歴に「未達: …」を残す（lastRelayAt は戻さない）。
        let (deliveryID, result) = await deliveries.startAwaitingFirstInjection(
            pane: destination, text: quoted, origin: .relay)
        relayDeliveryContext[deliveryID] = (from: from, to: to, auto: auto)
        // 入力欄への書き込みまで至った（evaluate-failed は至ったか不明だが
        // 送信済みの可能性がある）。書き込み済みの可能性がある結果は relay を
        // 再試行せず delivery に送信・出現確認を任せる（Delivery.wroteOrPossiblySent 参照）。
        let wrote = Delivery.wroteOrPossiblySent(result)
        if wrote {
            // 書き込み済み: 送信操作と出現確認は delivery に任せて続ける
            // （resubmit での救済と、未達になったときの履歴への「未達: …」）。
            // 注入（キュー内の下書き再確認を含む）を試みた時点でこの生成の転送は確定。
            // 再試行の無限ループを防ぐため、ここで lastRelayAt に記録する。
            lastRelayAt[from] = Date()
            destination.statusMessage = result.ok
                ? "\(source.config.label) から転送しました（到達確認中）"
                : "\(source.config.label) から転送を試みました（送信を確認中）"
            source.statusMessage = "\(destination.config.label) へ転送しました"
        } else {
            // 注入のなかった delivery は静かに止める（見送り・確定失敗の判定は relay 側）
            deliveries.cancel(deliveryID)
            relayDeliveryContext.removeValue(forKey: deliveryID)
            if RelayGuard.isRetriable(reason: result.reason ?? "") {
                // 見送り: 判定には reason コードを渡し、表示には日本語文言を渡す
                // （N-1: コードで渡さないと上限カウントの除外判定が一致しない）。
                deferRelay(from: from, to: to, destination: destination, source: source,
                           reason: result.reason ?? "unknown",
                           reasonJP: result.failureReasonJP ?? result.reason ?? "unknown",
                           auto: auto, generating: generating)
                return
            }
            lastRelayAt[from] = Date()
            destination.statusMessage = "転送の送信に失敗しました: \(result.failureReasonJP ?? "")"
            source.statusMessage = "転送失敗: \(destination.config.label) へ送信できませんでした"
        }
        history.append(.relay(from: from, to: to, characters: result.ok ? text.count : 0, auto: auto,
                              note: result.ok ? nil : "送信失敗: \(result.failureReasonJP ?? result.reason ?? "unknown")"))
    }

    /// 転送の見送りを記録する。lastRelayAt には記録しない（クールダウン後に tick が
    /// 再試行する）が、同一生成での見送りが上限に達したら断念として確定させる。
    /// 見送り回数は生成時刻で世代管理する（前の生成の回数を引き継がない）。
    /// reason は RelayGuard の判定用コード、reasonJP は UI・履歴の表示文言。
    /// 上限カウントの対象外は delivery の実行待ち（pane-queued）だけ
    /// （RelayGuard.deferralLimitExemptReasons 参照）。
    private func deferRelay(from: PaneID, to: PaneID, destination: PaneController, source: PaneController,
                            reason: String, reasonJP: String, auto: Bool, generating: Date?) {
        relayStartedAt.removeValue(forKey: from)
        relayDeferredUntil[to] = Date().addingTimeInterval(Self.relayRetryCooldownSeconds)
        if auto {
            if let generating, relayDeferralGeneration[from] != generating {
                relayDeferralGeneration[from] = generating
                relayDeferralCount[from] = 0
            }
            if RelayGuard.countsTowardDeferralLimit(reason: reason) {
                relayDeferralCount[from, default: 0] += 1
                if relayDeferralCount[from, default: 0] > RelayGuard.deferralLimit {
                    lastRelayAt[from] = Date()
                    relayDeferralCount[from] = nil
                    relayDeferralGeneration[from] = nil
                    destination.statusMessage = "転送を断念: \(reasonJP)"
                    source.statusMessage = "\(destination.config.label) への転送を断念（\(reasonJP)）"
                    history.append(.relay(from: from, to: to, characters: 0, auto: auto, note: "断念: \(reasonJP)"))
                    return
                }
            }
        }
        destination.statusMessage = "転送を見送り: \(reasonJP)"
        source.statusMessage = "\(destination.config.label) への転送を見送り（\(reasonJP)）"
        history.append(.relay(from: from, to: to, characters: 0, auto: auto, note: "見送り: \(reasonJP)"))
    }

    /// 見送り後の再試行クールダウン。relayBlockReason の確認（最大 6 秒 + 評価）より
    /// 長くして、tick が毎秒再試行して確認を重ね打ちしないようにする。
    static let relayRetryCooldownSeconds: TimeInterval = 8

    /// 転送先がすぐ受け取れる状態かを確認する。nil なら転送可。
    /// 生成中 / 下書きありの場合は数秒待って再試行し、上限に達したらその理由を返す。
    /// 状態確認自体ができない場合も転送を拒否する。理由は判定用コードと表示文言の
    /// ペア（deferRelay にコードを渡し、文言は表示に使う）。
    private func relayBlockReason(_ destination: PaneController) async -> (code: String, jp: String)? {
        let maxAttempts = 4
        let retryInterval: TimeInterval = 2
        var lastBlock = (code: "destination-busy", jp: "転送先の入力欄が使用中")
        for attempt in 0..<maxAttempts {
            if attempt > 0 {
                try? await Task.sleep(nanoseconds: UInt64(retryInterval * 1_000_000_000))
                if Task.isCancelled { return (code: "cancelled", jp: "転送を中断しました") }
            }
            guard let signals = await destination.probeSignals() else {
                return (code: "destination-probe-failed", jp: "転送先の状態を確認できません")
            }
            if PaneStateProbe.map(signals) == .generating {
                lastBlock = (code: "destination-generating", jp: "転送先が生成中")
                continue
            }
            if signals.chatInputPresent && !signals.chatInputEmpty {
                lastBlock = (code: "destination-draft", jp: "転送先の入力欄に下書きがあります")
                continue
            }
            return nil
        }
        return lastBlock
    }

    // MARK: - Task collection

    /// generating→idle 遷移後の回答取得。未完了で最も新しいタスクに紐付ける。
    private func completeTaskEntry(pane: PaneController) async {
        guard let record = tasks.records.first(where: { rec in
            rec.entries.contains { $0.pane == pane.config.id && $0.status == .pending }
        }) else { return }
        let extraction = await pane.extractLatestResponse()
        // 抽出の一時的失敗（評価エラー・DOM 未確定）は failed に確定しない。
        // pending のままポーリング（processPendingTasks）とタイムアウトに委ねる。
        guard extraction.ok, let text = extraction.text, !text.isEmpty else { return }
        // 送信前と同じ応答なら新規回答ではない（pending のままタイムアウト待ち）
        if let baseline = record.entries.first(where: { $0.pane == pane.config.id })?.baseline,
           baseline == text {
            return
        }
        markTaskAnswer(record: record, pane: pane, text: text)
    }

    /// 3 秒ポーリングでは短い生成の遷移を取りこぼすため、pending タスクがある間は
    /// 毎秒、入力待ちペインの回答抽出を試みる（基準応答から変化した場合のみ完了）。
    /// baseline が未記録（抽出失敗）のエントリは遷移検知かタイムアウトに委ねる。
    private func processPendingTasks() async {
        guard let appState else { return }
        let now = Date()
        for record in tasks.records where !record.isComplete {
            guard now.timeIntervalSince(record.sentAt) >= 3 else { continue }
            for entry in record.entries where entry.status == .pending {
                guard let baseline = entry.baseline else { continue }
                let pane = appState.panes[entry.pane.index]
                // 完了判定の「送信以降」は delivery が実際に送信した時刻
                // （entry.lastSentAt）を基準にする。delivery が待機で遅れている間に
                // 前の回答を生んだ生成を record.sentAt 基準で数えると前の回答で誤完了
                // する。lastSentAt がなくても delivery がもう走っていなければ
                // record.sentAt で代替する（TaskTracker.completionSentAt 参照）。
                guard let sentAt = TaskTracker.completionSentAt(
                    entryLastSentAt: entry.lastSentAt, recordSentAt: record.sentAt,
                    deliveryRunning: deliveries.hasDelivery(on: entry.pane)) else { continue }
                // 完了には「送信以降に生成を観測 + idle が一定秒継続」まで要求する
                // （idle + baseline 差分だけでは誤完了する。TaskTracker を参照）。
                if TaskTracker.pollingCanComplete(state: pane.state,
                                                  lastGeneratingAt: pane.lastGeneratingAt,
                                                  idleSince: pane.idleSince,
                                                  sentAt: sentAt,
                                                  now: now) {
                    let extraction = await pane.extractLatestResponse()
                    guard extraction.ok, let text = extraction.text, !text.isEmpty, text != baseline else { continue }
                    markTaskAnswer(record: record, pane: pane, text: text)
                } else if TaskTracker.fallbackTimingSatisfied(state: pane.state, idleSince: pane.idleSince,
                                                              sentAt: sentAt, now: now) {
                    // 生成を観測できなかった短い生成のフォールバック。より長い idle 持続と
                    // 送信文そのもの（ユーザー発言）でないことを要求する。
                    let extraction = await pane.extractLatestResponse()
                    guard extraction.ok, let text = extraction.text,
                          TaskTracker.fallbackAnswerAcceptable(extracted: text, baseline: baseline,
                                                               sentText: record.text) else { continue }
                    markTaskAnswer(record: record, pane: pane, text: text, viaFallback: true)
                }
            }
        }
    }

    /// 抽出に成功した回答でエントリを done に確定する。
    /// 抽出失敗（ok:false）は一時的なことが多いので呼び出し側で pending のままにし、
    /// ここでは成功のみを確定する（processPendingTasks と同じ扱い）。
    private func markTaskAnswer(record: TaskRecord, pane: PaneController, text: String,
                                viaFallback: Bool = false) {
        var applied = false
        tasks.update(id: record.id) { rec in
            applied = TaskTracker.update(record: &rec, pane: pane.config.id,
                                         status: .done, answer: text, at: Date(),
                                         viaFallback: viaFallback)
        }
        // 適用されたときだけ履歴に書く（競合で先に完了済みなら二重記録しない）
        guard applied else { return }
        history.append(.taskUpdate(taskID: record.id, pane: pane.config.id, status: .done))
        history.append(.answer(pane: pane.config.id, characters: text.count,
                               preview: String(text.prefix(200))))
    }

    // MARK: - Notifications & badge

    func notify(title: String, body: String) {
        // セルフテスト中は UNUserNotificationCenter に飛ばさず記録する
        if let sink = notifySink {
            sink(title, body)
            return
        }
        guard notificationsAuthorized else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        let request = UNNotificationRequest(identifier: "mm-\(UUID().uuidString)",
                                            content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request)
    }

    /// 未確認（生成完了・承認待ち）ペイン数を Dock バッジに表示する。
    func updateBadge() {
        let count = appState?.panes.filter { $0.pendingAttention }.count ?? 0
        NSApp.dockTile.badgeLabel = count > 0 ? String(count) : nil
    }
}
