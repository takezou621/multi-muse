import Foundation

/// ブロードキャストのプリセット。アプリ内の文言のみを送る（外部サービスなし）。
public struct Preset: Codable, Equatable, Sendable, Identifiable {
    public var id: UUID
    public var text: String

    public init(id: UUID = UUID(), text: String) {
        self.id = id
        self.text = text
    }

    public var shortLabel: String {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let first = t.components(separatedBy: "。").first ?? t
        if first.count > 14 { return String(first.prefix(14)) + "…" }
        return first.isEmpty ? "(空)" : first
    }

    public static let defaults: [Preset] = [
        Preset(text: "現在の進捗と次アクションをこのチャットで報告してください。"),
        Preset(text: "担当タスクの状態を報告してください。停滞している場合は理由と必要な判断を明記してください。"),
        Preset(text: "確認依頼です。問題がなければ「問題なし」とだけ返信してください。問題があれば具体的に指摘してください。"),
    ]
}

public enum PresetCodec {
    public static func encode(_ presets: [Preset]) -> String? {
        guard let data = try? JSONEncoder().encode(presets) else { return nil }
        return String(data: data, encoding: .utf8)
    }

    public static func decode(_ text: String) -> [Preset]? {
        guard let data = text.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode([Preset].self, from: data)
    }
}
