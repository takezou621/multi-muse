import SwiftUI
import UniformTypeIdentifiers
import MultiMuseCore

/// 履歴パネル: 直近のエントリ表示 + Markdown エクスポート。
struct HistoryPanelView: View {
    let history = AppState.shared.coordination.history
    @State private var exportMessage: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("ローカル履歴")
                    .font(.headline)
                Text("保存先: ~/Library/Application Support/MultiMuse/history.jsonl（外部サービスなし）")
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
                Spacer()
                Button("Markdown エクスポート…") { export() }
                    .font(.system(size: 11))
            }
            .padding(.horizontal, 12)
            .padding(.top, 12)
            if let message = exportMessage {
                Text(message)
                    .font(.system(size: 11))
                    .foregroundStyle(.blue)
                    .padding(.horizontal, 12)
            }
            if history.records.isEmpty {
                Text("履歴はまだありません。")
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .center)
                Spacer()
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach(Array(history.records.reversed().enumerated()), id: \.element.id) { _, record in
                            HStack(alignment: .top, spacing: 8) {
                                Text(Self.timeFormatter.string(from: record.timestamp))
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                Text(record.kindName())
                                    .font(.system(size: 10, weight: .semibold))
                                    .frame(width: 40, alignment: .leading)
                                Text(record.summary())
                                    .font(.system(size: 11))
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .textSelection(.enabled)
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 1)
                        }
                    }
                    .padding(.bottom, 12)
                }
            }
        }
        .frame(width: 900, height: 560)
    }

    private static let timeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "MM/dd HH:mm:ss"
        return f
    }()

    private func export() {
        let panel = NSSavePanel()
        panel.allowedContentTypes = [UTType.plainText]
        panel.nameFieldStringValue = "multimuse-history.md"
        panel.begin { response in
            guard response == .OK, let url = panel.url else { return }
            do {
                let markdown = history.markdownForExport()
                try markdown.write(to: url, atomically: true, encoding: .utf8)
                exportMessage = "エクスポートしました: \(url.path)"
            } catch {
                exportMessage = "エクスポート失敗: \(error.localizedDescription)"
            }
        }
    }
}

/// プリセット編集シート。
struct PresetEditorView: View {
    @Bindable var store = AppState.shared.coordination.presetStore

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("プリセット編集")
                    .font(.headline)
                Text("クリック送信・自動ナッジで使う文言。Application Support に保存されます。")
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
                Spacer()
                Button("追加") { store.add() }
                    .font(.system(size: 11))
            }
            .padding(.horizontal, 12)
            .padding(.top, 12)
            List {
                ForEach($store.presets) { $preset in
                    VStack(alignment: .leading, spacing: 2) {
                        TextEditor(text: $preset.text)
                            .font(.system(size: 12))
                            .frame(height: 52)
                            .border(Color(nsColor: .separatorColor))
                        HStack {
                            Text(preset.shortLabel)
                                .font(.system(size: 10))
                                .foregroundStyle(.secondary)
                            Spacer()
                            Button("削除") {
                                if let index = store.presets.firstIndex(where: { $0.id == preset.id }) {
                                    store.remove(at: IndexSet(integer: index))
                                }
                            }
                            .font(.system(size: 10))
                        }
                    }
                    .padding(.vertical, 2)
                }
            }
            HStack {
                Spacer()
                Button("保存して閉じる") {
                    store.save()
                    AppState.shared.showPresetEditor = false
                }
                .buttonStyle(.borderedProminent)
                .font(.system(size: 12))
            }
            .padding(.horizontal, 12)
            .padding(.bottom, 12)
        }
        .frame(width: 560, height: 480)
    }
}
