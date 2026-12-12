import Foundation

/// 新しいウィンドウ（window.open / target=_blank）をどこで開くかの判定結果。
public enum NewWindowDecision: Equatable, Sendable {
    case inAppPopup
    case externalBrowser
}

/// OAuth（accounts.google.com など）で通すことを許可する認証ホストの allowlist。
private let authHostAllowlist: Set<String> = [
    "accounts.google.com",
    "appleid.apple.com",
    "github.com",
    "login.microsoftonline.com",
    "login.live.com",
    "www.facebook.com",
    "discord.com",
]

public func isMuseHost(_ host: String?) -> Bool {
    guard let host = host?.lowercased() else { return false }
    return host == "muse.ai" || host.hasSuffix(".muse.ai")
}

/// 注入先ページが muse.ai かの判定。
public enum MusePageCheck: Equatable, Sendable {
    case muse
    case notMuse
    /// 遷移中（about:blank・ホストなし・URL 取得不能）で判定できない。再試行対象。
    case unknown
}

/// ページの location.href から注入先を判定する。about: やホストのない URL は
/// 遷移途中の一時状態であり得るため、恒久拒否（notMuse）ではなく unknown にする。
public func classifyMusePage(href: String?) -> MusePageCheck {
    guard let href, let url = URL(string: href), url.scheme?.lowercased() != "about",
          let host = url.host, !host.isEmpty else { return .unknown }
    return isMuseHost(host) ? .muse : .notMuse
}

public func isAuthHost(_ host: String?) -> Bool {
    guard let host = host?.lowercased() else { return false }
    if authHostAllowlist.contains(host) { return true }
    return authHostAllowlist.contains { host.hasSuffix(".\($0)") }
}

/// 判定ルール（順に評価）:
/// 1. url が nil / 空 / about: → .inAppPopup（OAuth の popup は空 URL で開くことが多い）
/// 2. muse.ai 系または認証ホスト → .inAppPopup
/// 3. windowFeatures に width/height がある → .inAppPopup
/// 4. openExternalLinksInBrowser が true → .externalBrowser、false → .inAppPopup
public func decideNewWindow(url: URL?, hasPopupFeatures: Bool, openExternalLinksInBrowser: Bool) -> NewWindowDecision {
    guard let url, url.scheme != "about" else { return .inAppPopup }
    if let host = url.host {
        if isMuseHost(host) || isAuthHost(host) { return .inAppPopup }
    } else if url.scheme == "javascript" || url.scheme == "data" {
        return .inAppPopup
    }
    if hasPopupFeatures { return .inAppPopup }
    return openExternalLinksInBrowser ? .externalBrowser : .inAppPopup
}
