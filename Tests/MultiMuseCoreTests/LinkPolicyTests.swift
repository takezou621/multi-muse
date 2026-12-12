import XCTest
@testable import MultiMuseCore

final class LinkPolicyTests: XCTestCase {
    func testNilOrBlankOpensPopup() {
        XCTAssertEqual(decideNewWindow(url: nil, hasPopupFeatures: false, openExternalLinksInBrowser: true), .inAppPopup)
        XCTAssertEqual(decideNewWindow(url: URL(string: "about:blank"), hasPopupFeatures: false, openExternalLinksInBrowser: true), .inAppPopup)
        XCTAssertEqual(decideNewWindow(url: URL(string: "about:blank#blocked"), hasPopupFeatures: false, openExternalLinksInBrowser: true), .inAppPopup)
        XCTAssertEqual(decideNewWindow(url: URL(string: "javascript:void(0)"), hasPopupFeatures: false, openExternalLinksInBrowser: true), .inAppPopup)
    }

    func testMuseHostsOpenPopup() {
        XCTAssertEqual(decideNewWindow(url: URL(string: "https://muse.ai/a/b"), hasPopupFeatures: false, openExternalLinksInBrowser: true), .inAppPopup)
        XCTAssertEqual(decideNewWindow(url: URL(string: "https://api.muse.ai/x"), hasPopupFeatures: false, openExternalLinksInBrowser: true), .inAppPopup)
    }

    func testAuthHostsOpenPopup() {
        for host in ["accounts.google.com", "appleid.apple.com", "github.com", "login.microsoftonline.com", "login.live.com", "www.facebook.com", "discord.com"] {
            XCTAssertEqual(decideNewWindow(url: URL(string: "https://\(host)/oauth"), hasPopupFeatures: false, openExternalLinksInBrowser: true), .inAppPopup, host)
        }
        XCTAssertEqual(decideNewWindow(url: URL(string: "https://accounts.google.co.jp/x"), hasPopupFeatures: false, openExternalLinksInBrowser: true), .externalBrowser)
    }

    func testPopupFeaturesForcePopup() {
        XCTAssertEqual(decideNewWindow(url: URL(string: "https://example.com/x"), hasPopupFeatures: true, openExternalLinksInBrowser: true), .inAppPopup)
    }

    func testExternalLinkRespectsSetting() {
        XCTAssertEqual(decideNewWindow(url: URL(string: "https://example.com/x"), hasPopupFeatures: false, openExternalLinksInBrowser: true), .externalBrowser)
        XCTAssertEqual(decideNewWindow(url: URL(string: "https://example.com/x"), hasPopupFeatures: false, openExternalLinksInBrowser: false), .inAppPopup)
    }

    func testHostPredicates() {
        XCTAssertTrue(isMuseHost("muse.ai"))
        XCTAssertTrue(isMuseHost("WWW.Muse.AI"))
        XCTAssertTrue(isMuseHost("cdn.muse.ai"))
        XCTAssertFalse(isMuseHost("muse.ai.evil.com"))
        XCTAssertFalse(isMuseHost("notmuse.ai"))
        XCTAssertTrue(isAuthHost("github.com"))
        XCTAssertTrue(isAuthHost("accounts.google.com"))
        XCTAssertFalse(isAuthHost("evil.com"))
    }

    /// 遷移途中の about:blank やホストのない URL は恒久拒否ではなく判定不能（再試行対象）。
    func testClassifyMusePage() {
        XCTAssertEqual(classifyMusePage(href: "https://muse.ai/chat"), .muse)
        XCTAssertEqual(classifyMusePage(href: "https://accounts.google.com/o/oauth2"), .notMuse)
        XCTAssertEqual(classifyMusePage(href: "about:blank"), .unknown)
        XCTAssertEqual(classifyMusePage(href: "ABOUT:blank"), .unknown)
        XCTAssertEqual(classifyMusePage(href: ""), .unknown)
        XCTAssertEqual(classifyMusePage(href: nil), .unknown)
    }
}
