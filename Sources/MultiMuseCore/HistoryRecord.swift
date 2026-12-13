import Foundation

/// 送信 1 件ごとのペイン別結果（履歴に残す）。
public struct PaneSendOutcome: Codable, Equatable, Sendable {
    public var pane: PaneID
    public var ok: Bool
    public var detail: String?

    public init(pane: PaneID, ok: Bool, detail: String? = nil) {
        self.pane = pane
        self.ok = ok
        self.detail = detail
    }
}

/// ローカル履歴の 1 レコード。JSONL として Application Support に追記する。
public struct HistoryRecord: Codable, Equatable, Sendable, Identifiable {
    public enum Kind: Codable, Equatable, Sendable {
        case send(targets: [PaneID], text: String, results: [PaneSendOutcome])
        case answer(pane: PaneID, characters: Int, preview: String)
        case stateChange(pane: PaneID, from: PaneState, to: PaneState)
        case nudge(pane: PaneID, action: String)
        case relay(from: PaneID, to: PaneID, characters: Int, auto: Bool, note: String? = nil)
        case taskUpdate(taskID: UUID, pane: PaneID, status: PaneTaskStatus)
        /// 到達確認の終端 1 件。outcome は "delivered" / "undelivered"、note は
        /// delivered なら表示・反応の内訳、undelivered なら理由（shortJP）。
        case delivery(pane: PaneID, origin: DeliveryOrigin, outcome: String,
                      attempts: Int, resubmits: Int, elapsed: Double, note: String? = nil)
    }

    public var id: UUID
    public var timestamp: Date
    public var kind: Kind

    public init(id: UUID = UUID(), timestamp: Date = Date(), kind: Kind) {
        self.id = id
        self.timestamp = timestamp
        self.kind = kind
    }

    /// 人間可読な 1 行サマリ（日本語）。
    public func summary() -> String {
        switch kind {
        case .send(let targets, _, let results):
            let t = targets.map { "\($0.rawValue)号" }.joined(separator: "・")
            let okCount = results.filter { $0.ok }.count
            return "送信 → \(t)（成功 \(okCount)/\(results.count)）"
        case .answer(let pane, let characters, let preview):
            let p = preview.isEmpty ? "" : "「\(preview)」"
            return "\(pane.rawValue)号 の回答を取得（\(characters) 文字）\(p)"
        case .stateChange(let pane, let from, let to):
            return "\(pane.rawValue)号 状態: \(from.japanese) → \(to.japanese)"
        case .nudge(let pane, let action):
            return "\(pane.rawValue)号 ナッジ: \(action)"
        case .relay(let from, let to, let characters, let auto, let note):
            var s = "\(from.rawValue)号 → \(to.rawValue)号 転送（\(characters) 文字\(auto ? ", 自動" : "")）"
            if let note { s += " — \(note)" }
            return s
        case .taskUpdate(_, let pane, let status):
            return "\(pane.rawValue)号 タスク状態: \(status.rawValue)"
        case .delivery(let pane, let origin, let outcome, let attempts, let resubmits, let elapsed, let note):
            let prefix = "\(pane.rawValue)号 到達確認: "
            if outcome == "delivered" {
                var s = prefix + "到達（\(note ?? "")、\(String(format: "%.1f", elapsed)) 秒、\(origin.japanese)）"
                if resubmits > 0 { s += "・再送クリック \(resubmits) 回" }
                return s
            }
            var s = prefix + "未達（\(note ?? "理由不明")、注入 \(attempts) 回、\(String(format: "%.1f", elapsed)) 秒、\(origin.japanese)）"
            if resubmits > 0 { s += "・再送クリック \(resubmits) 回" }
            return s
        }
    }

    public func kindName() -> String {
        switch kind {
        case .send: return "送信"
        case .answer: return "回答"
        case .stateChange: return "状態"
        case .nudge: return "ナッジ"
        case .relay: return "転送"
        case .taskUpdate: return "タスク"
        case .delivery: return "到達"
        }
    }
}

public enum HistoryCodec {
    /// 秒未満を保持する ISO8601（テキスト可読性のフォールバック用）。
    static let isoFormatter: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    static let isoFormatterPlain: ISO8601DateFormatter = ISO8601DateFormatter()

    static let encoder: JSONEncoder = {
        let e = JSONEncoder()
        // timeIntervalSinceReferenceDate（Double）で丸めなしに往復させる
        e.dateEncodingStrategy = .custom { date, encoder in
            var container = encoder.singleValueContainer()
            try container.encode(date.timeIntervalSinceReferenceDate)
        }
        return e
    }()
    static let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.dateDecodingStrategy = .custom { decoder in
            let container = try decoder.singleValueContainer()
            if let seconds = try? container.decode(Double.self) {
                return Date(timeIntervalSinceReferenceDate: seconds)
            }
            let text = try container.decode(String.self)
            if let date = isoFormatter.date(from: text) { return date }
            if let date = isoFormatterPlain.date(from: text) { return date }
            // 壊れた日付は「今日」に偽装せずレコードごと落とす
            throw DecodingError.dataCorruptedError(in: container,
                                                   debugDescription: "Unrecognized date format: \(text)")
        }
        return d
    }()

    /// 1 レコードを JSON 1 行にする。
    public static func encodeLine(_ record: HistoryRecord) -> String? {
        guard let data = try? encoder.encode(record) else { return nil }
        return String(data: data, encoding: .utf8)
    }

    /// JSONL テキストをパースする。壊れた行は無視する。
    public static func decode(_ text: String) -> [HistoryRecord] {
        text.split(separator: "\n", omittingEmptySubsequences: true).compactMap { line in
            guard let data = String(line).data(using: .utf8) else { return nil }
            return try? decoder.decode(HistoryRecord.self, from: data)
        }
    }

    static func timeFormatter(_ f: DateFormatter = makeTimeFormatter()) -> DateFormatter { f }

    static func makeTimeFormatter() -> DateFormatter {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd HH:mm:ss"
        f.locale = Locale(identifier: "ja_JP")
        return f
    }

    /// Markdown エクスポート（テーブル + 回答プレビュー）。
    public static func markdown(records: [HistoryRecord]) -> String {
        let fmt = makeTimeFormatter()
        var lines: [String] = []
        lines.append("# multi-muse 履歴")
        lines.append("")
        lines.append("エクスポート日時: \(fmt.string(from: Date()))")
        lines.append("")
        lines.append("| 時刻 | 種別 | 内容 |")
        lines.append("|---|---|---|")
        for r in records {
            let s = r.summary().replacingOccurrences(of: "|", with: "\\|").replacingOccurrences(of: "\n", with: " ")
            lines.append("| \(fmt.string(from: r.timestamp)) | \(r.kindName()) | \(s) |")
        }
        lines.append("")
        lines.append("## 回答プレビュー")
        lines.append("")
        for r in records {
            if case .answer(let pane, let characters, let preview) = r.kind, !preview.isEmpty {
                lines.append("- \(fmt.string(from: r.timestamp)) \(pane.rawValue)号（\(characters) 文字）:")
                for l in preview.split(separator: "\n", omittingEmptySubsequences: false) {
                    lines.append("  > \(l)")
                }
            }
        }
        lines.append("")
        return lines.joined(separator: "\n")
    }
}
