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
                    .help("生成完了 / 承認待ち（未確認）")
            }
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
