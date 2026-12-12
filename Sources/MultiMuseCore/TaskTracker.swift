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

    public init(pane: PaneID, status: PaneTaskStatus, answer: String? = nil,
                finishedAt: Date? = nil, baseline: String? = nil) {
        self.pane = pane
        self.status = status
        self.answer = answer
        self.finishedAt = finishedAt
        self.baseline = baseline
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
    /// 短い生成の観測取りこぼしは送信直後の連続プローブ（アプリ側 probeRapidly）
    /// で埋める。
    public static func pollingCanComplete(state: PaneState, lastGeneratingAt: Date?, idleSince: Date?,
                                          sentAt: Date, now: Date,
                                          minimumIdleSeconds: TimeInterval = TaskTracker.completionMinimumIdleSeconds) -> Bool {
        guard state == .idle,
              let generatedAt = lastGeneratingAt, generatedAt > sentAt,
              let since = idleSince, now.timeIntervalSince(since) >= minimumIdleSeconds else { return false }
        return true
    }

    /// 1 エントリの状態を更新する（pending 以外への二重更新は無視）。
    /// 実際に更新が適用されたかを返す（履歴の二重記録防止に使う）。
    @discardableResult
    public static func update(record: inout TaskRecord, pane: PaneID, status: PaneTaskStatus,
                              answer: String?, at: Date) -> Bool {
        guard let i = record.entries.firstIndex(where: { $0.pane == pane }) else { return false }
        guard record.entries[i].status == .pending else { return false }
        record.entries[i].status = status
        record.entries[i].answer = answer
        record.entries[i].finishedAt = at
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
}
