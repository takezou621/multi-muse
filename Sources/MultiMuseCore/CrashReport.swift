import Foundation

/// 異常レポートの純粋ロジック（Omarchy 版 core/crash_report.py と同じ構造）。
///
/// Web プロセス終了・未捕捉例外・クラッシュループ停止を GitHub Issue として
/// 自動報告するための、レポート構造・Markdown/JSON 生成・ホスト名抽出・
/// ファイル名生成・保持削除の選定・送信抑制の判定をまとめる。
/// 保存と送信の実処理は MultiMuse ターゲットの CrashReporter が担う。
///
/// プライバシー（重要）:
/// - URL はホスト名だけ残す（トークン・パス・クエリは出さない）。本文中の URL も
///   sanitize() で scheme://host に短縮する
/// - Bearer / token / cookie / password 系の値はマスクする
/// - ホームディレクトリの絶対パス（境界付き・/System/Volumes/Data 経由含む）は
///   ~ に置換し、ユーザー名も置換する
/// - 未捕捉例外は NSException.reason を含めず、name と callStackSymbols だけを
///   実処理側（CrashReporter）が渡す
public enum CrashReportConstants {
    public static let issueRepo = "takezou621/multi-muse"
    public static let platformMacOS = "macOS"

    public static let kindWebProcess = "web-process-terminated"
    public static let kindUncaught = "uncaught-exception"
    public static let kindCrashLoop = "crash-loop-stopped"

    /// ローカル保存: 直近 20 ペア（.md と .json）だけ残して削除
    public static let keepReports = 20
    public static let reportDirName = "crash-reports"
    public static let stateFileName = "send-state.json"

    /// 同一異常（kind + ペイン）は 10 分以内に再送しない
    public static let suppressWindowSeconds: Double = 600

    /// 長さ上限（トレースバック・本文全体）
    public static let maxTracebackChars = 4000
    public static let maxBodyChars = 20000
}

/// 1 件の異常レポート。Markdown / JSON はこの構造から作る。
/// JSON キーは Omarchy 版（snake_case）と揃える。
public struct CrashReport: Codable, Equatable {
    public var kind: String              // CrashReportConstants.kind* のいずれか
    public var occurredAt: String        // ISO8601
    public var appVersion: String
    public var platform: String
    public var osVersion: String
    public var engineVersion: String
    public var pane: Int?                // ペイン番号 1..4（例外などは nil）
    public var reason: String?           // 終了理由コード / 例外種別
    public var urlHost: String?
    public var restarts: Int?            // 自動再読込の累計（クラッシュループ時）
    public var mediaDisabledReason: String?
    public var traceback: String?        // サニタイズ・切り詰め済み

    enum CodingKeys: String, CodingKey {
        case kind
        case occurredAt = "occurred_at"
        case appVersion = "app_version"
        case platform
        case osVersion = "os_version"
        case engineVersion = "engine_version"
        case pane
        case reason
        case urlHost = "url_host"
        case restarts
        case mediaDisabledReason = "media_disabled_reason"
        case traceback
    }

    public init(kind: String, occurredAt: String, appVersion: String,
                platform: String, osVersion: String, engineVersion: String,
                pane: Int? = nil, reason: String? = nil, urlHost: String? = nil,
                restarts: Int? = nil, mediaDisabledReason: String? = nil,
                traceback: String? = nil) {
        self.kind = kind
        self.occurredAt = occurredAt
        self.appVersion = appVersion
        self.platform = platform
        self.osVersion = osVersion
        self.engineVersion = engineVersion
        self.pane = pane
        self.reason = reason
        self.urlHost = urlHost
        self.restarts = restarts
        self.mediaDisabledReason = mediaDisabledReason
        self.traceback = traceback
    }
}

public enum CrashReportBuilder {
    /// URL（クエリ・パス・トークンごと捨てる）と資格情報系の値をマスクするパターン
    private static let urlRegex = try! NSRegularExpression(
        pattern: "(?i)\\bhttps?://[^\\s\\\"'<>(){}\\[\\],;]+")
    private static let secretKVRegex = try! NSRegularExpression(
        pattern: "(?i)(?<![A-Za-z0-9])"
               + "(bearer|set-cookie|authorization|api[_-]?key|password|passwd|secret|token|cookie)"
               + "([\\\"']?\\s*[=:]\\s*)"
               + "(\\\"[^\\\"]*\\\"|'[^']*'|[^\\s,;)\\]}]+)")
    private static let bearerTokenRegex = try! NSRegularExpression(
        pattern: "(?i)\\b(bearer)(\\s+)([A-Za-z0-9._~+/\\-]+=*)")
    private static let fenceLineRegex = try! NSRegularExpression(
        pattern: "^`{3,}", options: [.anchorsMatchLines])

    /// URL からホスト名だけを取り出す。トークン・ポート・パスは捨てる。
    /// 認証トークンの入った URL を渡してもホスト名しか出ないことをテストで担保する。
    public static func hostOnly(url: String) -> String? {
        guard let parsed = URL(string: url),
              let scheme = parsed.scheme?.lowercased(),
              scheme == "http" || scheme == "https",
              let host = parsed.host, !host.isEmpty else { return nil }
        return host.lowercased()
    }

    /// テキスト中のホームディレクトリの絶対パスを ~ に置換する（境界付き）。
    /// /home/user が /home/user2 の一部として誤置換されない。macOS の
    /// データボリューム経由のパス（/System/Volumes/Data + ホーム）も置換する。
    public static func replaceHome(_ text: String, home: String) -> String {
        guard !text.isEmpty, !home.isEmpty, home != "~" else { return text }
        let variants = Set([home, "/System/Volumes/Data" + home])
        var result = text
        for variant in variants.sorted(by: { $0.count > $1.count }) {
            guard let regex = try? NSRegularExpression(
                pattern: "(?<![A-Za-z0-9_-])"
                       + NSRegularExpression.escapedPattern(for: variant)
                       + "(?![A-Za-z0-9_-])") else { continue }
            result = regex.stringByReplacingMatches(
                in: result, range: NSRange(result.startIndex..., in: result),
                withTemplate: "~")
        }
        return result
    }

    /// テキスト中のユーザー名を [user] に置換する（境界付き）。
    /// user/root という一般的な語は置換しない（本文を壊さないため）。
    /// 後方境界は前方と対称に (?![A-Za-z0-9_])。. や - を許すと
    /// kawai.local（ホスト名）や kawai-laptop が置換されず残る。
    public static func replaceUsername(_ text: String, user: String) -> String {
        guard !text.isEmpty, !user.isEmpty,
              user.lowercased() != "user", user.lowercased() != "root" else {
            return text
        }
        guard let regex = try? NSRegularExpression(
            pattern: "(?<![A-Za-z0-9_])"
                   + NSRegularExpression.escapedPattern(for: user)
                   + "(?![A-Za-z0-9_])") else { return text }
        return regex.stringByReplacingMatches(
            in: text, range: NSRange(text.startIndex..., in: text), withTemplate: "[user]")
    }

    /// NSRegularExpression のマッチをクロージャで置換する補助。
    private static func replacing(_ text: String, regex: NSRegularExpression,
                                  template: (String) -> String) -> String {
        let ns = text as NSString
        let matches = regex.matches(in: text, range: NSRange(location: 0, length: ns.length))
        var result = ""
        var cursor = 0
        for match in matches {
            if match.range.location > cursor {
                result += ns.substring(with: NSRange(location: cursor,
                                                     length: match.range.location - cursor))
            }
            result += template(ns.substring(with: match.range))
            cursor = match.range.location + match.range.length
        }
        if cursor < ns.length {
            result += ns.substring(from: cursor)
        }
        return result
    }

    /// 本文テキストの共通サニタイザ（Omarchy 版 sanitize_text と同じ処理）。
    /// - URL を scheme://host に短縮する（クエリのトークン等を出さない）
    /// - Bearer / token / cookie / password 系の値を [MASKED] にする
    /// - ホームパスとユーザー名を置換する
    public static func sanitize(_ text: String, home: String,
                                user: String = NSUserName()) -> String {
        guard !text.isEmpty else { return "" }
        var result = replacing(text, regex: urlRegex) { url in
            if let host = hostOnly(url: url) {
                let scheme = url.split(separator: ":", maxSplits: 1).first
                    .map { $0.lowercased() } ?? "http"
                return "\(scheme)://\(host)"
            }
            return "[URL]"
        }
        result = bearerTokenRegex.stringByReplacingMatches(
            in: result, range: NSRange(result.startIndex..., in: result),
            withTemplate: "$1$2[MASKED]")
        result = secretKVRegex.stringByReplacingMatches(
            in: result, range: NSRange(result.startIndex..., in: result),
            withTemplate: "$1$2[MASKED]")
        result = replaceHome(result, home: home)
        result = replaceUsername(result, user: user)
        return result
    }

    /// 長さ上限で切り詰める（切り詰めた旨を末尾に残す）。
    public static func clipped(_ text: String, limit: Int) -> String {
        guard text.count > limit else { return text }
        return String(text.prefix(limit)) + "\n…（切り詰めました）"
    }

    /// 本文を包むコードフェンス。本文に含まれる最長のバッククォート連続より
    /// 1 文字長くする（トレースバックに ``` が混ざってもコードブロックを壊さない）。
    public static func fence(for texts: [String]) -> String {
        var longest = 0
        for text in texts {
            var run = 0
            for ch in text {
                if ch == "`" {
                    run += 1
                    longest = max(longest, run)
                } else {
                    run = 0
                }
            }
        }
        return String(repeating: "`", count: max(3, longest + 1))
    }

    /// 本文を切り詰める。コードブロックの途中で切れた場合は閉じフェンスを補う
    /// （JSON ブロックの途中で切っても閉じフェンスが欠けないようにする）。
    /// 開閉判定は CommonMark の規則（開いているフェンスと同じ長さ以上の
    /// 行頭フェンス行でのみ閉じる）に従う。マッチ数の偶奇だけでは、本文中に
    /// より短い行頭フェンスが混ざったときに閉じ位置が逆転する。
    public static func clipMarkdown(_ text: String, limit: Int) -> String {
        guard text.count > limit else { return text }
        var cut = String(text.prefix(limit))
        let ns = cut as NSString
        let matches = fenceLineRegex.matches(
            in: cut, range: NSRange(location: 0, length: ns.length))
        var openLen: Int?
        for match in matches {
            let line = ns.substring(with: match.range)
            let run = line.prefix(while: { $0 == "`" }).count
            if openLen == nil {
                openLen = run
            } else if run >= openLen! {
                openLen = nil
            }
        }
        if let openLen {
            // コードブロックの途中で切れている: 開いているフェンスと同じ長さで閉じる
            cut += "\n…（切り詰めました）\n" + String(repeating: "`", count: openLen)
        } else {
            cut += "\n…（切り詰めました）"
        }
        return cut
    }

    /// 生の入力からレポートを作る（サニタイズはここで完結させる）。
    /// URL はホスト名だけ。トレースバック・理由・メディア無効化の理由は
    /// 共通サニタイザ（URL 短縮・資格情報マスク・ホーム/ユーザー名置換）を
    /// 通してから切り詰めて持つ。
    public static func build(kind: String, occurredAt: Date, appVersion: String,
                             platform: String, osVersion: String,
                             engineVersion: String,
                             pane: Int? = nil, reason: String? = nil,
                             url: String? = nil, restarts: Int? = nil,
                             mediaDisabledReason: String? = nil,
                             traceback: String? = nil,
                             home: String = NSHomeDirectory(),
                             user: String = NSUserName()) -> CrashReport {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        let sanitizedReason: String? = reason.map {
            clipped(sanitize($0, home: home, user: user), limit: 200)
        }
        let tb = traceback.map {
            clipped(sanitize($0, home: home, user: user),
                    limit: CrashReportConstants.maxTracebackChars)
        }
        return CrashReport(
            kind: kind,
            occurredAt: formatter.string(from: occurredAt),
            appVersion: appVersion,
            platform: platform,
            osVersion: osVersion,
            engineVersion: engineVersion,
            pane: pane,
            reason: (sanitizedReason?.isEmpty == false) ? sanitizedReason : nil,
            urlHost: url.flatMap { hostOnly(url: $0) },
            restarts: restarts,
            mediaDisabledReason: mediaDisabledReason.map {
                clipped(sanitize($0, home: home, user: user), limit: 200)
            },
            traceback: tb)
    }
}

extension CrashReport {
    /// JSON 文字列（ローカルの .json と Markdown 併記に使う）。
    public func jsonText() -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        guard let data = try? encoder.encode(self) else { return "{}" }
        return String(data: data, encoding: .utf8) ?? "{}"
    }

    /// Issue 本文（.md）。JSON を併記する。機密（トークン・絶対パス）を含めない。
    /// フェンスは本文に含まれるバッククォート連続より長くする（トレースバックに
    /// ``` が混ざってもコードブロックを壊さない）。切り詰めはコードブロックが
    /// 閉じた形で終わるように行う（clipMarkdown）。
    public func markdown() -> String {
        let jsonBody = jsonText()
        let tbFence = CrashReportBuilder.fence(for: [traceback ?? ""])
        let jsonFence = CrashReportBuilder.fence(for: [jsonBody])
        var lines = [
            "- 発生日時: \(occurredAt)",
            "- アプリバージョン: \(appVersion)",
            "- プラットフォーム: \(platform)",
            "- OS: \(osVersion.isEmpty ? "（不明）" : osVersion)",
            "- エンジン: \(engineVersion.isEmpty ? "（不明）" : engineVersion)",
        ]
        if let pane { lines.append("- ペイン: \(pane)") }
        if let reason, !reason.isEmpty { lines.append("- 終了理由 / 例外: \(reason)") }
        if let urlHost, !urlHost.isEmpty {
            lines.append("- URL（ホスト名のみ）: \(urlHost)")
        }
        if let restarts { lines.append("- 自動再読込の累計: \(restarts)") }
        if let mediaDisabledReason, !mediaDisabledReason.isEmpty {
            lines.append("- メディア無効化の理由: \(mediaDisabledReason)")
        }
        if let traceback, !traceback.isEmpty {
            lines.append("")
            lines.append(tbFence)
            lines.append(traceback)
            lines.append(tbFence)
        }
        lines.append("")
        lines.append("\(jsonFence)json")
        lines.append(jsonBody)
        lines.append(jsonFence)
        return CrashReportBuilder.clipMarkdown(lines.joined(separator: "\n"),
                                               limit: CrashReportConstants.maxBodyChars)
    }

    /// Issue タイトル。内部呼称（1号 等）は入れず、ペイン番号だけを出す。
    /// 例: [crash-report] macOS pane1 web-process-terminated (terminated)
    public func issueTitle() -> String {
        let reason = (reason?.isEmpty == false) ? reason! : "unknown"
        let panePart = pane.map { " pane\($0)" } ?? ""
        return "[crash-report] \(platform)\(panePart) \(kind) (\(reason))"
    }

    /// 保存ファイル名（拡張子なし）。時刻降順ソート可能な形式。
    /// UTC で整形する（ローカルタイムゾーンの DST 戻しで並びが逆転しないように。
    /// prune の名前順 = 時刻順の前提）。
    public func fileNameStem() -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        var stamp = "unknown"
        if let date = formatter.date(from: occurredAt) {
            let f = DateFormatter()
            f.dateFormat = "yyyyMMdd-HHmmss-SSS"
            f.locale = Locale(identifier: "en_US_POSIX")
            f.timeZone = TimeZone(secondsFromGMT: 0)
            stamp = f.string(from: date)
        }
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyz"
                                   + "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
        let kindToken = kind.map { $0.unicodeScalars.contains(where: { allowed.contains($0) })
            ? String($0) : "-" }.joined()
        let sanitized = kindToken.trimmingCharacters(in: CharacterSet(charactersIn: "-"))
        let kindPart = sanitized.isEmpty ? "report" : sanitized
        let panePart = pane.map { "pane\($0)" } ?? "pane0"
        return "crash-\(stamp)-\(kindPart)-\(panePart)"
    }
}

public enum CrashReportStore {
    /// 保存済みレポート（stem = 拡張子なし名）から削除対象を選定する。
    /// ファイル名は crash-<時刻>-… なので名前順 = 時刻順。新しい方から keep 件を
    /// 残し、それ以外（古いもの）を削除対象として返す。.md / .json のペアは
    /// 呼び出し側が同じ stem で両方消す。
    public static func pruneTargets(stems: [String],
                                    keep: Int = CrashReportConstants.keepReports) -> [String] {
        let ordered = Array(Set(stems)).sorted(by: >)
        guard ordered.count > keep else { return [] }
        return Array(ordered[keep...])
    }

    /// 送信抑制のキー（kind + ペイン単位）。
    public static func suppressionKey(kind: String, pane: Int?) -> String {
        "\(kind):pane\(pane ?? 0)"
    }

    /// 同一異常（kind + ペイン）は windowSeconds 内で 1 回だけ送る。
    /// 最終送信時刻は crash-reports 配下の状態ファイルに永続化されるため、
    /// 起動直後クラッシュの連投も防げる（読み書きは CrashReporter 側）。
    public static func shouldSend(lastSent: [String: Double], kind: String,
                                  pane: Int?, now: Double,
                                  windowSeconds: Double = CrashReportConstants.suppressWindowSeconds) -> Bool {
        guard let last = lastSent[suppressionKey(kind: kind, pane: pane)] else {
            return true
        }
        return (now - last) >= windowSeconds
    }

    /// 送信したことを記録する（状態ファイルへの書き出しは CrashReporter 側）。
    public static func markSent(lastSent: inout [String: Double], kind: String,
                                pane: Int?, now: Double) {
        lastSent[suppressionKey(kind: kind, pane: pane)] = now
    }
}
