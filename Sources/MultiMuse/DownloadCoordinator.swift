import AppKit
import WebKit
import MultiMuseCore

/// WKDownload の宛先決定とステータス表示。
@MainActor
final class DownloadCoordinator: NSObject, WKDownloadDelegate {
    static let shared = DownloadCoordinator()

    private struct Entry {
        weak var pane: PaneController?
        var destination: URL?
    }

    private var entries: [ObjectIdentifier: Entry] = [:]

    func register(_ download: WKDownload, pane: PaneController) {
        // キャンセル等で終了したダウンロードのエントリを掃除しつつ登録（単一成長防止）
        entries = entries.filter { $0.value.pane != nil }
        // WKDownload.delegate はここで設定しないと宛先決定が呼ばれない
        download.delegate = self
        entries[ObjectIdentifier(download)] = Entry(pane: pane, destination: nil)
    }

    func download(_ download: WKDownload,
                  decideDestinationUsing response: URLResponse,
                  suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let directory = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        // 進行中のダウンロードの宛先も衝突判定に含める（WKDownload は完了時に
        // ファイルを作るため、ディスク上ではまだ見えない）。
        let inFlight = Set(entries.values.compactMap { $0.destination?.path })
        let destination = DownloadNaming.uniqueDestination(in: directory, suggested: suggestedFilename) {
            inFlight.contains($0.path) || FileManager.default.fileExists(atPath: $0.path)
        }
        // WKDownload は宛先に既存ファイルがあると失敗するため、ここでファイルを
        // 先に作ってはいけない。uniqueDestination が衝突しないパスを返すに任せる。
        entries[ObjectIdentifier(download)]?.destination = destination
        entries[ObjectIdentifier(download)]?.pane?.statusMessage = "保存中… \(destination.lastPathComponent)"
        completionHandler(destination)
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let entry = entries[ObjectIdentifier(download)] else { return }
        if let pane = entry.pane, let destination = entry.destination {
            pane.statusMessage = "保存完了: \(destination.lastPathComponent)"
            pane.lastDownloadURL = destination
            pane.touch()
        }
        entries.removeValue(forKey: ObjectIdentifier(download))
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        guard let entry = entries[ObjectIdentifier(download)] else { return }
        entry.pane?.statusMessage = "ダウンロード失敗: \(error.localizedDescription)"
        entries.removeValue(forKey: ObjectIdentifier(download))
    }
}
