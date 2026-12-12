import SwiftUI
import MultiMuseCore

/// タスクの回答をペイン別に横並びで比較するパネル。
struct ResultsPanelView: View {
    let tasks = AppState.shared.coordination.tasks

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("タスク結果")
                    .font(.headline)
                Text("送信ごとに各ペインの回答を収集します（タイムアウト 10 分）")
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
                Spacer()
                Text("完了すると自動で回答を取得します。")
                    .font(.system(size: 10))
                    .foregroundStyle(.tertiary)
            }
            .padding(.horizontal, 12)
            .padding(.top, 12)
            if tasks.records.isEmpty {
                Spacer()
                Text("タスクはまだありません。ブロードキャストバーで「タスクとして記録」を有効にして送信してください。")
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .center)
                Spacer()
            } else {
                ScrollView {
                    VStack(spacing: 16) {
                        ForEach(tasks.records) { record in
                            TaskRow(record: record)
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.bottom, 12)
                }
            }
        }
        .frame(width: 1180, height: 660)
    }
}

struct TaskRow: View {
    let record: TaskRecord

    private static let timeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "MM/dd HH:mm:ss"
        return f
    }()

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Text(Self.timeFormatter.string(from: record.sentAt))
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
                Text(record.text)
                    .font(.system(size: 12, weight: .medium))
                    .lineLimit(1)
                Spacer()
                let c = record.statusCounts
                Text("完了 \(c.done) / 失敗 \(c.failed) / 待ち \(c.pending)")
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
            }
            HStack(alignment: .top, spacing: 8) {
                ForEach(record.entries, id: \.pane) { entry in
                    TaskEntryColumn(entry: entry)
                }
            }
        }
        .padding(8)
        .background(Color(nsColor: .controlBackgroundColor))
        .cornerRadius(8)
    }
}

struct TaskEntryColumn: View {
    let entry: TaskEntry

    private var statusColor: Color {
        switch entry.status {
        case .pending: return .orange
        case .done: return .green
        case .failed: return .red
        case .timeout: return Color(nsColor: .systemGray)
        }
    }

    private var statusText: String {
        switch entry.status {
        case .pending: return "待ち"
        case .done: return entry.viaFallback == true ? "完了（推定）" : "完了"
        case .failed: return "失敗"
        case .timeout: return "タイムアウト"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 4) {
                Circle().fill(statusColor).frame(width: 7, height: 7)
                Text("\(entry.pane.rawValue)号 \(statusText)")
                    .font(.system(size: 11, weight: .semibold))
            }
            ScrollView {
                Text(entry.answer ?? (entry.status == .pending ? "回答待ち…" : "回答なし"))
                    .font(.system(size: 11, design: .monospaced))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
                    .padding(4)
            }
            .frame(height: 300)
            .background(Color(nsColor: .textBackgroundColor))
            .cornerRadius(4)
        }
        .frame(maxWidth: .infinity)
    }
}
