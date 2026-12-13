import SwiftUI
import MultiMuseCore

/// ウィンドウ下部のブロードキャストバー:
/// テキスト入力 + 対象チェックボックス（1号〜4号 / 全員）+ プリセット + 送信 + 結果表示。
struct BroadcastBarView: View {
    let appState = AppState.shared
    @Bindable var coordination = AppState.shared.coordination
    @State private var showHistory = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            targetRow
            presetRow
            HStack(alignment: .bottom, spacing: 8) {
                TextEditor(text: $coordination.draft)
                    .font(.system(size: 12))
                    .frame(height: 56)
                    .overlay(alignment: .topLeading) {
                        if coordination.draft.isEmpty {
                            Text("選択したペインのチャットに送るテキスト…")
                                .font(.system(size: 11))
                                .foregroundStyle(.tertiary)
                                .padding(.top, 6)
                                .padding(.leading, 6)
                                .allowsHitTesting(false)
                        }
                    }
                    .border(Color(nsColor: .separatorColor))
                VStack(spacing: 4) {
                    Button {
                        let text = coordination.draft
                        Task { await coordination.sendBroadcast(text) }
                    } label: {
                        Label("送信", systemImage: "paperplane.fill")
                            .frame(width: 90)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(coordination.draft.isEmpty || coordination.targets.isEmpty || coordination.isSending)
                    Toggle("タスクとして記録", isOn: $coordination.trackAsTask)
                        .font(.system(size: 10))
                }
            }
            resultRow
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(Color(nsColor: .controlBackgroundColor))
        .dividerBackground()
    }

    private var targetRow: some View {
        HStack(spacing: 10) {
            Text("対象")
                .font(.system(size: 11, weight: .semibold))
            ForEach(PaneConfig.all) { cfg in
                Toggle(cfg.label, isOn: targetBinding(cfg.id))
                    .font(.system(size: 11))
            }
            Button("全員") {
                coordination.targets = Set(PaneID.allCases)
            }
            .font(.system(size: 11))
            Button("解除") {
                coordination.targets.removeAll()
            }
            .font(.system(size: 11))
            Spacer()
            Button("タスク結果…") { appState.showResultsPanel = true }
                .font(.system(size: 11))
            Button("履歴…") { appState.showHistoryPanel = true }
                .font(.system(size: 11))
            Button("プリセット編集…") { appState.showPresetEditor = true }
                .font(.system(size: 11))
        }
    }

    private var presetRow: some View {
        HStack(spacing: 6) {
            Text("プリセット")
                .font(.system(size: 11, weight: .semibold))
            ForEach(coordination.presetStore.presets.prefix(4)) { preset in
                Button(preset.shortLabel) {
                    coordination.sendPreset(preset)
                }
                .font(.system(size: 11))
                .help(preset.text)
                .disabled(coordination.targets.isEmpty || coordination.isSending)
            }
            Spacer()
            Text(coordination.lastSendSummary ?? "送信先のペインを選択してください")
                .font(.system(size: 10))
                .foregroundStyle(.secondary)
                .lineLimit(1)
        }
    }

    @ViewBuilder
    private var resultRow: some View {
        HStack(spacing: 8) {
            ForEach(PaneID.allCases, id: \.rawValue) { id in
                // delivery の局面を優先（灰=確認中、緑=到達、赤=未達）。なければ注入結果。
                if let snapshot = coordination.deliveries.deliveries[id] {
                    let color: Color = {
                        switch snapshot.phase {
                        case .delivered: return .green
                        case .undelivered: return .red
                        default: return .secondary
                        }
                    }()
                    HStack(spacing: 3) {
                        Circle()
                            .fill(color)
                            .frame(width: 7, height: 7)
                        Text("\(id.rawValue)号")
                            .font(.system(size: 10))
                    }
                    .help(deliveryHelp(snapshot))
                } else if let result = coordination.lastSendResults[id] {
                    HStack(spacing: 3) {
                        Circle()
                            .fill(result.ok ? Color.green : Color.red)
                            .frame(width: 7, height: 7)
                        Text("\(id.rawValue)号")
                            .font(.system(size: 10))
                    }
                    .help(result.ok ? "送信成功（\(result.methodLabel)）" : (result.failureReasonJP ?? "失敗"))
                }
            }
            if coordination.clipboardFallbackText != nil {
                Button("失敗テキストをコピー") {
                    coordination.copyFallbackToClipboard()
                }
                .font(.system(size: 10))
                .buttonStyle(.bordered)
            }
            Spacer()
        }
        .frame(height: (coordination.lastSendResults.isEmpty && coordination.deliveries.deliveries.isEmpty)
                && coordination.clipboardFallbackText == nil ? 0 : 16)
    }

    private func deliveryHelp(_ snapshot: Delivery.Snapshot) -> String {
        switch snapshot.phase {
        case .delivered:
            return "到達（\(snapshot.appearanceVerified ? "表示・反応あり" : "反応のみ")、\(Int(snapshot.elapsed))秒、注入\(snapshot.attempts)回）"
        case .undelivered:
            return "未達: \(snapshot.issue?.japanese ?? "理由不明")（\(Int(snapshot.elapsed))秒、注入\(snapshot.attempts)回）"
        default:
            return "到達確認中\(snapshot.issue.map { "・\($0.japanese)" } ?? "")（\(Int(snapshot.elapsed))秒、注入\(snapshot.attempts)回）"
        }
    }

    private func targetBinding(_ id: PaneID) -> Binding<Bool> {
        Binding(
            get: { coordination.targets.contains(id) },
            set: {
                if $0 { coordination.targets.insert(id) } else { coordination.targets.remove(id) }
            }
        )
    }
}

extension View {
    /// ブロードキャストバーとグリッドの境界線。
    func dividerBackground() -> some View {
        overlay(alignment: .top) {
            Rectangle()
                .fill(Color(nsColor: .separatorColor))
                .frame(height: 1)
        }
    }
}
