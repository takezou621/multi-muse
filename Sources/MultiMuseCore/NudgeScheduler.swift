import Foundation

/// 自動ナッジの設定。maxCount は必須の上限（1 以上）。
public struct NudgeConfig: Codable, Equatable, Sendable {
    public var intervalMinutes: Int
    public var maxCount: Int
    public var presetIndex: Int

    public init(intervalMinutes: Int, maxCount: Int, presetIndex: Int) {
        self.intervalMinutes = intervalMinutes
        self.maxCount = maxCount
        self.presetIndex = presetIndex
    }

    public static let standard = NudgeConfig(intervalMinutes: 5, maxCount: 3, presetIndex: 0)

    /// 有効な間隔（秒）。下限 1 分。
    public var effectiveInterval: TimeInterval { TimeInterval(Swift.max(1, intervalMinutes) * 60) }
    /// 有効な上限回数。下限 1。
    public var effectiveMaxCount: Int { Swift.max(1, maxCount) }
}

public enum NudgeTickOutcome: Equatable, Sendable {
    case noAction
    case sent
    case stopped(String)
}

/// ペインごとの自動ナッジスケジューラ（純粋ロジック）。
/// - 開始直後の最初の tick で即 1 回送る
/// - 以降は intervalMinutes ごとに送る
/// - 状態が generating / approvalWaiting / loggedOut になったら自動停止
/// - maxCount に到達したら停止（上限は必須）
public struct NudgeScheduler: Sendable {
    public var config: NudgeConfig
    public private(set) var sentCount: Int = 0
    public private(set) var lastSentAt: Date?
    public private(set) var stopped = false
    public private(set) var stopReason: String?
    /// 最初の tick 時刻。unknown が続いた場合の停止判定に使う。
    public private(set) var firstTickAt: Date?
    /// unknown がこの秒数続いたら停止（状態を判定できないまま動き続けないため）。
    public static let unknownGraceSeconds: TimeInterval = 60

    public init(config: NudgeConfig = .standard) {
        self.config = config
    }

    public var finished: Bool { stopped || sentCount >= config.effectiveMaxCount }
    public var remaining: Int { Swift.max(0, config.effectiveMaxCount - sentCount) }
    public var canSendNow: Bool { !finished }

    public mutating func sendNow(at date: Date) {
        guard !finished else { return }
        sentCount += 1
        lastSentAt = date
    }

    public mutating func stop(reason: String) {
        guard !stopped else { return }
        stopped = true
        stopReason = reason
    }

    /// 1 秒タイマーから毎秒呼ぶ。状態と時刻だけに依存する純粋な遷移。
    /// unknown（未プローブ）のうちには送らない。プローブが実状態を返してから送る。
    public mutating func tick(now: Date, state: PaneState) -> NudgeTickOutcome {
        if stopped { return .noAction }
        if firstTickAt == nil { firstTickAt = now }
        switch state {
        case .generating:
            stop(reason: "生成が開始されたため自動ナッジを停止")
            return .stopped(stopReason ?? "")
        case .approvalWaiting:
            stop(reason: "承認待ちのため自動ナッジを停止")
            return .stopped(stopReason ?? "")
        case .loggedOut:
            stop(reason: "未ログインのため自動ナッジを停止")
            return .stopped(stopReason ?? "")
        case .unknown:
            // 状態が確定しないまま垂れ流しにしない: 猶予を過ぎたら停止する
            if let start = firstTickAt, now.timeIntervalSince(start) >= Self.unknownGraceSeconds {
                stop(reason: "ペイン状態を判定できないため自動ナッジを停止")
                return .stopped(stopReason ?? "")
            }
            return .noAction
        case .idle:
            break
        }
        if sentCount >= config.effectiveMaxCount {
            stop(reason: "最大回数 \(config.effectiveMaxCount) 回に到達")
            return .stopped(stopReason ?? "")
        }
        if let last = lastSentAt {
            if now.timeIntervalSince(last) >= config.effectiveInterval {
                sendNow(at: now)
                return .sent
            }
            return .noAction
        }
        sendNow(at: now)
        return .sent
    }
}
