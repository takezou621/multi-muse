import SwiftUI
import MultiMuseCore

/// ペインごとの自動ナッジ設定ポップオーバー。
struct NudgePopover: View {
    let pane: PaneController
    @State private var intervalMinutes: Int = NudgeConfig.standard.intervalMinutes
    @State private var maxCount: Int = NudgeConfig.standard.maxCount
    @State private var presetIndex: Int = NudgeConfig.standard.presetIndex

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("\(pane.config.label) 自動ナッジ")
                .font(.headline)
            Text("ペインが待機中のときに選択したプリセットを定期送信します。生成が始まると自動停止します。")
                .font(.system(size: 10))
                .foregroundStyle(.secondary)
                .frame(width: 220, alignment: .leading)
            Stepper("間隔: \(intervalMinutes) 分", value: $intervalMinutes, in: 1...60)
                .font(.system(size: 12))
            Stepper("最大送信回数: \(maxCount) 回（上限）", value: $maxCount, in: 1...10)
                .font(.system(size: 12))
            Picker("プリセット", selection: $presetIndex) {
                if presetStore.presets.isEmpty {
                    Text("(プリセットなし)").tag(0)
                } else {
                    ForEach(Array(presetStore.presets.enumerated()), id: \.element.id) { index, preset in
                        Text(preset.shortLabel).tag(index)
                    }
                }
            }
            .font(.system(size: 12))
            if pane.nudgeActive {
                Text("実行中: 残り \(pane.nudge.remaining) 回 / 送信済み \(pane.nudge.sentCount) 回")
                    .font(.system(size: 11))
                    .foregroundStyle(.orange)
            } else if let reason = pane.nudge.stopReason {
                Text("停止: \(reason)")
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
            }
            HStack {
                if pane.nudgeActive {
                    Button("停止") {
                        pane.nudge.stop(reason: "手動停止")
                        pane.nudgeActive = false
                    }
                } else {
                    Button("開始") {
                        pane.nudge = NudgeScheduler(config: NudgeConfig(
                            intervalMinutes: intervalMinutes,
                            maxCount: maxCount,
                            presetIndex: presetIndex))
                        pane.nudgeActive = true
                        pane.statusMessage = "自動ナッジを開始（\(intervalMinutes) 分間隔 / 最大 \(maxCount) 回）"
                    }
                    .disabled(presetStore.presets.isEmpty)
                }
                Spacer()
            }
        }
        .padding(12)
        .onAppear {
            intervalMinutes = pane.nudge.config.intervalMinutes
            maxCount = pane.nudge.config.maxCount
            presetIndex = min(pane.nudge.config.presetIndex, max(0, presetStore.presets.count - 1))
        }
    }

    private var presetStore: PresetStore { AppState.shared.coordination.presetStore }
}
