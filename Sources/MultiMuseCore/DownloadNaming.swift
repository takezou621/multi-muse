import Foundation

/// WKDownload の保存先 naming。既存ファイルがあると WKDownload は失敗するため、
/// 必ずユニークなパスを返す。
public enum DownloadNaming {
    /// dir 内で suggested が衝突していれば "name (1).ext", "name (2).ext" … を返す。
    /// exists は衝突判定（テスト可能なように注入する）。
    public static func uniqueDestination(in dir: URL, suggested: String, exists: (URL) -> Bool) -> URL {
        // suggestedFilename はページ由来のためパス区切りを含む可能性がある。
        // lastPathComponent でディレクトリ脱出を防ぎ、"." / ".." / "/" は拒否する。
        var raw = (suggested as NSString).lastPathComponent
        if raw.isEmpty || raw == "." || raw == ".." || raw == "/" {
            raw = "download"
        }
        let name = raw
        var base = name
        var ext = ""
        if let dot = name.lastIndex(of: "."), dot != name.startIndex, dot != name.index(before: name.endIndex) {
            base = String(name[name.startIndex..<dot])
            ext = String(name[name.index(after: dot)...])
        }
        func candidate(_ stem: String) -> URL {
            if ext.isEmpty { return dir.appendingPathComponent(stem) }
            return dir.appendingPathComponent("\(stem).\(ext)")
        }
        var url = candidate(base)
        guard exists(url) else { return url }
        var n = 1
        while true {
            url = candidate("\(base) (\(n))")
            if !exists(url) { return url }
            n += 1
        }
    }
}
