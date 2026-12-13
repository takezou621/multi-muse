import Foundation

public enum PaneTaskStatus: String, Codable, Sendable {
    case pending
    case done
    case failed
    case timeout
}

public struct TaskEntry: Codable, Equatable, Sendable {
    public var pane: PaneID
    public var status: PaneTaskStatus
    public var answer: String?
    public var finishedAt: Date?
    /// 送信前に記録した直近応答。これと抽出結果が変化したときだけ「新しい回答」として完了扱いにする。
    public var baseline: String?
    /// 生成を観測できずフォールバック判定で完了にした場合 true（推定完了）。
    /// 旧データとの互換のため Optional（nil = 通常完了）。
    public var viaFallback: Bool?
    /// 到達確認で未達になったときの理由（deliveryNote）。旧データとの互換のため Optional。
    public var deliveryNote: String?
    /// delivery が実際に送信した時刻。タスクの完了判定（pollingCanComplete /
    /// fallbackTimingSatisfied）の「送信以降」の基準にする。送信していない
    /// （delivery が待機中・進行中）は nil で、そのエントリは完了判定から外す。
    /// 旧データとの互換のため Optional。
    public var lastSentAt: Date?

    public init(pane: PaneID, status: PaneTaskStatus, answer: String? = nil,
                finishedAt: Date? = nil, baseline: String? = nil, viaFallback: Bool? = nil,
                deliveryNote: String? = nil, lastSentAt: Date? = nil) {
        self.pane = pane
        self.status = status
        self.answer = answer
        self.finishedAt = finishedAt
        self.baseline = baseline
        self.viaFallback = viaFallback
        self.deliveryNote = deliveryNote
        self.lastSentAt = lastSentAt
    }
}

/// ブロードキャストをタスクとして追跡した記録。各ペインの回答を集めて
/// 結果パネルで横並び比較する。
public struct TaskRecord: Codable, Equatable, Sendable, Identifiable {
    public var id: UUID
    public var text: String
    public var sentAt: Date
    public var timeoutSeconds: Double
    public var entries: [TaskEntry]
    public var label: String?

    public init(id: UUID = UUID(), text: String, sentAt: Date, timeoutSeconds: Double,
                entries: [TaskEntry], label: String? = nil) {
        self.id = id
        self.text = text
        self.sentAt = sentAt
        self.timeoutSeconds = timeoutSeconds
        self.entries = entries
        self.label = label
    }

    public var isComplete: Bool {
        entries.allSatisfy { $0.status != .pending }
    }

    public var statusCounts: (done: Int, failed: Int, pending: Int) {
        var done = 0, failed = 0, pending = 0
        for e in entries {
            switch e.status {
            case .done: done += 1
            case .failed, .timeout: failed += 1
            case .pending: pending += 1
            }
        }
        return (done, failed, pending)
    }
}

public enum TaskTracker {
    /// 生成完了の確定（自動転送・回答抽出）前に idle が続いていなければならない秒数。
    /// プローブは 3 秒間隔のため、連続 2 回以上の idle 観測（= 4 秒以上の持続）に相当する。
    public static let completionMinimumIdleSeconds: TimeInterval = 4

    /// 生成完了（generating → idle）遷移の判定。
    public static func isGenerationTransition(from: PaneState, to: PaneState) -> Bool {
        from == .generating && to == .idle
    }

    /// 毎秒ポーリングでの完了判定。idle + baseline 差分だけでは完了にしない
    /// （生成が起きていない純粋な抽出ドリフトを誤完了させるため）。
    /// 「送信（sentAt）以降に generating を観測し、かつ idle が一定秒続いている」
    /// ことを要求する。idleSince はプローブが idle を観測し始めた時刻。
    /// 短い生成の観測取りこぼしは送信と並行する連続プローブ（アプリ側 probeRapidly）
    /// で埋め、それでも漏れた場合は fallbackTimingSatisfied / fallbackAnswerAcceptable
    /// のフォールバックで拾う。
    public static func pollingCanComplete(state: PaneState, lastGeneratingAt: Date?, idleSince: Date?,
                                          sentAt: Date, now: Date,
                                          minimumIdleSeconds: TimeInterval = TaskTracker.completionMinimumIdleSeconds) -> Bool {
        guard state == .idle,
              let generatedAt = lastGeneratingAt, generatedAt > sentAt,
              let since = idleSince, now.timeIntervalSince(since) >= minimumIdleSeconds else { return false }
        return true
    }

    /// 生成を観測できなかった場合のフォールバック完了に必要な idle 持続秒数。
    public static let fallbackMinimumIdleSeconds: TimeInterval = 10
    /// フォールバック完了に必要な送信からの経過秒数。
    public static let fallbackMinimumSinceSendSeconds: TimeInterval = 15

    /// 生成の観測を取りこぼした短い生成向けのフォールバック（時間条件）。
    /// 送信から一定秒が経ち、かつ送信以降の idle が一定秒続いていることを要求する。
    /// idle の起点は送信時刻より前に遡らせない（送信前から続く idle では満たさない）。
    public static func fallbackTimingSatisfied(state: PaneState, idleSince: Date?, sentAt: Date, now: Date,
                                               minimumIdleSeconds: TimeInterval = TaskTracker.fallbackMinimumIdleSeconds,
                                               minimumSinceSendSeconds: TimeInterval = TaskTracker.fallbackMinimumSinceSendSeconds) -> Bool {
        guard state == .idle, let since = idleSince,
              now.timeIntervalSince(sentAt) >= minimumSinceSendSeconds else { return false }
        return now.timeIntervalSince(max(since, sentAt)) >= minimumIdleSeconds
    }

    /// フォールバック完了で採用してよい抽出結果か。基準応答から変化していることに加え、
    /// 抽出が自分の送信文そのもの（ユーザー発言の誤抽出、H2）でないことを要求する:
    /// 送信文と一致・送信文の一部・送信文を除くと何も残らない、のいずれも不可。
    /// 送信文を含む抽出結果で、送信文を除いた残りがこの文字数（空白除去後）以下なら
    /// 「ラベル付きエコー」（"You 要約して" / "あなた: 要約して" 等）とみなして採用しない。
    public static let fallbackEchoResidualMaxLength = 20

    /// フォールバック完了で採用してよい抽出結果か。基準応答から変化していることに加え、
    /// 抽出が自分の送信文のエコー（ユーザー発言の誤抽出、H1/H2）でないことを要求する。
    /// 比較は空白・改行をすべて除いた形で行う（描画による改行・空白の変形を吸収）:
    /// 送信文の一部である、または送信文を含み残りが短い（ラベル程度）なら不可。
    /// 生成を観測できなかった場合だけの経路なので、短い質問への短い回答が送信文を
    /// 含むケースは取りこぼし得る（通常経路かタイムアウトに委ねる）。
    public static func fallbackAnswerAcceptable(extracted: String?, baseline: String?, sentText: String) -> Bool {
        guard let extracted, let baseline else { return false }
        let answer = ResponseExtractor.normalize(extracted)
        guard !answer.isEmpty, answer != ResponseExtractor.normalize(baseline) else { return false }
        let compactAnswer = removingWhitespace(answer)
        let compactSent = removingWhitespace(sentText)
        guard !compactSent.isEmpty else { return true }
        if compactSent.contains(compactAnswer) { return false }
        guard compactAnswer.contains(compactSent) else { return true }
        let residual = compactAnswer.replacingOccurrences(of: compactSent, with: "")
        return residual.count > fallbackEchoResidualMaxLength
    }

    private static func removingWhitespace(_ s: String) -> String {
        String(s.filter { !$0.isWhitespace })
    }

    /// 1 エントリの状態を更新する（pending 以外への二重更新は無視）。
    /// 実際に更新が適用されたかを返す（履歴の二重記録防止に使う）。
    @discardableResult
    public static func update(record: inout TaskRecord, pane: PaneID, status: PaneTaskStatus,
                              answer: String?, at: Date, viaFallback: Bool = false) -> Bool {
        guard let i = record.entries.firstIndex(where: { $0.pane == pane }) else { return false }
        guard record.entries[i].status == .pending else { return false }
        record.entries[i].status = status
        record.entries[i].answer = answer
        record.entries[i].finishedAt = at
        record.entries[i].viaFallback = viaFallback ? true : nil
        return true
    }

    /// タイムアウト適用。更新があった pane を返す。
    @discardableResult
    public static func applyTimeouts(record: inout TaskRecord, now: Date) -> [PaneID] {
        var changed: [PaneID] = []
        guard !record.isComplete else { return changed }
        let deadline = record.sentAt.addingTimeInterval(record.timeoutSeconds)
        guard now >= deadline else { return changed }
        for i in record.entries.indices where record.entries[i].status == .pending {
            record.entries[i].status = .timeout
            record.entries[i].finishedAt = now
            changed.append(record.entries[i].pane)
        }
        return changed
    }

    /// 到達確認 delivery をタスク記録に結び付ける（バッチ → タスク、なければ
    /// pending の最新タスク）。タスク配信（.task）以外の delivery
    /// （broadcast・nudge・relay・manualResend）は pending タスクの検索に使わない:
    /// batch に紐付かない無関係な delivery の終端が pending タスクの状態を変えない
    /// ようにする。手動再送（.manualResend）も検索対象から外す: 未達文の再送は
    /// タスクに紐付かない（N-2）。batchID なしで検索すると、そのペインの無関係な
    /// pending タスクを failed にしてしまう。元のタスク配信が未達になった時点で
    /// entry は failed 記録済みなので、再送の成否をタスクに反映する経路は不要。
    public static func deliveryTaskRecordID(records: [TaskRecord], pane: PaneID,
                                            batchTaskRecordID: UUID?,
                                            origin: DeliveryOrigin) -> UUID? {
        if let batchTaskRecordID { return batchTaskRecordID }
        guard origin == .task else { return nil }
        return records.first(where: { record in
            record.entries.contains { $0.pane == pane && $0.status == .pending }
        })?.id
    }

    /// タスク完了判定の「送信以降」の基準時刻。delivery が実際に送信した時刻
    /// （entry.lastSentAt）を優先する。nil のとき、そのペインに delivery が存在
    /// しない（旧データ・再起動後などで送信時刻が残っていない）エントリだけ
    /// record.sentAt で代替する。delivery がまだ走っている（送信待ち）エントリは
    /// 判定から外すため nil を返す。
    public static func completionSentAt(entryLastSentAt: Date?, recordSentAt: Date,
                                        deliveryRunning: Bool) -> Date? {
        if let recorded = entryLastSentAt { return recorded }
        if deliveryRunning { return nil }
        return recordSentAt
    }
}
