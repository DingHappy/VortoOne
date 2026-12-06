import XCTest
@testable import MobileCore

/// 抽查生成的变量与 Desktop 0.3.x（tokens.css / design/tokens.json）同值；完整一致性由 tests/unit/test_design_tokens.py 检查。
final class DesignTokensTests: XCTestCase {
    func testSharedColorsMatchDesktop03xValues() {
        // --bg: #fbfbfa / #0f0f0e
        XCTAssertEqual(VCColor.bg.light, RGBA(0.9843, 0.9843, 0.9804, 1))
        XCTAssertEqual(VCColor.bg.dark, RGBA(0.0588, 0.0588, 0.0549, 1))
        // --agent: #0063d1 / #5aa8ff
        XCTAssertEqual(VCColor.accent.light, RGBA(0, 0.3882, 0.8196, 1))
        XCTAssertEqual(VCColor.accent.dark, RGBA(0.3529, 0.6588, 1, 1))
        // 状态色与品牌色浅深主题区分清晰
        for color in [VCColor.waitText, VCColor.waitBg, VCColor.doneText, VCColor.dangerText,
                      VCColor.unknownText, VCColor.slimeCoral, VCColor.skyTop] {
            XCTAssertNotEqual(color.light, color.dark)
        }
        // 纸面保持亮底
        XCTAssertEqual(VCColor.paper.light, VCColor.paper.dark)
        XCTAssertEqual(VCColor.backdrop.dark.alpha, 0.56)
    }

    func testScalesFollowTheDesignSystemRules() {
        XCTAssertEqual(VCRadius.control, 12)
        XCTAssertEqual(VCRadius.card, 16)
        XCTAssertEqual(VCRadius.input, 24)
        XCTAssertEqual(VCFontSize.chat, 15)
        XCTAssertEqual(VCFontSize.caption, 12)
        for space in [VCSpace.space1, VCSpace.space2, VCSpace.space3, VCSpace.space4, VCSpace.space6, VCSpace.space10] {
            XCTAssertEqual(space.truncatingRemainder(dividingBy: 4), 0)
        }
    }
}
