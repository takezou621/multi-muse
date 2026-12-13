import SwiftUI
import MultiMuseCore

@main
struct MultiMuseApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate

    var body: some Scene {
        Window("multi-muse", id: "main") {
            RootView()
        }
        .defaultSize(width: 1440, height: 960)
        .commands { AppCommands() }
    }
}

/// ルート: 2x2 グリッド（NSViewControllerRepresentable 経由で長寿命 WebView を保持）+ 下部ブロードキャストバー。
struct RootView: View {
    @Bindable var appState = AppState.shared

    var body: some View {
        VStack(spacing: 0) {
            GridHost()
            BroadcastBarView()
        }
        .frame(minWidth: 800, minHeight: 600)
        .sheet(isPresented: $appState.showResultsPanel) { ResultsPanelView() }
        .sheet(isPresented: $appState.showHistoryPanel) { HistoryPanelView() }
        .sheet(isPresented: $appState.showPresetEditor) { PresetEditorView() }
    }
}

/// AppState.shared.grid をそのまま返すだけ。新しく生成しない（WebView の二重生成防止）。
struct GridHost: NSViewControllerRepresentable {
    func makeNSViewController(context: Context) -> NSViewController {
        AppState.shared.grid
    }

    func updateNSViewController(_ nsViewController: NSViewController, context: Context) {}
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationWillFinishLaunching(_ notification: Notification) {
        KeyboardRouter.install()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        DebugHooks.configure()
        DebugHooks.start(appState: AppState.shared)
        // 異常レポート: 未捕捉例外ハンドラ（既存は温存して連鎖）と通知の配線
        CrashReporter.installUncaughtExceptionHandler()
        CrashReporter.shared.notifyHandler = { title, body in
            AppState.shared.coordination.notify(title: title, body: body)
        }
        AppState.shared.coordination.requestNotificationAuthorization()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

/// メニュー。キー処理の実体は KeyboardRouter（ローカルモニタ）と AppState。
struct AppCommands: Commands {
    var body: some Commands {
        CommandGroup(after: .toolbar) {
            Button("フォーカス中のペインを再読み込み") { AppState.shared.smartReload() }
                .keyboardShortcut("r", modifiers: .command)
            Button("フォーカス中のペインをホームへ") { AppState.shared.homeFocused() }
                .keyboardShortcut("h", modifiers: [.command, .shift])
            Divider()
            ForEach(PaneConfig.all) { cfg in
                Button("ペイン\(cfg.label) にフォーカス") { AppState.shared.focus(cfg.id) }
                    .keyboardShortcut(KeyEquivalent(Character(String(cfg.id.rawValue))), modifiers: .command)
            }
            Divider()
            Button("クリップボードの URL をフォーカス中のペインで開く") { AppState.shared.loadClipboardURLInFocused() }
                .keyboardShortcut("o", modifiers: [.command, .shift])
            Toggle("外部リンクを既定のブラウザで開く", isOn: externalLinksBinding)
            Divider()
            Button("フォーカス中のペインのデータを消去…") { confirmAndClearData() }
            Divider()
            Button("タスク結果パネル…") { AppState.shared.showResultsPanel = true }
                .keyboardShortcut("e", modifiers: [.command, .shift])
            Button("履歴パネル…") { AppState.shared.showHistoryPanel = true }
                .keyboardShortcut("y", modifiers: [.command, .shift])
            Button("プリセット編集…") { AppState.shared.showPresetEditor = true }
        }
    }

    private var externalLinksBinding: Binding<Bool> {
        Binding(get: { AppSettings.openExternalLinksInBrowser },
                set: { AppSettings.openExternalLinksInBrowser = $0 })
    }

    private func confirmAndClearData() {
        let alert = NSAlert()
        alert.messageText = "このペインのサイトデータを消去しますか？"
        alert.informativeText = "フォーカス中のペインの Cookie 等をすべて削除し、ログアウト状態に戻します。"
        alert.addButton(withTitle: "消去")
        alert.addButton(withTitle: "キャンセル")
        if alert.runModal() == .alertFirstButtonReturn {
            Task { await AppState.shared.clearFocusedData() }
        }
    }
}
