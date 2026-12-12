import XCTest
@testable import MultiMuseCore

final class ResponseExtractorTests: XCTestCase {
    func testParseSuccessNormalizesText() throws {
        let json = """
        {"ok":true,"text":"回答です。\\n\\n\\n\\n続き。","selector":"[data-role=assistant]","reason":null}
        """
        let r = ResponseExtractor.parse(json)
        XCTAssertTrue(r.ok)
        XCTAssertEqual(r.text, "回答です。\n\n\n続き。")
        XCTAssertEqual(r.selector, "[data-role=assistant]")
    }

    func testParseFailureKeepsReason() throws {
        let r = ResponseExtractor.parse("""
        {"ok":false,"text":null,"selector":null,"reason":"no-candidate"}
        """)
        XCTAssertFalse(r.ok)
        XCTAssertEqual(r.reason, "no-candidate")
        XCTAssertNil(r.text)
    }

    func testParseGarbageFails() {
        XCTAssertFalse(ResponseExtractor.parse("!!!").ok)
    }

    func testParseEmptyTextIsFailure() throws {
        let r = ResponseExtractor.parse("""
        {"ok":true,"text":"  \\n ","selector":"p"}
        """)
        XCTAssertFalse(r.ok, "空テキストは成功とみなさない")
        XCTAssertEqual(r.reason, "empty-text")
    }

    func testQuotedRelayFormat() {
        let date = Date(timeIntervalSince1970: 1_762_000_000)
        let out = ResponseExtractor.quotedRelay(text: "1 行目\n2 行目", sourceLabel: "1号", at: date)
        XCTAssertTrue(out.contains("【転送】1号 の回答"))
        XCTAssertTrue(out.contains("> 1 行目"))
        XCTAssertTrue(out.contains("> 2 行目"))
        XCTAssertTrue(out.hasSuffix("（以上、1号 から転送）"))
    }

    func testQuotedRelayEmptyLines() {
        let out = ResponseExtractor.quotedRelay(text: "a\n\nb", sourceLabel: "2号", at: Date())
        XCTAssertTrue(out.contains("> a\n>\n> b"))
    }
}
