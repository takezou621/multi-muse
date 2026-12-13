import AppKit
import MultiMuseCore

/// 異常レポートの保存と送信（macOS 版）。
///
/// - 保存: ~/Library/Application Support/MultiMuse/crash-reports/ へ .md と .json
///   （0600、直近 20 ペアを保持。ディレクトリは 0700 を試みる）
/// - 送信: gh CLI（`gh issue create --repo takezou621/multi-muse --title …
///   --body-file -`）で GitHub Issue を作る。本文は stdin で渡す（送信前に
///   後続の persist → prune が .md を消す競合を避ける。Python 版と同じ方式）。
///   非同期・タイムアウト 15 秒・リトライしない。トークンをアプリに埋め込まない。
/// - gh 不在・未認証・送信失敗はローカル保存のみでフォールバックし、例外を外へ出さない。
///   送信に失敗したら抑制の記録を元に戻す（次回の異常で再送できるようにする）。
/// - 無効化: MULTIMUSE_CRASH_REPORT=off で送信も保存もしない（ディレクトリも作らない）。
/// - gh の場所: MULTIMUSE_GH_BIN で上書き可（検証でモック gh を差し込むため）。
///   未指定時は PATH に加え /opt/homebrew/bin/gh /usr/local/bin/gh も探す。
/// - 送信抑制: 同一異常（kind + ペイン）は 10 分以内に再送しない。最終送信時刻は
///   crash-reports 配下の状態ファイルに永続化する（起動直後クラッシュの連投も防ぐ）。
final class CrashReporter {
    static let shared = CrashReporter()

    /// 通知（「異常を検知し自動で報告しました」等）。AppDelegate が CoordinationController.notify を渡す。
    var notifyHandler: ((String, String) -> Void)?

    private(set) var enabled: Bool
    /// init 時点で保存先がシンボリックリンクでなかったか（無効時は false）
    private let dirUsable: Bool
    private let dir: URL
    private let stateURL: URL
    private let appVersion: String
    private let queue = DispatchQueue(label: "com.multimuse.crashreport", qos: .utility)
    private let lock = NSLock()
    private var lastSent: [String: Double] = [:]

    private static let sendTimeoutSeconds: TimeInterval = 15
    private static let notifySent = "異常を検知し自動で報告しました"
    private static let notifyLocal = "異常を検知しローカルに保存しました"
    private static let notifyTitle = "multi-muse 異常レポート"

    private init() {
        let env = ProcessInfo.processInfo.environment
        enabled = (env["MULTIMUSE_CRASH_REPORT"] ?? "").trimmingCharacters(in: .whitespaces)
            .lowercased() != "off"
        let base = FileManager.default.urls(
            for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("MultiMuse", isDirectory: true)
            .appendingPathComponent(CrashReportConstants.reportDirName, isDirectory: true)
        var usable = false
        if enabled {
            // シンボリックリンクされた保存先は使わない（リンク先ディレクトリを
            // 0700 に chmod したり、リンク先の状態ファイルを読んだりしない）
            if (try? FileManager.default.destinationOfSymbolicLink(atPath: base.path)) == nil {
                usable = true
                // 無効化時はディレクトリも作らない（ドキュメントの「送信も保存もしない」と一致）
                try? FileManager.default.createDirectory(at: base, withIntermediateDirectories: true)
                try? FileManager.default.setAttributes([.posixPermissions: 0o700],
                                                       ofItemAtPath: base.path)
            }
        }
        dirUsable = usable
        dir = base
        stateURL = base.appendingPathComponent(CrashReportConstants.stateFileName)
        appVersion = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString")
            as? String ?? "dev"
        if enabled && dirUsable { lastSent = Self.loadState(at: stateURL) }
    }

    // MARK: - 公開 API

    /// Web コンテンツプロセス終了。初回だけ送り、以降は 10 分抑制。
    func reportWebProcessTerminated(pane: Int, reason: String,
                                    url: String?, restarts: Int?) {
        handle(kind: CrashReportConstants.kindWebProcess, pane: pane, reason: reason,
               url: url, restarts: restarts)
    }

    /// クラッシュループ上限到達。kind が別キーなので通常の抑制判定に従う。
    func reportCrashLoopStopped(pane: Int, url: String?, restarts: Int) {
        handle(kind: CrashReportConstants.kindCrashLoop, pane: pane,
               reason: "crash-loop-stopped", url: url, restarts: restarts)
    }

    /// 通知（UI 側から MainActor 上で呼ぶ。handler はそのまま同期的に呼ぶ）。
    func notify(_ title: String, _ body: String) {
        notifyHandler?(title, body)
    }

    // MARK: - 履歴パネル用の閲覧導線

    /// 保存済みレポート（.md、新しい順）の一覧。無効時・保存先がシンボリック
    /// リンクのときは空。
    func reportFiles() -> [URL] {
        guard enabled, dirUsable else { return [] }
        let contents = (try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? []
        return contents.filter { $0.hasSuffix(".md") }
            .map { dir.appendingPathComponent($0) }
            .sorted { $0.lastPathComponent > $1.lastPathComponent }
    }

    /// 最新のレポート本文（コピー用）。なければ nil。
    func latestReportText() -> String? {
        guard let newest = reportFiles().first else { return nil }
        return try? String(contentsOf: newest, encoding: .utf8)
    }

    /// crash-reports フォルダを Finder で開く。
    func openReportsFolder() {
        NSWorkspace.shared.open(dir)
    }

    // MARK: - 未捕捉例外（NSSetUncaughtExceptionHandler 連鎖）

    private static var previousExceptionHandler: (@convention(c) (NSException) -> Void)?
    private static var handlerInstalled = false

    /// 未捕捉例外ハンドラを足す。既存ハンドラは温存して連鎖させる（二重登録はしない）。
    static func installUncaughtExceptionHandler() {
        guard !handlerInstalled else { return }
        handlerInstalled = true
        previousExceptionHandler = NSGetUncaughtExceptionHandler()
        NSSetUncaughtExceptionHandler { exception in
            CrashReporter.shared.handleUncaught(exception)
            CrashReporter.previousExceptionHandler?(exception)
        }
    }

    /// 例外ハンドラ内で動く。アプリはこの後終了するため、保存と送信を同期的に（上限付きで）行う。
    /// NSException.reason はページ由来の文字列等を含みうるため本文に入れず、
    /// 例外名とスタックシンボルだけをレポートする。
    private func handleUncaught(_ exception: NSException) {
        let symbols = exception.callStackSymbols.joined(separator: "\n")
        let traceback = "name: \(exception.name.rawValue)\n\(symbols)"
        handle(kind: CrashReportConstants.kindUncaught, pane: nil,
               reason: exception.name.rawValue, url: nil, restarts: nil,
               traceback: traceback, synchronous: true)
    }

    // MARK: - 内部

    private func handle(kind: String, pane: Int?, reason: String?,
                        url: String?, restarts: Int?,
                        mediaDisabledReason: String? = nil,
                        traceback: String? = nil,
                        synchronous: Bool = false) {
        guard enabled else { return }
        let report = CrashReportBuilder.build(
            kind: kind, occurredAt: Date(), appVersion: appVersion,
            platform: CrashReportConstants.platformMacOS,
            osVersion: ProcessInfo.processInfo.operatingSystemVersionString,
            engineVersion: "WKWebView",
            pane: pane, reason: reason, url: url, restarts: restarts,
            mediaDisabledReason: mediaDisabledReason, traceback: traceback)
        let now = Date().timeIntervalSince1970
        var mdURL: URL?
        var prevSent: Double?
        var maySend = false
        lock.lock()
        // 保存と prune もロック内で直列化する（複数スレッドの同時書込を避ける）
        mdURL = persist(report)
        if mdURL != nil {
            maySend = CrashReportStore.shouldSend(
                lastSent: lastSent, kind: kind, pane: pane, now: now)
            if maySend {
                prevSent = lastSent[CrashReportStore.suppressionKey(kind: kind, pane: pane)]
                CrashReportStore.markSent(lastSent: &lastSent, kind: kind, pane: pane, now: now)
                saveStateLocked()
            }
        }
        lock.unlock()
        // 保存に失敗した（symlink 拒否・書込失敗）場合は送信も通知もしない
        // （保存できていないのに「ローカルに保存しました」と知らせない）
        guard mdURL != nil else { return }
        guard maySend else { return }
        if synchronous {
            // 例外ハンドラ内: この後プロセスが終了するため同期的に送る（タイムアウト付き・1 回だけ）
            finishSend(report: report, kind: kind, pane: pane,
                       attemptTime: now, prevSent: prevSent)
        } else {
            queue.async { [weak self] in
                guard let self else { return }
                self.finishSend(report: report, kind: kind, pane: pane,
                                attemptTime: now, prevSent: prevSent)
            }
        }
    }

    /// 送信して結果を処理する。失敗したら抑制の記録を元に戻す（次回の異常で再送できる
    /// ようにする）。ただし自分の送信試行で書いたタイムスタンプ（attemptTime）と
    /// 現在値が一致するときだけ戻す（並行する別送信の記録を壊さない）。
    private func finishSend(report: CrashReport, kind: String, pane: Int?,
                            attemptTime: Double, prevSent: Double?) {
        let sent = Self.sendGh(report: report)
        if !sent {
            lock.lock()
            let key = CrashReportStore.suppressionKey(kind: kind, pane: pane)
            if lastSent[key] == attemptTime {
                if let prev = prevSent {
                    lastSent[key] = prev
                } else {
                    lastSent.removeValue(forKey: key)
                }
                saveStateLocked()
            }
            lock.unlock()
        }
        notifyAsync(sent ? Self.notifySent : Self.notifyLocal)
    }

    /// gh issue create を 1 回だけ実行する（タイムアウト 15 秒・リトライしない）。
    /// 本文は stdin で渡す（送信前に後続の persist → prune が .md を消す競合を
    /// 避ける。Python 版と同じ方式）。
    /// 直接呼んでもよい（例外ハンドラ用）。queue.async からも呼ぶ。
    private static func sendGh(report: CrashReport) -> Bool {
        guard let gh = resolveGh() else { return false }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: gh)
        process.arguments = ["issue", "create", "--repo", CrashReportConstants.issueRepo,
                             "--title", report.issueTitle(),
                             "--body-file", "-"]
        let bodyPipe = Pipe()
        process.standardInput = bodyPipe
        // 出力は使わない。Pipe を割ると読まれないままバッファが満杯になり
        // gh がブロックするため、nullDevice を割り当てる。
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        // terminationHandler は run() の前に設定する（実行後に設定すると
        // 終了と設定が競合してハンドラが呼ばれず、セマフォ待機が止まる）
        let finished = DispatchSemaphore(value: 0)
        process.terminationHandler = { _ in finished.signal() }
        do {
            try process.run()
        } catch {
            try? bodyPipe.fileHandleForWriting.close()
            return false
        }
        // 本文はメモリ上で渡す。書込は別キューで行う: gh が即死した場合の
        // EPIPE で NSException にならないよう投げる API を使い、gh が読まずに
        // 詰まっても下のタイムアウト待機を迂回しない（終了で書込も失敗する）。
        let body = Data(report.markdown().utf8)
        DispatchQueue.global(qos: .utility).async {
            try? bodyPipe.fileHandleForWriting.write(contentsOf: body)
            try? bodyPipe.fileHandleForWriting.close()
        }
        if finished.wait(timeout: .now() + sendTimeoutSeconds) == .timedOut {
            // タイムアウト時だけ terminate → 終了待機 → それでも残るなら SIGKILL
            // （終了済み PID への誤 SIGKILL を避けるため isRunning を確認する）
            process.terminate()
            if finished.wait(timeout: .now() + 2) == .timedOut, process.isRunning {
                kill(process.processIdentifier, SIGKILL)
                _ = finished.wait(timeout: .now() + 1)
            }
            return false
        }
        return process.terminationStatus == 0
    }

    /// gh の場所。MULTIMUSE_GH_BIN で上書き（モック検証用）、なければ PATH + Homebrew の定型位置。
    private static func resolveGh() -> String? {
        let env = ProcessInfo.processInfo.environment
        if let override = env["MULTIMUSE_GH_BIN"] {
            let trimmed = override.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty { return trimmed }
        }
        var dirs = (env["PATH"] ?? "").split(separator: ":").map(String.init)
        dirs.append(contentsOf: ["/opt/homebrew/bin", "/usr/local/bin"])
        for dir in dirs {
            let candidate = (dir as NSString).appendingPathComponent("gh")
            if FileManager.default.isExecutableFile(atPath: candidate) {
                return candidate
            }
        }
        return nil
    }

    /// .md と .json を書き、古いものを削除する。書けた .md の URL を返す。
    /// ロック内で呼ぶ（複数スレッドの同時書込・prune 競合を避ける）。
    private func persist(_ report: CrashReport) -> URL? {
        // 保存先がシンボリックリンクなら書かない（リンク先ファイルの上書き防止）
        if (try? FileManager.default.destinationOfSymbolicLink(atPath: dir.path)) != nil {
            return nil
        }
        // 同一ミリ秒の衝突を避けるため短いランダムサフィックスを付ける
        // （サフィックスは末尾なので名前順 = 時刻順の prune の前提は壊れない）
        let suffix = String(format: "%04x", Int.random(in: 0..<65536))
        let stem = report.fileNameStem() + "-" + suffix
        let mdURL = dir.appendingPathComponent(stem + ".md")
        let jsonURL = dir.appendingPathComponent(stem + ".json")
        guard Self.writePrivate(report.markdown(), to: mdURL),
              Self.writePrivate(report.jsonText() + "\n", to: jsonURL) else {
            return nil
        }
        prune()
        return mdURL
    }

    /// 0600 で原子的に書く。O_CREAT | O_EXCL | O_NOFOLLOW で一時ファイルを作り、
    /// write → fsync → close → rename(2) で置き換える（書き途中の 0644 ファイルを
    /// 他プロセスに読まれず、書き先がシンボリックリンクでもリンク自体を差し替える
    /// だけでリンク先を書き換えない。umask の影響も受けない）。
    private static func writePrivate(_ text: String, to url: URL) -> Bool {
        let tmp = url.deletingLastPathComponent()
            .appendingPathComponent("." + url.lastPathComponent
                                    + "." + UUID().uuidString + ".tmp")
        let fd = open(tmp.path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        let data = Array(text.utf8)
        var written = 0
        while written < data.count {
            let n = data.withUnsafeBufferPointer { buffer -> Int in
                write(fd, buffer.baseAddress!.advanced(by: written), data.count - written)
            }
            if n <= 0 { break }
            written += n
        }
        if written < data.count || fsync(fd) != 0 {
            unlink(tmp.path)
            return false
        }
        if rename(tmp.path, url.path) != 0 {
            unlink(tmp.path)
            return false
        }
        return true
    }

    /// 直近 keepReports ペアだけ残す（.md の stem を基準に .md/.json を消す）。
    /// ロック内で呼ぶ。
    private func prune() {
        let contents = (try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? []
        let stems = Set(contents.filter { $0.hasSuffix(".md") }.map { String($0.dropLast(3)) })
        for target in CrashReportStore.pruneTargets(stems: Array(stems)) {
            try? FileManager.default.removeItem(at: dir.appendingPathComponent(target + ".md"))
            try? FileManager.default.removeItem(at: dir.appendingPathComponent(target + ".json"))
        }
    }

    private func saveStateLocked() {
        // lock 取得済みで呼ぶ。状態保存の失敗は無視する（次回の保存で上書きされる）。
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        guard let data = try? encoder.encode(["lastSent": lastSent]),
              let text = String(data: data, encoding: .utf8) else { return }
        _ = Self.writePrivate(text, to: stateURL)
    }

    private static func loadState(at url: URL) -> [String: Double] {
        guard let data = try? Data(contentsOf: url),
              let doc = try? JSONDecoder().decode([String: [String: Double]].self, from: data),
              let last = doc["lastSent"] else { return [:] }
        return last
    }

    /// バックグラウンドスレッドからも安全に呼べるよう、handler は main へ寄せて呼ぶ。
    private func notifyAsync(_ body: String) {
        guard let handler = notifyHandler else { return }
        let title = Self.notifyTitle
        if Thread.isMainThread {
            handler(title, body)
        } else {
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    handler(title, body)
                }
            }
        }
    }
}
