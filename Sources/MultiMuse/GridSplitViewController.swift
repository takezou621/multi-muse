import AppKit
import MultiMuseCore

/// 2x2 ペインのグリッド。NSSplitView を入れ子にし、上下 2 行の縦ディバイダー位置を同期する。
@MainActor
final class GridSplitViewController: NSViewController, NSSplitViewDelegate {
    let paneControllers: [PaneController]
    private let outer: NSSplitView
    private var rows: [NSSplitView] = []
    private(set) var containers: [PaneContainerView] = []
    private var isSyncing = false
    private var lastSyncedColumnX: CGFloat = 0
    private var didRestore = false

    init(paneControllers: [PaneController]) {
        self.paneControllers = paneControllers
        outer = NSSplitView(frame: NSRect(x: 0, y: 0, width: 1200, height: 800))
        outer.isVertical = false
        outer.dividerStyle = .thin
        super.init(nibName: nil, bundle: nil)

        for row in 0..<2 {
            let inner = NSSplitView(frame: NSRect(x: 0, y: 0, width: 1200, height: 400))
            inner.isVertical = true
            inner.dividerStyle = .thin
            for col in 0..<2 {
                let index = row * 2 + col
                let container = PaneContainerView(pane: paneControllers[index])
                containers.append(container)
                paneControllers[index].containerView = container
                inner.addArrangedSubview(container)
            }
            inner.delegate = self
            rows.append(inner)
            outer.addArrangedSubview(inner)
        }
        outer.delegate = self
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("unsupported") }

    override func loadView() {
        view = outer
    }

    override func viewDidAppear() {
        super.viewDidAppear()
        restoreRatiosOnce()
    }

    // MARK: - Ratio persistence

    /// 最初のディバイダーの位置（縦分割なら左から、横分割なら上から）。
    private func firstDividerOffset(_ splitView: NSSplitView) -> CGFloat {
        guard let first = splitView.arrangedSubviews.first else { return 0 }
        if splitView.isVertical {
            return first.frame.maxX
        }
        return splitView.bounds.height - first.frame.minY
    }

    private func saveRatios() {
        let d = UserDefaults.standard
        let rowWidth = rows.first?.bounds.width ?? 0
        let totalHeight = view.bounds.height
        if rowWidth > 10 {
            d.set(Double(firstDividerOffset(rows[0]) / rowWidth), forKey: "grid.colRatio")
        }
        if totalHeight > 10 {
            d.set(Double(firstDividerOffset(outer) / totalHeight), forKey: "grid.rowRatio")
        }
    }

    /// ドラッグ中の連続 UserDefaults 書き込みを避けるためデバウンスする。
    private var saveWorkItem: DispatchWorkItem?
    private func scheduleSaveRatios() {
        saveWorkItem?.cancel()
        let item = DispatchWorkItem { [weak self] in self?.saveRatios() }
        saveWorkItem = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4, execute: item)
    }

    private func restoreRatiosOnce() {
        guard !didRestore, view.bounds.width > 10, view.bounds.height > 10 else { return }
        didRestore = true
        let d = UserDefaults.standard
        let col = min(max(d.object(forKey: "grid.colRatio") as? Double ?? 0.5, 0.15), 0.85)
        let row = min(max(d.object(forKey: "grid.rowRatio") as? Double ?? 0.5, 0.15), 0.85)
        isSyncing = true
        for r in rows {
            r.setPosition(r.bounds.width * CGFloat(col), ofDividerAt: 0)
        }
        outer.setPosition(view.bounds.height * CGFloat(row), ofDividerAt: 0)
        isSyncing = false
        lastSyncedColumnX = firstDividerOffset(rows[0])
    }

    // MARK: - NSSplitViewDelegate

    func splitViewDidResizeSubviews(_ notification: Notification) {
        guard !isSyncing else { return }
        syncColumnsAndSave()
    }

    /// 片方の行で縦ディバイダーが動いたら、もう片方の行に同じ位置を適用する。
    private func syncColumnsAndSave() {
        guard rows.count == 2, !isSyncing else { return }
        let p0 = firstDividerOffset(rows[0])
        let p1 = firstDividerOffset(rows[1])
        let moved0 = abs(p0 - lastSyncedColumnX) > 0.5
        let moved1 = abs(p1 - lastSyncedColumnX) > 0.5
        // 片方だけ動いた場合はその行に追従し、両方動いた（リサイズ等）場合は
        // rows[0] を正として揃える。最後に必ず位置をそろえる。
        if abs(p0 - p1) > 0.5 {
            let target = (moved0 && !moved1) ? p0 : p1
            isSyncing = true
            for r in rows where abs(firstDividerOffset(r) - target) > 0.5 {
                r.setPosition(target, ofDividerAt: 0)
            }
            isSyncing = false
        }
        lastSyncedColumnX = firstDividerOffset(rows[0])
        scheduleSaveRatios()
    }

    func splitView(_ splitView: NSSplitView,
                   constrainMinCoordinate proposedMinimumPosition: CGFloat,
                   ofSubviewAt dividerIndex: Int) -> CGFloat {
        dividerIndex == 0 ? 240 : proposedMinimumPosition
    }

    func splitView(_ splitView: NSSplitView,
                   constrainMaxCoordinate proposedMaximumPosition: CGFloat,
                   ofSubviewAt dividerIndex: Int) -> CGFloat {
        guard dividerIndex == 0 else { return proposedMaximumPosition }
        let axisLength = splitView.isVertical ? splitView.bounds.width : splitView.bounds.height
        return max(240, axisLength - 240)
    }
}
