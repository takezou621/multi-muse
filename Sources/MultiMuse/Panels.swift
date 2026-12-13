import SwiftUI
import UniformTypeIdentifiers
import MultiMuseCore

/// 履歴パネル: 直近のエントリ表示 + Markdown エクスポート。
struct HistoryPanelView: View {
    let history = AppState.shared.coordination.history
    @State private var exportMessage: String?
    /// 異常レポート操作（最新をコピー）の結果メッセージ。エクスポートのメッセージとは別に持つ
    /// （同じ @State を共用すると上下に同じメッセージが二重表示される）。
    @State private var reportMessage: String?
    /// 保存済みレポートの一覧。body 評価のたびにディレクトリを列挙しないよう
    /// onAppear で読む。
    @State private var reportFiles: [URL] = []

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("ローカル履歴")
                    .font(.headline)
                Text("保存先: ~/Library/Application Support/MultiMuse/history.jsonl（履歴自体は外部送信なし）")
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

            Divider()
            crashReportsSection()
        }
        .frame(width: 900, height: 560)
        .onAppear { reloadReports() }
    }

    /// 異常レポートの節: 一覧（新しい順・最大 8 件）+ 最新をコピー / フォルダを開く。
    @ViewBuilder
    private func crashReportsSection() -> some View {
        let files = reportFiles
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text("異常レポート")
                    .font(.subheadline)
                Text("保存先: ~/Library/Application Support/MultiMuse/crash-reports/（gh 認証時に GitHub Issue として自動送信、直近 20 件を保持）")
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
                Spacer()
                Button("最新をコピー") { copyLatest() }
                    .font(.system(size: 11))
                    .disabled(files.isEmpty)
                Button("フォルダを開く") { CrashReporter.shared.openReportsFolder() }
                    .font(.system(size: 11))
                    .disabled(files.isEmpty)
            }
            if files.isEmpty {
                Text("異常レポートはありません。")
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
            } else {
                ForEach(files.prefix(8), id: \.lastPathComponent) { file in
                    Text(file.lastPathComponent)
                        .font(.system(size: 10, design: .monospaced))
                        .textSelection(.enabled)
                }
                if files.count > 8 {
                    Text("ほか \(files.count - 8) 件（フォルダを開いて確認できます）")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                }
            }
            if let message = reportMessage {
                Text(message)
                    .font(.system(size: 11))
                    .foregroundStyle(.blue)
            }
        }
        .padding(.horizontal, 12)
        .padding(.bottom, 10)
    }

    private func reloadReports() {
        reportFiles = CrashReporter.shared.reportFiles()
    }

    private func copyLatest() {
        // 1 回だけ読む（読みっぱなしの二重読込をしない）
        guard let text = CrashReporter.shared.latestReportText() else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        reportMessage = "最新の異常レポートをコピーしました"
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
