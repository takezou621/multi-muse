import XCTest
import Foundation
@testable import MultiMuseCore

final class DownloadNamingTests: XCTestCase {
    private func makeDir() -> URL {
        FileManager.default.temporaryDirectory
            .appendingPathComponent("mm-naming-\(UUID().uuidString)", isDirectory: true)
    }

    func testNoConflict() {
        let dir = makeDir()
        var existing: Set<String> = []
        let url = DownloadNaming.uniqueDestination(in: dir, suggested: "report.pdf") { existing.contains($0.lastPathComponent) }
        XCTAssertEqual(url.lastPathComponent, "report.pdf")
    }

    func testSingleConflict() {
        let dir = makeDir()
        var existing: Set<String> = ["report.pdf"]
        let url = DownloadNaming.uniqueDestination(in: dir, suggested: "report.pdf") { existing.contains($0.lastPathComponent) }
        XCTAssertEqual(url.lastPathComponent, "report (1).pdf")
    }

    func testMultipleConflicts() {
        let dir = makeDir()
        var existing: Set<String> = ["report.pdf", "report (1).pdf", "report (2).pdf"]
        let url = DownloadNaming.uniqueDestination(in: dir, suggested: "report.pdf") { existing.contains($0.lastPathComponent) }
        XCTAssertEqual(url.lastPathComponent, "report (3).pdf")
    }

    func testNoExtension() {
        let dir = makeDir()
        var existing: Set<String> = ["archive"]
        let url = DownloadNaming.uniqueDestination(in: dir, suggested: "archive") { existing.contains($0.lastPathComponent) }
        XCTAssertEqual(url.lastPathComponent, "archive (1)")
    }

    func testDotfileAndEmpty() {
        let dir = makeDir()
        var existing: Set<String> = [".hidden"]
        let url = DownloadNaming.uniqueDestination(in: dir, suggested: ".hidden") { existing.contains($0.lastPathComponent) }
        XCTAssertEqual(url.lastPathComponent, ".hidden (1)", "先頭ドットは拡張子として扱わない")
        let url2 = DownloadNaming.uniqueDestination(in: dir, suggested: "") { _ in false }
        XCTAssertEqual(url2.lastPathComponent, "download")
    }

    func testDestinationInsideDirectory() {
        let dir = makeDir()
        let url = DownloadNaming.uniqueDestination(in: dir, suggested: "a.txt") { _ in false }
        XCTAssertTrue(url.path.hasPrefix(dir.path))
        XCTAssertTrue(url.path.hasSuffix("a.txt"))
    }

    func testPathSeparatorsStripped() {
        let dir = makeDir()
        let url = DownloadNaming.uniqueDestination(in: dir, suggested: "evil/dir/report.pdf") { _ in false }
        XCTAssertEqual(url.lastPathComponent, "report.pdf")
        XCTAssertTrue(url.path.hasPrefix(dir.path), "suggestedFilename にパス区切りがあっても dir 外へ出ない")
        let absolute = DownloadNaming.uniqueDestination(in: dir, suggested: "/etc/passwd") { _ in false }
        XCTAssertEqual(absolute.lastPathComponent, "passwd")
        XCTAssertTrue(absolute.path.hasPrefix(dir.path))
    }

    func testDotAndDotDotRejected() {
        let dir = makeDir()
        XCTAssertEqual(DownloadNaming.uniqueDestination(in: dir, suggested: ".") { _ in false }.lastPathComponent,
                       "download", "\".\" はそのまま宛先にしない")
        XCTAssertEqual(DownloadNaming.uniqueDestination(in: dir, suggested: "..") { _ in false }.lastPathComponent,
                       "download", "\"..\" はそのまま宛先にしない")
        XCTAssertEqual(DownloadNaming.uniqueDestination(in: dir, suggested: "../..") { _ in false }.lastPathComponent,
                       "download")
        XCTAssertEqual(DownloadNaming.uniqueDestination(in: dir, suggested: "/") { _ in false }.lastPathComponent,
                       "download")
        XCTAssertEqual(DownloadNaming.uniqueDestination(in: dir, suggested: "foo/") { _ in false }.lastPathComponent,
                       "foo", "末尾スラッシュは lastPathComponent で落ちる")
    }
}
