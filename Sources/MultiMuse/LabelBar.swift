import SwiftUI
import MultiMuseCore

/// ペイン上部のラベルバー: ラベル+アカウント、状態インジケータ（色付きドット+テキスト）、
/// 最終アクティビティ、ステータスメッセージ、転送メニュー、ナッジ、ホーム、再読み込み。
struct LabelBar: View {
    let pane: PaneController
    @State private var showNudgePopover = false

    private var stateColor: Color {
        switch pane.state {
        case .generating: return .orange
        case .idle: return .green
        case .approvalWaiting: return .red
        case .loggedOut: return Color(nsColor: .systemGray)
        case .unknown: return .secondary
        }
    }

    var body: some View {
        HStack(spacing: 6) {
            Circle()
                .fill(stateColor)
                .frame(width: 8, height: 8)
            Text(pane.state.japanese)
                .font(.system(size: 10))
                .foregroundStyle(stateColor)
                .frame(minWidth: 52, alignment: .leading)
            Text(pane.config.label)
                .font(.system(size: 12, weight: .bold))
            Text(pane.config.account)
                .font(.system(size: 10))
                .foregroundStyle(.secondary)
            if pane.pendingAttention {
                Image(systemName: "exclamationmark.circle.fill")
                    .foregroundStyle(.red)
                    .font(.system(size: 10))
                    .help("生成完了 / 承認待ち / 未達（未確認）")
            }
            deliveryChip
            if pane.isLoading {
                ProgressView()
                    .controlSize(.mini)
            }
            if let message = pane.statusMessage {
                Button {
                    if let url = pane.lastDownloadURL {
                        NSWorkspace.shared.activateFileViewerSelecting([url])
                    }
                } label: {
                    Text(message)
                        .font(.system(size: 10))
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                .buttonStyle(.plain)
                .foregroundStyle(.blue)
                .help(message)
            }
            Spacer(minLength: 0)
            Text(pane.lastActivityAt, style: .relative)
                .font(.system(size: 10))
                .foregroundStyle(.secondary)
                .help("最終アクティビティ（状態変化・送信）")
            relayMenu
            Button {
                showNudgePopover = true
            } label: {
                Image(systemName: pane.nudgeActive ? "timer.circle.fill" : "timer")
            }
            .buttonStyle(.borderless)
            .help("自動ナッジ設定")
            .popover(isPresented: $showNudgePopover, arrowEdge: .bottom) {
                NudgePopover(pane: pane)
            }
            Button {
                pane.goHome()
            } label: {
                Image(systemName: "house")
            }
            .buttonStyle(.borderless)
            .help("ホーム")
            Button {
                pane.reload()
            } label: {
                Image(systemName: "arrow.clockwise")
            }
            .buttonStyle(.borderless)
            .help("再読み込み")
        }
        .padding(.horizontal, 8)
        .frame(height: PaneContainerView.labelBarHeight)
        .background(pane.isFocused ? Color.accentColor.opacity(0.10) : Color(nsColor: .controlBackgroundColor))
    }

    /// 到達確認のチップ（設計 §4.2）。進行中は橙、成功は緑（10 秒で消える）、
    /// 未達は赤で押すと「再送」「クリップボードへコピー」を出す。
    @ViewBuilder
    private var deliveryChip: some View {
        if let snapshot = pane.delivery {
            switch snapshot.phase {
            case .delivered:
                if let finishedAt = snapshot.finishedAt,
                   Date().timeIntervalSince(finishedAt) < 10 {
                    let verified = snapshot.appearanceVerified
                    Text(verified ? "✓ 届いた・反応あり" : "✓ 反応あり（表示未確認）")
                        .font(.system(size: 10))
                        .foregroundStyle(.green)
                        .overlay(alignment: .leading) {
                            // 表示未確認の成功は点線の枠で示す
                            if !verified {
                                Rectangle().stroke(style: StrokeStyle(lineWidth: 1, dash: [2]))
                                    .foregroundStyle(.green)
                            }
                        }
                        .help("到達確認: \(snapshot.elapsed, specifier: "%.0f") 秒、注入 \(snapshot.attempts) 回")
                }
            case .undelivered:
                Menu {
                    Button("再送") {
                        _ = AppState.shared.coordination.deliveries.resend(pane: pane)
                    }
                    Button("クリップボードへコピー") {
                        copyDeliveryText(snapshot)
                    }
                } label: {
                    Text("⚠ 未達: \(snapshot.issue?.shortJP ?? "理由不明")")
                        .font(.system(size: 10))
                        .foregroundStyle(.red)
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
                .help("未達: \(snapshot.issue?.japanese ?? "理由不明")（押すと再送・コピー）")
            default:
                let reason = snapshot.issue?.shortJP
                Text("📨 確認中 \(snapshot.attempts)/\(DeliveryTiming.standard.maxInjections)\(reason.map { "・\($0)" } ?? "")")
                    .font(.system(size: 10))
                    .foregroundStyle(.orange)
                    .help("到達確認中: \(snapshot.issue?.japanese ?? "出現と反応を監視しています")")
            }
        }
    }

    private func copyDeliveryText(_ snapshot: Delivery.Snapshot) {
        guard let text = AppState.shared.coordination.deliveries.undeliveredText(for: snapshot.pane) else { return }
        let board = NSPasteboard.general
        board.clearContents()
        board.setString(text, forType: .string)
        pane.statusMessage = "未達のテキストをクリップボードにコピーしました"
    }

    /// 手動転送メニュー + 自動転送トグル（1号 には自動転送を出さない）。
    private var relayMenu: some View {
        Menu {
            ForEach(PaneConfig.all.filter { $0.id != pane.config.id }) { target in
                Button("\(target.label) へ転送") {
                    Task {
                        await AppState.shared.coordination.relay(from: pane.config.id, to: target.id, auto: false)
                    }
                }
            }
            Divider()
            if pane.config.id != .p1 {
                Toggle("生成完了時に 1号 へ自動転送", isOn: Binding(
                    get: { pane.autoRelayEnabled },
                    set: { pane.autoRelayEnabled = $0 }
                ))
            } else {
                Text("1号 は転送先のため自動転送なし")
            }
        } label: {
            Image(systemName: "paperplane")
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .frame(width: 22)
        .help("回答の転送")
    }
}
