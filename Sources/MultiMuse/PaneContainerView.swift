import AppKit
import Observation
import SwiftUI
import MultiMuseCore

/// ラベルバー（上 32pt）+ WebView のペインコンテナ。フォーカス中はアクセント枠を付ける。
@MainActor
final class PaneContainerView: NSView {
    let pane: PaneController
    private let labelHosting: NSHostingView<LabelBar>
    static let labelBarHeight: CGFloat = 32

    init(pane: PaneController) {
        self.pane = pane
        self.labelHosting = NSHostingView(rootView: LabelBar(pane: pane))
        super.init(frame: NSRect(x: 0, y: 0, width: 600, height: 400))
        wantsLayer = true
        addSubview(labelHosting)
        addSubview(pane.webView)
        applyFocusRing()
        observeFocus()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("unsupported") }

    override func layout() {
        super.layout()
        let b = bounds
        labelHosting.frame = NSRect(x: 0, y: b.height - Self.labelBarHeight,
                                    width: b.width, height: Self.labelBarHeight)
        pane.webView.frame = NSRect(x: 0, y: 0,
                                    width: b.width, height: max(0, b.height - Self.labelBarHeight))
        labelHosting.needsLayout = true
    }

    private func observeFocus() {
        withObservationTracking { [weak self] in
            _ = self?.pane.isFocused
        } onChange: { [weak self] in
            Task { @MainActor [weak self] in
                self?.applyFocusRing()
                self?.observeFocus()
            }
        }
    }

    private func applyFocusRing() {
        guard let layer else { return }
        if pane.isFocused {
            layer.borderWidth = 2
            layer.borderColor = NSColor.controlAccentColor.cgColor
        } else {
            layer.borderWidth = 0
            layer.borderColor = nil
        }
    }
}
