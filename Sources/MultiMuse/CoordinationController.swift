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

    /// タスク追跡の送信直後に短い生成も観測できるよう、短い間隔で数回プローブする。
    /// 生成の観測は pollingCanComplete の完了条件に必要（idle + baseline 差分だけでは
    /// 完了にしない）なので、通常の 3 秒プローブで見逃す短い生成をここで拾う。
    private func probeRapidly(pane: PaneController, attempts: Int, interval: TimeInterval) async {
        for _ in 0..<attempts {
            try? await Task.sleep(nanoseconds: UInt64(interval * 1_000_000_000))
            if Task.isCancelled { return }
            await probe(pane: pane)
        }
    }

    private func probe(pane: PaneController) async {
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
            // タスク追跡対象は送信と並行して 0.5 秒間隔でプローブする。送信確認の待ち
            // （約 0.7 秒）の後から始めると、3 秒プローブと合わせても開始と終了が飛ぶ
            // 短い生成を観測できず、完了判定（pollingCanComplete）が開かないため。
            // 取りこぼした場合は processPendingTasks のフォールバックが拾う。
            let rapidProbe: Task<Void, Never>? = taskRecord == nil ? nil
                : Task { await self.probeRapidly(pane: pane, attempts: 12, interval: 0.5) }
            let result = await sendToPane(pane, text: text)
            if !result.ok { rapidProbe?.cancel() }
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

    /// 再試行の対象になる relay 失敗種別（一時的: ページ遷移中・下書き・確認不能）。
    /// これ以外の失敗（not-muse-host や送信自体の失敗）は確定扱いとして lastRelayAt に記録する。
    private static let retriableRelayReasons: Set<String> = [
        "input-not-empty", "input-unknown", "host-unknown", "evaluate-failed", "cancelled",
    ]
    /// 同一生成あたりの見送り上限。これを超えたら転送を断念し再試行を止める
    /// （履歴ファイル・プローブの無期限繰り返しを防ぐ）。
    private static let relayMaxDeferrals = 3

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
                       reason: blocked, auto: auto, generating: generating)
            return
        }
        let quoted = ResponseExtractor.quotedRelay(text: text, sourceLabel: source.config.label, at: Date())
        let result = await destination.injectText(quoted, requireEmptyInput: true)
        if result.ok {
            // 注入（キュー内の下書き再確認を含む）を試みた時点でこの生成の転送は確定。
            // 再試行の無限ループを防ぐため、成功時も lastRelayAt に記録する。
            lastRelayAt[from] = Date()
            destination.statusMessage = "\(source.config.label) から転送しました"
            source.statusMessage = "\(destination.config.label) へ転送しました"
        } else if Self.retriableRelayReasons.contains(result.reason ?? "") {
            deferRelay(from: from, to: to, destination: destination, source: source,
                       reason: result.failureReasonJP ?? result.reason ?? "unknown", auto: auto,
                       generating: generating)
            return
        } else {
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
    private func deferRelay(from: PaneID, to: PaneID, destination: PaneController, source: PaneController,
                            reason: String, auto: Bool, generating: Date?) {
        relayStartedAt.removeValue(forKey: from)
        relayDeferredUntil[to] = Date().addingTimeInterval(Self.relayRetryCooldownSeconds)
        if auto {
            if let generating, relayDeferralGeneration[from] != generating {
                relayDeferralGeneration[from] = generating
                relayDeferralCount[from] = 0
            }
            relayDeferralCount[from, default: 0] += 1
            if relayDeferralCount[from, default: 0] > Self.relayMaxDeferrals {
                lastRelayAt[from] = Date()
                relayDeferralCount[from] = nil
                relayDeferralGeneration[from] = nil
                destination.statusMessage = "転送を断念: \(reason)"
                source.statusMessage = "\(destination.config.label) への転送を断念（\(reason)）"
                history.append(.relay(from: from, to: to, characters: 0, auto: auto, note: "断念: \(reason)"))
                return
            }
        }
        destination.statusMessage = "転送を見送り: \(reason)"
        source.statusMessage = "\(destination.config.label) への転送を見送り（\(reason)）"
        history.append(.relay(from: from, to: to, characters: 0, auto: auto, note: "見送り: \(reason)"))
    }

    /// 見送り後の再試行クールダウン。relayBlockReason の確認（最大 6 秒 + 評価）より
    /// 長くして、tick が毎秒再試行して確認を重ね打ちしないようにする。
    static let relayRetryCooldownSeconds: TimeInterval = 8

    /// 転送先がすぐ受け取れる状態かを確認する。nil なら転送可。
    /// 生成中 / 下書きありの場合は数秒待って再試行し、上限に達したらその理由を返す。
    /// 状態確認自体ができない場合も転送を拒否する。
    private func relayBlockReason(_ destination: PaneController) async -> String? {
        let maxAttempts = 4
        let retryInterval: TimeInterval = 2
        var lastBlock = "転送先の入力欄が使用中"
        for attempt in 0..<maxAttempts {
            if attempt > 0 {
                try? await Task.sleep(nanoseconds: UInt64(retryInterval * 1_000_000_000))
                if Task.isCancelled { return "転送を中断しました" }
            }
            guard let signals = await destination.probeSignals() else {
                return "転送先の状態を確認できません"
            }
            if PaneStateProbe.map(signals) == .generating {
                lastBlock = "転送先が生成中"
                continue
            }
            if signals.chatInputPresent && !signals.chatInputEmpty {
                lastBlock = "転送先の入力欄に下書きがあります"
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
                // 完了には「送信以降に生成を観測 + idle が一定秒継続」まで要求する
                // （idle + baseline 差分だけでは誤完了する。TaskTracker を参照）。
                if TaskTracker.pollingCanComplete(state: pane.state,
                                                  lastGeneratingAt: pane.lastGeneratingAt,
                                                  idleSince: pane.idleSince,
                                                  sentAt: record.sentAt,
                                                  now: now) {
                    let extraction = await pane.extractLatestResponse()
                    guard extraction.ok, let text = extraction.text, !text.isEmpty, text != baseline else { continue }
                    markTaskAnswer(record: record, pane: pane, text: text)
                } else if TaskTracker.fallbackTimingSatisfied(state: pane.state, idleSince: pane.idleSince,
                                                              sentAt: record.sentAt, now: now) {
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
