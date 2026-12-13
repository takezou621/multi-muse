import Foundation

/// 到達確認の起点（どの経路で送られたか）。
public enum DeliveryOrigin: String, Codable, Sendable, Equatable, CaseIterable {
    case broadcast
    case task
    case nudge
    case relay
    case manualResend

    public var japanese: String {
        switch self {
        case .broadcast: return "ブロードキャスト"
        case .task: return "タスク"
        case .nudge: return "ナッジ"
        case .relay: return "転送"
        case .manualResend: return "再送"
        }
    }
}

/// 到達確認の局面。waitingReady〜awaitingReaction が進行中、delivered / undelivered が終端。
public enum DeliveryPhase: String, Codable, Sendable, Equatable {
    case waitingReady
    case awaitingAppearance
    case awaitingReaction
    case delivered
    case undelivered

    public var isRunning: Bool {
        switch self {
        case .waitingReady, .awaitingAppearance, .awaitingReaction: return true
        case .delivered, .undelivered: return false
        }
    }
}

/// 未達・待機の理由。japanese は通知とラベル、shortJP は履歴サマリとチップに使う。
public enum DeliveryIssue: String, Codable, Sendable, Equatable, CaseIterable {
    case loggedOut
    case approvalWaiting
    case generating
    case offChat
    case loading
    case draftPresent
    case injectFailed
    case sendButtonMissing
    case sendNotConfirmed
    case notAppeared
    case noReaction
    case probeFailed
    case jsMismatch

    public var japanese: String {
        switch self {
        case .loggedOut: return "未ログインのため送信できません"
        case .approvalWaiting: return "承認待ちのため送信を保留中"
        case .generating: return "生成中のため送信を保留中"
        case .offChat: return "チャット画面以外を表示中（別画面）"
        case .loading: return "ページ読み込み中"
        case .draftPresent: return "入力欄に下書きがあるため保留中"
        case .injectFailed: return "入力欄に書き込めませんでした"
        case .sendButtonMissing: return "送信ボタンが見つかりません（入力済み・未送信）"
        case .sendNotConfirmed: return "送信操作が反映されません（入力欄が残っています）"
        case .notAppeared: return "会話にメッセージが表示されません"
        case .noReaction: return "表示済みですが反応がありません"
        case .probeFailed: return "ページ状態を確認できません"
        case .jsMismatch: return "JS 不整合（Omarchy）"
        }
    }

    public var shortJP: String {
        switch self {
        case .loggedOut: return "未ログイン"
        case .approvalWaiting: return "承認待ち"
        case .generating: return "生成中"
        case .offChat: return "別画面"
        case .loading: return "読み込み中"
        case .draftPresent: return "下書きあり"
        case .injectFailed: return "注入失敗"
        case .sendButtonMissing: return "送信ボタン不明"
        case .sendNotConfirmed: return "送信未確認"
        case .notAppeared: return "会話に表示されない"
        case .noReaction: return "反応なし"
        case .probeFailed: return "状態確認不能"
        case .jsMismatch: return "JS不整合"
        }
    }
}

/// 反応の種別（delivered の記録用）。
public enum DeliveryReaction: String, Codable, Sendable, Equatable {
    case generating
    case newAssistant
    case approval
}

/// タイミング定数（設計 §3）。テストで差し替え可能にするため struct 化。
public struct DeliveryTiming: Sendable, Equatable {
    /// 送信後 fastWindowSeconds までの間隔（短い生成も拾う）
    public var fastPollInterval: TimeInterval
    public var fastWindowSeconds: TimeInterval
    /// 通常のポーリング間隔
    public var pollInterval: TimeInterval
    /// 各注入の送信から出現が確認できなければ再注入へ切り替えるまでの秒数
    public var appearTimeout: TimeInterval
    /// 入力欄に送信文が残っているとき、クリック再送までの秒数
    public var resubmitAfter: TimeInterval
    public var maxInjections: Int
    public var maxResubmits: Int
    /// 出現からこの秒数反応がなければ「反応なし」を表示する（再送はしない）
    public var noReactionNotice: TimeInterval
    /// delivery 開始からこの秒数で理由付き未達にする
    public var deadline: TimeInterval
    /// deadline までの残り時間がこの秒数に足りないときは注入・再送を始めない
    /// （ボタン出現待ちポーリング最大 1.5 秒 + クリア待ち 0.7 秒を含む注入 1 回分に
    /// 足りないと、半端な注入のまま deadline を迎える。watchdog と注入の競合を避ける）
    public var injectionReserveSeconds: TimeInterval

    public init(fastPollInterval: TimeInterval = 0.5,
                fastWindowSeconds: TimeInterval = 6,
                pollInterval: TimeInterval = 1.0,
                appearTimeout: TimeInterval = 8,
                resubmitAfter: TimeInterval = 2,
                maxInjections: Int = 3,
                maxResubmits: Int = 2,
                noReactionNotice: TimeInterval = 15,
                deadline: TimeInterval = 55,
                injectionReserveSeconds: TimeInterval = 3) {
        self.fastPollInterval = fastPollInterval
        self.fastWindowSeconds = fastWindowSeconds
        self.pollInterval = pollInterval
        self.appearTimeout = appearTimeout
        self.resubmitAfter = resubmitAfter
        self.maxInjections = maxInjections
        self.maxResubmits = maxResubmits
        self.noReactionNotice = noReactionNotice
        self.deadline = deadline
        self.injectionReserveSeconds = injectionReserveSeconds
    }

    public static let standard = DeliveryTiming()
}

/// 最初の注入直前に採取する「送信前の会話の基準値」。再注入でも更新しない。
public struct DeliveryBaseline: Codable, Sendable, Equatable {
    public var userMatches: Int
    public var looseMatches: Int
    public var assistantCount: Int
    public var lastAssistantSig: String?
    public var lastBlockMatches: Bool

    public init(userMatches: Int = 0, looseMatches: Int = 0, assistantCount: Int = 0,
                lastAssistantSig: String? = nil, lastBlockMatches: Bool = false) {
        self.userMatches = userMatches
        self.looseMatches = looseMatches
        self.assistantCount = assistantCount
        self.lastAssistantSig = lastAssistantSig
        self.lastBlockMatches = lastBlockMatches
    }

    public init(probe: DeliveryProbeResult) {
        self.init(userMatches: probe.userMatches,
                  looseMatches: probe.looseMatches,
                  assistantCount: probe.assistantCount,
                  lastAssistantSig: probe.lastAssistantSig,
                  lastBlockMatches: probe.lastBlockMatches)
    }
}

/// 1 回の観測。probe は delivery probe の結果（評価できなければ nil）。
public struct DeliveryObservation: Sendable, Equatable {
    public var now: Date
    public var paneState: PaneState?
    public var probe: DeliveryProbeResult?
    public var isLoading: Bool

    public init(now: Date, paneState: PaneState?, probe: DeliveryProbeResult?, isLoading: Bool) {
        self.now = now
        self.paneState = paneState
        self.probe = probe
        self.isLoading = isLoading
    }
}

/// next(_:) が返すアクション。finishDelivered / finishUndelivered は
/// next が内部で終端にセット済みであることを呼び出し側に知らせる（副作用は呼び出し側）。
public enum DeliveryAction: Equatable, Sendable {
    case wait
    case inject(requireEmptyInput: Bool)
    case resubmit
    case finishDelivered
    case finishUndelivered(DeliveryIssue)
}

/// 1 送信の到達確認。純粋な状態機械（JS・タスクなし）。
/// struct ではなく class にしているのは、deadline 監視（watchdog）が
/// ループ停止中の同一インスタンスを終端させる必要があるため。
public final class Delivery {
    /// UI・履歴・セルフテストが読む簡易スナップショット。
    public struct Snapshot: Codable, Sendable, Equatable {
        public var id: UUID
        public var pane: PaneID
        public var origin: DeliveryOrigin
        public var batchID: UUID?
        public var phase: DeliveryPhase
        public var issue: DeliveryIssue?
        public var attempts: Int
        public var resubmits: Int
        public var elapsed: TimeInterval
        public var tAppear: TimeInterval?
        public var tReact: TimeInterval?
        public var appearanceVerified: Bool
        public var duplicateSuspected: Bool
        public var reacted: Bool
        public var finishedAt: Date?
        /// 実際に送信した（注入 ok / 再送クリック ok の）時刻。タスクの完了判定の
        /// 「送信以降」の基準にする。まだ送信していない（注入前の失敗・待機中）は nil。
        public var lastSentAt: Date?
    }

    public let id = UUID()
    public let pane: PaneID
    public let origin: DeliveryOrigin
    public let text: String
    public let requireEmptyInput: Bool
    public let timing: DeliveryTiming
    /// バッチ（一斉送信のまとまり）ID。sendBroadcast が設定する。
    public var batchID: UUID?
    /// キューで待機した場合は run 開始時に実際の開始時刻へ合わせる
    public private(set) var startedAt: Date
    public private(set) var phase: DeliveryPhase = .waitingReady
    public private(set) var attempts = 0
    public private(set) var resubmits = 0
    public private(set) var baseline: DeliveryBaseline?
    public private(set) var lastSentAt: Date?
    /// 直近の再送クリックの時刻（waitingReady での連続 resubmit の間隔制御に使う）
    public private(set) var lastResubmitAt: Date?
    public private(set) var appearedAt: Date?
    public private(set) var reactedAt: Date?
    public private(set) var reaction: DeliveryReaction?
    public private(set) var appearanceVerified = false
    public private(set) var duplicateSuspected = false
    public private(set) var issue: DeliveryIssue?
    public private(set) var finishedAt: Date?
    /// 最初の注入の結果（relay の first-injection await 用）
    public private(set) var firstInjectionResult: ChatInjector.SendResult?
    /// relay の見送りなどで静かに停止させる（終端処理・通知をしない）
    public private(set) var cancelled = false

    public init(pane: PaneID, origin: DeliveryOrigin, text: String,
                requireEmptyInput: Bool, startedAt: Date, timing: DeliveryTiming = .standard) {
        self.pane = pane
        self.origin = origin
        self.text = text
        self.requireEmptyInput = requireEmptyInput
        self.startedAt = startedAt
        self.timing = timing
    }

    public var isTerminal: Bool { phase == .delivered || phase == .undelivered }

    /// relay から見て「入力欄への書き込みまで至った、または至ったか不明だが
    /// 実際には送信されている可能性がある」結果か。
    /// - ok / send-not-executed / send-not-confirmed: 書き込みまで至った（評価は
    ///   成功している。送信クリックの成否だけが不明）。
    /// - evaluate-failed: 評価がタイムアウトを含めて失敗したため書き込みの成否も
    ///   不明だが、実際には書き込まれて送信されている可能性がある。
    /// これらの結果のときは relay を再試行（defer）せず delivery に送信・出現確認を
    /// 任せる。delivery には baseline があるので出現・反応の追跡を続けられ、
    /// 書き込まれていなければ出現タイムアウト後の再注入で救われる。
    public static func wroteOrPossiblySent(_ result: ChatInjector.SendResult?) -> Bool {
        guard let result else { return false }
        if result.ok { return true }
        switch result.reason {
        case "send-not-executed", "send-not-confirmed", "evaluate-failed":
            return true
        default:
            return false
        }
    }

    /// relay の見送りで delivery を静かに止めてよいか。
    /// 書き込みまで至った（可能性のある）結果は止めない（wroteOrPossiblySent 参照）。
    /// 注入前に確定した失敗（no-input など）だけを止める。
    public static func cancellable(firstInjection: ChatInjector.SendResult?) -> Bool {
        !wroteOrPossiblySent(firstInjection)
    }

    /// delivery の待機理由を relay の見送り（再試行対象）reason コードに写像する。
    /// 待機理由が出た時点で最初の注入結果として見送りを返し、relay は従来の
    /// deferRelay（クールダウン後の再試行）に到達できる。relay の上限カウント
    /// （RelayGuard.countsTowardDeferralLimit）と表示文言（SendResult.failureReasonJP）
    /// はこのコードで判定するので、日本語文を渡さないこと。
    /// - probeFailed は「注入前の probe 失敗」＝書き込みを試みていない状態なので、
    ///   書き込みの成否不明（wroteOrPossiblySent に含まれる）の注入時
    ///   evaluate-failed とは区別する。
    public static func deferralReason(for issue: DeliveryIssue) -> String? {
        switch issue {
        case .draftPresent: return "input-not-empty"
        case .generating: return "pane-generating"
        case .approvalWaiting: return "pane-approval-waiting"
        case .loggedOut: return "pane-logged-out"
        case .offChat, .loading: return "host-unknown"
        case .probeFailed: return "probe-failed"
        case .injectFailed, .sendButtonMissing, .sendNotConfirmed, .notAppeared, .noReaction, .jsMismatch:
            return nil
        }
    }

    /// キュー待ちを実際の実行開始時刻へ合わせる（deadline の起点を揃える）。
    public func begin(at date: Date) {
        if phase == .waitingReady, lastSentAt == nil, attempts == 0 {
            startedAt = date
        }
    }

    /// relay の見送りなどで静かに停止させる。終端処理（履歴・通知）はしない。
    public func cancel() {
        cancelled = true
    }

    public func setBaseline(_ b: DeliveryBaseline) {
        baseline = b
    }

    // MARK: - 判定（設計 §2.3）

    private func appearanceDetected(_ probe: DeliveryProbeResult) -> Bool {
        guard probe.ok, let base = baseline else { return false }
        // tier は診断用のため判定に使わない（JS は userMatches > 0 のとき必ず
        // tier = "user" を返すので、件数の比較だけで同じ結果になる）
        if probe.userMatches > base.userMatches { return true }
        if probe.looseMatches > base.looseMatches { return true }
        if probe.lastBlockMatches && !base.lastBlockMatches { return true }
        return false
    }

    private func duplicateDetected(_ probe: DeliveryProbeResult) -> Bool {
        guard probe.ok, let base = baseline else { return false }
        return probe.userMatches >= base.userMatches + 2
            || probe.looseMatches >= base.looseMatches + 2
    }

    /// 強い階層（ユーザー発言）セレクタが会話のユーザー発言を 1 つも捉えられていない
    /// （userTotal == 0）のにアシスタント要素は見えている状態。検出器の強い階層が
    /// 実機の DOM に合っていない可能性が高く、出現検知は弱い階層と末尾ブロックだけに
    /// 頼ることになる。needle が見つからないとき「まだ描画されていない」と区別できず
    /// 再注入は二重送信につながるため、反応の観測だけを続けて deadline で終わらせる。
    /// 既存会話で送信文だけが見つからない（userTotal > 0）ケースは検出器が機能して
    /// いるので、通常どおり出現タイムアウトからの再注入に任せる。
    private func detectorBlind(_ probe: DeliveryProbeResult) -> Bool {
        probe.ok && probe.userTotal == 0 && probe.assistantCount > 0
    }

    private func reactionDetected(_ obs: DeliveryObservation) -> DeliveryReaction? {
        guard let sent = lastSentAt, obs.now >= sent else { return nil }
        if let probe = obs.probe, probe.ok, let base = baseline {
            if probe.assistantCount > base.assistantCount { return .newAssistant }
            if let sig = probe.lastAssistantSig, let baseSig = base.lastAssistantSig, sig != baseSig {
                return .newAssistant
            }
        }
        if obs.paneState == .generating { return .generating }
        if obs.paneState == .approvalWaiting { return .approval }
        return nil
    }

    // MARK: - 遷移（設計 §2.4）

    /// 1 観測あたりの状態遷移。終端アクションのときは内部で phase を確定済み。
    @discardableResult
    public func next(_ obs: DeliveryObservation) -> DeliveryAction {
        guard !isTerminal, !cancelled else { return .wait }
        // 1. deadline
        if obs.now.timeIntervalSince(startedAt) >= timing.deadline {
            let issue = self.issue ?? defaultIssue()
            finishUndelivered(issue, at: obs.now)
            return .finishUndelivered(issue)
        }
        switch phase {
        case .waitingReady: return nextWaitingReady(obs)
        case .awaitingAppearance: return nextAwaitingAppearance(obs)
        case .awaitingReaction: return nextAwaitingReaction(obs)
        case .delivered, .undelivered: return .wait
        }
    }

    private func nextWaitingReady(_ obs: DeliveryObservation) -> DeliveryAction {
        // 再注入待ちの間に出現していたら注入しない（二重送信防止）
        if appearedAt != nil || (obs.probe.map { appearanceDetected($0) } ?? false) {
            if appearedAt == nil { appearedAt = obs.now }
            issue = nil
            phase = .awaitingReaction
            return .wait
        }
        if obs.isLoading { issue = .loading; return .wait }
        if let probe = obs.probe, !probe.ok {
            if probe.reason == "js-mismatch" {
                finishUndelivered(.jsMismatch, at: obs.now)
                return .finishUndelivered(.jsMismatch)
            }
            issue = probe.reason == "not-muse-host" ? .offChat : .probeFailed
            return .wait
        }
        if obs.probe == nil { issue = .probeFailed; return .wait }
        switch obs.paneState {
        case .loggedOut: issue = .loggedOut; return .wait
        case .approvalWaiting: issue = .approvalWaiting; return .wait
        case .generating: issue = .generating; return .wait
        default: break
        }
        guard let probe = obs.probe else { issue = .probeFailed; return .wait }
        if !probe.inputPresent { issue = .offChat; return .wait }
        if requireEmptyInput && !probe.inputEmpty && !probe.inputHasNeedle {
            issue = .draftPresent
            return .wait
        }
        if probe.inputHasNeedle {
            // 前回の delivery が入力欄に残した文を送り直す。出現判定の基準を
            // この観測から確定しないと、再送クリックが成功しても出現を検知できず
            // （baseline が nil のため）、クリア後の再注入で二重送信になる。
            if baseline == nil { baseline = DeliveryBaseline(probe: probe) }
            guard resubmits < timing.maxResubmits else {
                issue = .sendNotConfirmed
                return .wait
            }
            // 送信と再送クリックの両方を最新側で見る（awaitingAppearance と同じ基準）
            let lastSend = [lastResubmitAt, lastSentAt].compactMap { $0 }.max()
            if let last = lastSend, obs.now.timeIntervalSince(last) < timing.resubmitAfter {
                issue = .sendNotConfirmed
                return .wait
            }
            return .resubmit
        }
        return .inject(requireEmptyInput: attempts > 0 || requireEmptyInput)
    }

    private func nextAwaitingAppearance(_ obs: DeliveryObservation) -> DeliveryAction {
        let now = obs.now
        // 出現を先に確かめる（反応と同時に観測されたら「表示あり」と記録する）
        if let probe = obs.probe, appearanceDetected(probe) {
            if appearedAt == nil { appearedAt = now }
            if duplicateDetected(probe) { duplicateSuspected = true }
            appearanceVerified = true
            issue = nil
            phase = .awaitingReaction
            return .wait
        }
        if let reaction = reactionDetected(obs) {
            recordReaction(reaction, at: now)
            finishDelivered(at: now)
            return .finishDelivered
        }
        guard let sent = lastSentAt else { return .wait }
        // resubmit 判定は再送クリック（失敗も含む）の直後にも間隔を置く（N6）。
        // lastSentAt だけを見ると recordResubmit(ok:false) の後で間隔を守らず連打する。
        // appearTimeout は設計 §2.4 のとおり「各注入の送信から」のまま。
        let lastAttempt = [sent, lastResubmitAt].compactMap { $0 }.max() ?? sent
        let sinceAttempt = now.timeIntervalSince(lastAttempt)
        if sinceAttempt >= timing.resubmitAfter,
           let probe = obs.probe, probe.ok, probe.inputHasNeedle,
           resubmits < timing.maxResubmits {
            return .resubmit
        }
        if now.timeIntervalSince(sent) >= timing.appearTimeout {
            if let probe = obs.probe, probe.ok {
                if attempts < timing.maxInjections && probe.inputEmpty {
                    if detectorBlind(probe) {
                        // 検出器が実機の DOM に合っていない可能性が高い。再注入すると
                        // 二重送信の危険があるため、反応の観測だけを続けて deadline で
                        // 終わらせる（反応を観測したら delivered になる経路は維持）。
                        issue = .notAppeared
                        return .wait
                    }
                    // 次の tick で再注入（waitingReady で出現を再確認してから）
                    phase = .waitingReady
                    return .wait
                }
                if !probe.inputEmpty {
                    // 送信文がまだ入力欄にある: 送信操作が反映されていない
                    if issue != .sendNotConfirmed && issue != .sendButtonMissing {
                        issue = .sendNotConfirmed
                    }
                    return .wait
                }
                issue = .notAppeared
                return .wait
            }
            // プローブ不能: 現在の issue のまま待機（deadline で終端する）
            return .wait
        }
        return .wait
    }

    private func nextAwaitingReaction(_ obs: DeliveryObservation) -> DeliveryAction {
        if let reaction = reactionDetected(obs) {
            recordReaction(reaction, at: obs.now)
            finishDelivered(at: obs.now)
            return .finishDelivered
        }
        if obs.paneState == .loggedOut { issue = .loggedOut; return .wait }
        if let appeared = appearedAt,
           obs.now.timeIntervalSince(appeared) >= timing.noReactionNotice {
            issue = .noReaction
        }
        return .wait
    }

    private func recordReaction(_ r: DeliveryReaction, at: Date) {
        guard reaction == nil else { return }
        reaction = r
        reactedAt = at
    }

    private func defaultIssue() -> DeliveryIssue {
        switch phase {
        case .awaitingReaction: return .noReaction
        case .awaitingAppearance: return .notAppeared
        default: return .probeFailed
        }
    }

    // MARK: - 注入結果の反映（設計 §2.4 の表）

    public func recordInjection(_ r: ChatInjector.SendResult, at: Date) {
        // 終端後の遅着きの結果で状態を動かさない（phase・attempts を壊さない）
        guard !isTerminal, !cancelled else { return }
        if firstInjectionResult == nil { firstInjectionResult = r }
        attempts += 1
        if r.reason == "js-mismatch" {
            finishUndelivered(.jsMismatch, at: at)
            return
        }
        if r.ok {
            phase = .awaitingAppearance
            lastSentAt = at
            issue = nil
            return
        }
        switch r.reason {
        case "send-not-executed":
            phase = .awaitingAppearance
            lastSentAt = at
            issue = .sendButtonMissing
        case "send-not-confirmed":
            phase = .awaitingAppearance
            lastSentAt = at
            issue = .sendNotConfirmed
        case "evaluate-failed":
            // 評価がタイムアウトしただけで、実際には書き込まれて送信されている
            // 可能性がある。即時の再注入は二重送信につながるため send-not-confirmed
            // と同じ扱いにし、appearTimeout と出現再確認を経てから再注入する。
            phase = .awaitingAppearance
            lastSentAt = at
            issue = .probeFailed
        case "no-input", "set-value-failed":
            phase = .waitingReady
            issue = .injectFailed
        case "input-not-empty":
            phase = .waitingReady
            issue = .draftPresent
        case "input-unknown":
            phase = .waitingReady
            issue = .probeFailed
        case "not-muse-host", "host-unknown":
            phase = .waitingReady
            issue = .offChat
        default:
            phase = .waitingReady
            issue = .probeFailed
        }
    }

    public func recordResubmit(ok: Bool, at: Date) {
        // 終端後の遅着きの結果で状態を動かさない（resubmits を壊さない）
        guard !isTerminal, !cancelled else { return }
        resubmits += 1
        lastResubmitAt = at
        if ok {
            // クリックで送信できた: 以後は注入後と同じく出現・反応を監視する
            phase = .awaitingAppearance
            lastSentAt = at
            issue = nil
        }
    }

    // MARK: - 終端

    public func finishDelivered(at: Date) {
        guard !isTerminal else { return }
        phase = .delivered
        issue = nil
        finishedAt = at
    }

    public func finishUndelivered(_ issue: DeliveryIssue, at: Date) {
        guard !isTerminal else { return }
        phase = .undelivered
        self.issue = issue
        finishedAt = at
    }

    public func elapsed(now: Date = Date()) -> TimeInterval {
        (isTerminal ? finishedAt ?? now : now).timeIntervalSince(startedAt)
    }

    public func snapshot(now: Date = Date()) -> Snapshot {
        Snapshot(id: id, pane: pane, origin: origin, batchID: batchID,
                 phase: phase, issue: issue,
                 attempts: attempts, resubmits: resubmits,
                 elapsed: elapsed(now: now),
                 tAppear: appearedAt.map { $0.timeIntervalSince(startedAt) },
                 tReact: reactedAt.map { $0.timeIntervalSince(startedAt) },
                 appearanceVerified: appearanceVerified,
                 duplicateSuspected: duplicateSuspected,
                 reacted: reaction != nil,
                 finishedAt: finishedAt,
                 lastSentAt: lastSentAt)
    }
}
