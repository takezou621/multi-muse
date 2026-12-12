import AppKit
import os
import MultiMuseCore

/// プリセットの永続化（Application Support/MultiMuse/presets.json）。
@MainActor
@Observable
final class PresetStore {
    var presets: [Preset] = Preset.defaults
    private let logger = Logger(subsystem: "com.multimuse.app", category: "presets")

    private var fileURL: URL { AppDirs.dataDir.appendingPathComponent("presets.json") }

    init() {
        load()
    }

    func load() {
        guard let text = try? String(contentsOf: fileURL, encoding: .utf8),
              let loaded = PresetCodec.decode(text), !loaded.isEmpty else { return }
        presets = loaded
    }

    func save() {
        guard let text = PresetCodec.encode(presets) else { return }
        do {
            try text.write(to: fileURL, atomically: true, encoding: .utf8)
        } catch {
            logger.error("プリセット保存に失敗: \(error.localizedDescription)")
        }
    }

    func add() {
        presets.append(Preset(text: ""))
        save()
    }

    func remove(at offsets: IndexSet) {
        presets.remove(atOffsets: offsets)
        if presets.isEmpty { presets = Preset.defaults }
        save()
    }
}

/// 履歴の追記と読み込み（~/Library/Application Support/MultiMuse/history.jsonl）。
@MainActor
@Observable
final class HistoryStore {
    private(set) var records: [HistoryRecord] = []
    private let fileURL: URL
    private let maxInMemory = 500
    private let logger = Logger(subsystem: "com.multimuse.app", category: "history")

    init() {
        fileURL = AppDirs.dataDir.appendingPathComponent("history.jsonl")
        load()
    }

    func load() {
        guard let text = try? String(contentsOf: fileURL, encoding: .utf8) else { return }
        let loaded = HistoryCodec.decode(text)
        records = Array(loaded.suffix(maxInMemory))
    }

    func append(_ kind: HistoryRecord.Kind) {
        let record = HistoryRecord(kind: kind)
        records.append(record)
        if records.count > maxInMemory {
            records.removeFirst(records.count - maxInMemory)
        }
        appendToFile(record)
    }

    private func appendToFile(_ record: HistoryRecord) {
        guard let line = HistoryCodec.encodeLine(record) else { return }
        if !FileManager.default.fileExists(atPath: fileURL.path) {
            FileManager.default.createFile(atPath: fileURL.path, contents: nil)
        }
        guard let handle = try? FileHandle(forWritingTo: fileURL) else {
            logger.error("履歴ファイルを開けません: \(self.fileURL.path)")
            return
        }
        defer { try? handle.close() }
        do {
            _ = try handle.seekToEnd()
            try handle.write(contentsOf: Data((line + "\n").utf8))
        } catch {
            logger.error("履歴の追記に失敗: \(error.localizedDescription)")
        }
    }

    func markdownForExport() -> String {
        HistoryCodec.markdown(records: records)
    }
}
