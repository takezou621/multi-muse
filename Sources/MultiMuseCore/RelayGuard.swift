import Foundation

/// relay の見送り（defer）判定の純粋部分（omarchy の core/relay.py と対応）。
/// 判定には reason コードだけを渡すこと（日本語の表示文言を渡すと除外判定に
/// 一致しなくなる。表示文言は deferRelay の別引数で運ぶ）。
public enum RelayGuard {
    /// 同一生成あたりの見送り上限。これを超えたら転送を断念し再試行を止める。
    public static let deferralLimit = 3

    /// 上限カウントの対象外の見送り理由は delivery ループの実行待ち（pane-queued）
    /// だけ。キュー待ちは relay の await に deadline を消費させず、キューが進めば
    /// 必ず実行される。承認待ち・生成中はユーザーの承認や生成完了まで解消しない
    /// 恐れがあるためカウント対象にし、上限で断念する（未達通知・手動再送に委ねる）。
    public static let deferralLimitExemptReasons: Set<String> = ["pane-queued"]

    /// 再試行の対象になる relay 失敗種別（一時的: ページ遷移中・下書き・確認不能・
    /// delivery ループの待機理由）。これ以外の失敗（not-muse-host や送信自体の
    /// 失敗）は確定扱いとして lastRelayAt に記録する。evaluate-failed は
    /// Delivery.wroteOrPossiblySent で先に拾われるのでここには到達しないが、
    /// その前提が崩れたときに再試行に倒れるよう残す。
    public static let retriableRelayReasons: Set<String> = [
        "input-not-empty", "input-unknown", "host-unknown", "evaluate-failed", "cancelled",
        "pane-generating", "pane-queued", "pane-approval-waiting", "pane-logged-out",
        "probe-failed",
    ]

    public static func countsTowardDeferralLimit(reason: String) -> Bool {
        !deferralLimitExemptReasons.contains(reason)
    }

    public static func isRetriable(reason: String) -> Bool {
        retriableRelayReasons.contains(reason)
    }
}
