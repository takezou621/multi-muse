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

    @ObservationIgnored private var timer: Timer?
    @ObservationIgnored private var tickCounter = 0
    @ObservationIgnored private var notificationsAuthorized = false
    /// ペインごとの最終自動転送時刻（同一生成への二重転送防止）
    @ObservationIgnored private var lastRelayAt: [PaneID: Date] = [:]
    /// processPendingTasks の再入防止
    @ObservationIgnored private var isProcessingTasks = false
    @ObservationIgnored private let logger = Logger(subsystem: "com.multimuse.app", category: "coordination")

    init() {
        self.history = HistoryStore()
    }

    func attach(appState: AppState) {
        self.appState = appState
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
                    Task { await self.sendToPane(pane, text: text) }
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

        // タスク収集: 3 秒ポーリングでは短い生成（generating の観測自体が飛ぶ）を
        // 見逃すため、pending のタスクがある間は毎秒、入力待ちペインの回答抽出を試みる。
        // 送信前に記録した基準応答から変化した場合のみ「完了」とする。
        if !isProcessingTasks, tasks.records.contains(where: { !$0.isComplete }) {
            isProcessingTasks = true
            Task { [weak self] in
                await self?.processPendingTasks()
                self?.isProcessingTasks = false
            }
        }

        // 自動転送の取りこぼし補完: 直近 10 秒内に生成を観測し、その生成以降まだ
        // 転送していなければ転送する（遷移検知は 3 秒ごとのプローブが前提のため）。
        for pane in appState.panes where pane.autoRelayEnabled && pane.config.id != .p1 {
            guard pane.state == .idle, let generating = pane.lastGeneratingAt else { continue }
            if let lastRelay = lastRelayAt[pane.config.id], generating <= lastRelay { continue }
            guard Date().timeIntervalSince(generating) <= 10 else { continue }
            lastRelayAt[pane.config.id] = Date()
            Task { await self.relay(from: pane.config.id, to: .p1, auto: true) }
        }

        // タスクのタイムアウト
        for (taskID, panes) in tasks.applyTimeouts(now: now) {
            for pane in panes {
                history.append(.taskUpdate(taskID: taskID, pane: pane, status: .timeout))
            }
        }
    }

    private func probe(pane: PaneController) async {
        guard appState != nil else { return }
        let old = pane.state
        guard let new = await pane.probeState() else { return }
        if new == .generating {
            pane.lastGeneratingAt = Date()
        }
        guard new != old else { return }
        pane.lastActivityAt = Date()
        history.append(.stateChange(pane: pane.config.id, from: old, to: new))
        logger.info("pane \(pane.config.id.rawValue): \(old.rawValue) -> \(new.rawValue)")

        if old == .generating && new == .idle {
            pane.pendingAttention = true
            notify(title: "\(pane.config.label) 生成完了",
                   body: "\(pane.config.label) の応答が完了しました")
            updateBadge()
            if pane.autoRelayEnabled && pane.config.id != .p1 {
                lastRelayAt[pane.config.id] = Date()
                await relay(from: pane.config.id, to: .p1, auto: true)
            }
            await completeTaskEntry(pane: pane)
        } else if new == .approvalWaiting {
            pane.pendingAttention = true
            notify(title: "\(pane.config.label) 承認待ち",
                   body: "\(pane.config.label) で承認が必要な操作が検出された可能性があります")
            updateBadge()
        }
    }

    // MARK: - Broadcast

    /// 選択ペインへ一斉送信。失敗ペインはフォーカスし、クリップボードフォールバックを用意する。
    func sendBroadcast(_ text: String) async {
        guard let appState, !text.isEmpty, !targets.isEmpty, !isSending else { return }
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

        var outcomes: [PaneSendOutcome] = []
        var failures: [PaneID] = []
        for id in targetList {
            let pane = appState.panes[id.index]
            let result = await sendToPane(pane, text: text)
            outcomes.append(PaneSendOutcome(pane: id, ok: result.ok,
                                            detail: result.failureReasonJP ?? result.methodLabel))
            if !result.ok {
                failures.append(id)
                if let record = taskRecord {
                    tasks.update(id: record.id) { rec in
                        TaskTracker.update(record: &rec, pane: id, status: .failed, answer: nil, at: Date())
                    }
                }
            }
        }

        // sendToPane が各ペインの実結果を lastSendResults に記録済み（success も failure も）
        history.append(.send(targets: targetList, text: text, results: outcomes))

        let okCount = outcomes.filter { $0.ok }.count
        if failures.isEmpty {
            lastSendSummary = "送信完了（\(okCount)/\(outcomes.count) ペイン）"
            draft = ""
            clipboardFallbackText = nil
        } else {
            lastSendSummary = "送信: \(okCount) 成功 / \(failures.count) 失敗（\(failures.map { "\($0.rawValue)号" }.joined(separator: "・"))）"
            clipboardFallbackText = text
            appState.focus(failures[0])
        }
    }

    @discardableResult
    func sendToPane(_ pane: PaneController, text: String) async -> ChatInjector.SendResult {
        let result = await pane.injectText(text)
        lastSendResults[pane.config.id] = result
        if result.ok {
            pane.statusMessage = "送信しました（\(result.methodLabel)）"
        } else {
            pane.statusMessage = result.failureReasonJP ?? "送信に失敗しました"
        }
        return result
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

    /// ペインの直近応答を抽出して別ペインへ引用付きで送る。
    func relay(from: PaneID, to: PaneID, auto: Bool) async {
        guard let appState, from != to else { return }
        let source = appState.panes[from.index]
        let destination = appState.panes[to.index]
        let extraction = await source.extractLatestResponse()
        guard extraction.ok, let text = extraction.text else {
            source.statusMessage = "転送失敗: 直近の応答を取得できませんでした"
            history.append(.relay(from: from, to: to, characters: 0, auto: auto))
            return
        }
        let quoted = ResponseExtractor.quotedRelay(text: text, sourceLabel: source.config.label, at: Date())
        let result = await destination.injectText(quoted)
        if result.ok {
            destination.statusMessage = "\(source.config.label) から転送しました"
            source.statusMessage = "\(destination.config.label) へ転送しました"
        } else {
            destination.statusMessage = "転送の送信に失敗しました: \(result.failureReasonJP ?? "")"
        }
        history.append(.relay(from: from, to: to, characters: text.count, auto: auto))
    }

    // MARK: - Task collection

    /// generating→idle 遷移後の回答取得。未完了で最も新しいタスクに紐付ける。
    private func completeTaskEntry(pane: PaneController) async {
        guard let record = tasks.records.first(where: { rec in
            rec.entries.contains { $0.pane == pane.config.id && $0.status == .pending }
        }) else { return }
        let extraction = await pane.extractLatestResponse()
        // 送信前と同じ応答なら新規回答ではない（pending のままタイムアウト待ち）
        if extraction.ok, let text = extraction.text, !text.isEmpty,
           let baseline = record.entries.first(where: { $0.pane == pane.config.id })?.baseline,
           baseline == text {
            return
        }
        markTaskAnswer(record: record, pane: pane, extraction: extraction)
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
                guard pane.state == .idle else { continue }
                let extraction = await pane.extractLatestResponse()
                guard extraction.ok, let text = extraction.text, !text.isEmpty, text != baseline else { continue }
                markTaskAnswer(record: record, pane: pane, extraction: extraction)
            }
        }
    }

    private func markTaskAnswer(record: TaskRecord, pane: PaneController, extraction: ExtractionResult) {
        let ok = extraction.ok && extraction.text != nil
        var applied = false
        tasks.update(id: record.id) { rec in
            applied = TaskTracker.update(record: &rec, pane: pane.config.id,
                                         status: ok ? .done : .failed,
                                         answer: extraction.text, at: Date())
        }
        // 適用されたときだけ履歴に書く（競合で先に完了済みなら二重記録しない）
        guard applied else { return }
        history.append(.taskUpdate(taskID: record.id, pane: pane.config.id,
                                   status: ok ? .done : .failed))
        if ok, let text = extraction.text {
            history.append(.answer(pane: pane.config.id, characters: text.count,
                                   preview: String(text.prefix(200))))
        }
    }

    // MARK: - Notifications & badge

    func notify(title: String, body: String) {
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
