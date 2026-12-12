import Foundation

/// ペイン識別子。rawValue は 1〜4（左上・右上・左下・右下）。
public enum PaneID: Int, CaseIterable, Sendable, Codable, Hashable {
    case p1 = 1
    case p2 = 2
    case p3 = 3
    case p4 = 4

    /// PaneConfig.all / AppState.panes へのインデックス。
    public var index: Int { rawValue - 1 }

    public var label: String {
        switch self {
        case .p1: return "1号"
        case .p2: return "2号"
        case .p3: return "3号"
        case .p4: return "4号"
        }
    }
}

/// ペインの固定設定。dataStoreID は design で確定した値であり、変更禁止
/// （変更するとそのペインのログインセッションが消える）。
public struct PaneConfig: Sendable, Hashable, Identifiable {
    public let id: PaneID
    public let label: String
    public let account: String
    public let dataStoreID: UUID

    public static let homeURL = URL(string: "https://muse.ai")!
    /// applicationNameForUserAgent に追加する文字列。WKWebView の UA に Safari 系トークンを
    /// 確実に含め、muse.ai や OAuth プロバイダの組み込み判定を通しやすくする。
    public static let safariAppName = "Version/26.0 Safari/605.1.15"

    public static let all: [PaneConfig] = [
        PaneConfig(id: .p1, label: "1号", account: "kawai@muse.ai",
                   dataStoreID: UUID(uuidString: "3F6A1C2E-8B4D-4E7A-9C15-2D7B6E0A1F01")!),
        PaneConfig(id: .p2, label: "2号", account: "xaxa@muse.ai",
                   dataStoreID: UUID(uuidString: "3F6A1C2E-8B4D-4E7A-9C15-2D7B6E0A1F02")!),
        PaneConfig(id: .p3, label: "3号", account: "takezou@muse.ai",
                   dataStoreID: UUID(uuidString: "3F6A1C2E-8B4D-4E7A-9C15-2D7B6E0A1F03")!),
        PaneConfig(id: .p4, label: "4号", account: "4go@muse.ai",
                   dataStoreID: UUID(uuidString: "3F6A1C2E-8B4D-4E7A-9C15-2D7B6E0A1F04")!),
    ]

    public static func config(for id: PaneID) -> PaneConfig {
        all[id.index]
    }
}
