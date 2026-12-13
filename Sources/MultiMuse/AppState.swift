import AppKit
import os
import MultiMuseCore

@MainActor
enum AppSettings {
    private static let key = "openExternalLinksInBrowser"

    static var openExternalLinksInBrowser: Bool {
        get { UserDefaults.standard.object(forKey: key) as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: key) }
    }
}

@MainActor
enum AppDirs {
    private static let logger = Logger(subsystem: "com.multimuse.app", category: "storage")

    /// ~/Library/Application Support/MultiMuse/
    static var dataDir: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("MultiMuse", isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: base, withIntermediateDirectories: true)
        } catch {
            // 永続化が不可能な状態を診断できるように、失敗は必ずログに残す
            logger.error("データディレクトリ作成に失敗: \(error.localizedDescription)")
        }
        return base
    }
}

@MainActor
@Observable
final class AppState {
    static let shared = AppState()

    let panes: [PaneController]
    let grid: GridSplitViewController
    let coordination = CoordinationController()

    private(set) var focused: PaneID = .p1
    var showResultsPanel = false
    var showHistoryPanel = false
    var showPresetEditor = false

    private init() {
        let ps = PaneConfig.all.map { PaneController(config: $0) }
        panes = ps
        grid = GridSplitViewController(paneControllers: ps)
        applyFocusVisuals()
        coordination.attach(appState: self)
    }

    var focusedPane: PaneController { panes[focused.index] }

    func focus(_ id: PaneID) {
        focused = id
        applyFocusVisuals()
        let pane = panes[id.index]
        if pane.pendingAttention {
            pane.pendingAttention = false
            coordination.updateBadge()
        }
        if let window = grid.view.window,
           window.firstResponder !== pane.webView {
            window.makeFirstResponder(pane.webView)
        }
    }

    private func applyFocusVisuals() {
        for p in panes { p.isFocused = (p.config.id == focused) }
    }

    func reloadFocused() { focusedPane.reload() }
    func homeFocused() { focusedPane.goHome() }

    /// keyWindow がポップアップならそれを再読み込みする（手動再読込として扱う）。
    @discardableResult
    func reloadPopupIfKey() -> Bool {
        guard let key = NSApp.keyWindow else { return false }
        for p in panes {
            if let popup = p.popups.first(where: { $0.window === key }) {
                p.reloadPopup(popup)
                return true
            }
        }
        return false
    }

    func smartReload() {
        if !reloadPopupIfKey() { reloadFocused() }
    }

    func loadClipboardURLInFocused() {
        let raw = NSPasteboard.general.string(forType: .string)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard let url = URL(string: raw),
              let scheme = url.scheme?.lowercased(),
              scheme == "http" || scheme == "https" else {
            focusedPane.statusMessage = "クリップボードに URL がありません"
            return
        }
        focusedPane.load(url)
    }

    func clearFocusedData() async {
        await focusedPane.clearData()
        focusedPane.statusMessage = "サイトデータを消去しました"
    }
}
