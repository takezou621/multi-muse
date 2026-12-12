import XCTest
@testable import MultiMuseCore

final class PaneConfigTests: XCTestCase {
    func testFourPanesWithDistinctStores() {
        XCTAssertEqual(PaneConfig.all.count, 4)
        let ids = PaneConfig.all.map { $0.dataStoreID }
        XCTAssertEqual(Set(ids).count, 4, "UUID は 4 ペインで互いに異なること")
    }

    func testAccountsAndLabels() {
        let expected: [(String, String)] = [
            ("1号", "kawai@muse.ai"),
            ("2号", "xaxa@muse.ai"),
            ("3号", "takezou@muse.ai"),
            ("4号", "4go@muse.ai"),
        ]
        for (i, cfg) in PaneConfig.all.enumerated() {
            XCTAssertEqual(cfg.label, expected[i].0)
            XCTAssertEqual(cfg.account, expected[i].1)
            XCTAssertEqual(cfg.id.rawValue, i + 1)
        }
    }

    func testHomeURLAndUserAgent() {
        XCTAssertEqual(PaneConfig.homeURL.absoluteString, "https://muse.ai")
        XCTAssertTrue(PaneConfig.safariAppName.contains("Safari/"))
    }

    func testPaneIDHelpers() {
        XCTAssertEqual(PaneID.allCases, [.p1, .p2, .p3, .p4])
        XCTAssertEqual(PaneID.p3.index, 2)
        XCTAssertEqual(PaneConfig.config(for: .p4).id, .p4)
    }
}
