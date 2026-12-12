import AppKit
import MultiMuseCore

/// アプリ内のキーボード / マウスルーティング。
/// ローカルモニタは WKWebView より前にイベントを見るため、ページの JS が
/// ⌘1 などを握りつぶす前に処理できる。
@MainActor
enum KeyboardRouter {
    private static var installed = false

    static func install() {
        guard !installed else { return }
        installed = true
        NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .leftMouseDown]) { event in
            MainActor.assumeIsolated { Self.handle(event) }
        }
    }

    private static func handle(_ event: NSEvent) -> NSEvent? {
        let app = AppState.shared
        guard let gridWindow = app.grid.view.window else { return event }

        // メインウィンドウ以外（ポップアップ）: ⌘R でそのポップアップを再読み込み。
        if event.window !== gridWindow {
            if event.type == .keyDown, isCmdOnly(event),
               event.charactersIgnoringModifiers == "r",
               let popup = popup(for: event.window, in: app) {
                popup.webView.reload()
                return nil
            }
            return event
        }

        switch event.type {
        case .keyDown:
            guard isCmdOnly(event), let ch = event.charactersIgnoringModifiers else { return event }
            switch ch {
            case "r":
                app.smartReload()
                return nil
            case "1", "2", "3", "4":
                guard let id = PaneID(rawValue: Int(ch) ?? 0) else { return event }
                app.focus(id)
                return nil
            default:
                return event
            }
        case .leftMouseDown:
            let point = event.locationInWindow
            for p in app.panes {
                guard let v = p.containerView, v.window === gridWindow else { continue }
                let local = v.convert(point, from: nil)
                if v.bounds.contains(local) {
                    if app.focused != p.config.id { app.focus(p.config.id) }
                    break
                }
            }
            return event
        default:
            return event
        }
    }

    private static func popup(for window: NSWindow?, in app: AppState) -> PopupWindowController? {
        guard let window else { return nil }
        for p in app.panes {
            if let popup = p.popups.first(where: { $0.window === window }) { return popup }
        }
        return nil
    }

    private static func isCmdOnly(_ event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        return flags == .command
    }
}
