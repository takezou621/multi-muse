import Foundation

/// Web コンテンツプロセス異常終了の再読込ポリシー。
/// Omarchy 版 core/crash_policy.py と同じ挙動（全件対応）:
///
/// - 指数バックオフ: 1 → 2 → 4 → 8 → … 秒（上限 30 秒）で遅延再読込
/// - 60 秒窓内は 5 回まで再読込可、6 回目で停止（stop）
/// - stop 後は手動再読込（reset してから reload）まで自動再読込しない
///
/// 時刻はすべて呼び出し側から渡す（Unix 秒）ため、単体テストで自由に進められる。
public enum CrashAction: Equatable {
    case reload
    case stop
}

public struct CrashDecision: Equatable {
    /// record() の結果。delay は action が reload のときだけ使う。
    public let action: CrashAction
    /// 次の自動再読込までの待ち秒（stop 時は 0）
    public let delay: TimeInterval
    /// 60 秒窓内の異常終了回数（今回を含む）
    public let windowCount: Int
    /// reset 以降の累計
    public let total: Int

    public init(action: CrashAction, delay: TimeInterval,
                windowCount: Int, total: Int) {
        self.action = action
        self.delay = delay
        self.windowCount = windowCount
        self.total = total
    }
}

public struct CrashReloadPolicy {
    public let windowSeconds: TimeInterval
    public let maxReloadsPerWindow: Int
    public let baseDelay: TimeInterval
    public let maxDelay: TimeInterval

    private var events: [TimeInterval] = []
    public private(set) var total = 0

    public init(windowSeconds: TimeInterval = 60,
                maxReloadsPerWindow: Int = 5,
                baseDelay: TimeInterval = 1,
                maxDelay: TimeInterval = 30) {
        self.windowSeconds = windowSeconds
        self.maxReloadsPerWindow = maxReloadsPerWindow
        self.baseDelay = baseDelay
        self.maxDelay = maxDelay
    }

    /// 異常終了を 1 件記録し、次のアクションを返す。
    ///
    /// - 窓（windowSeconds）の外の記録は捨てる
    /// - 窓内の記録数が上限を超えたら stop（この回は再読込しない）
    /// - 待ち時間は累計回数に応じ baseDelay * 2^(n-1)、上限 maxDelay
    ///   （窓がリセットしても安定しない限り待ちが短く戻らない）
    public mutating func record(now: TimeInterval) -> CrashDecision {
        events.removeAll { now - $0 >= windowSeconds }
        events.append(now)
        total += 1
        let windowCount = events.count
        if windowCount > maxReloadsPerWindow {
            return CrashDecision(action: .stop, delay: 0,
                                 windowCount: windowCount, total: total)
        }
        let delay = min(maxDelay, baseDelay * pow(2, Double(total - 1)))
        return CrashDecision(action: .reload, delay: delay,
                             windowCount: windowCount, total: total)
    }

    /// 手動再読込などで呼ぶ。窓・累計ともにクリアする。
    public mutating func reset() {
        events.removeAll()
        total = 0
    }
}
