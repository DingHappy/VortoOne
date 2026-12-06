import XCTest

final class EntryUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    func testUnifiedAuthEntryAndSelfHostSheet() {
        let app = XCUIApplication()
        app.launchEnvironment["VORTO_V2_CLEAN_START"] = "1"
        app.launchArguments = ["-AppleLanguages", "(zh-Hans)", "-AppleLocale", "zh_CN"]
        app.launch()

        let platformBtn = app.buttons["auth.platformOAuthButton"]
        XCTAssertTrue(platformBtn.waitForExistence(timeout: 8))
        XCTAssertTrue(platformBtn.isEnabled)
        XCTAssertTrue(app.buttons["auth.scanInviteButton"].exists)

        // Open whisper-quiet self-host escape hatch and verify email/password form lives there
        let selfHost = app.buttons["auth.selfHostButton"]
        XCTAssertTrue(selfHost.waitForExistence(timeout: 5))
        selfHost.tap()

        XCTAssertTrue(app.textFields["selfhost.originField"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.textFields["selfhost.emailField"].exists)
        XCTAssertTrue(app.secureTextFields["selfhost.passwordField"].exists)
        XCTAssertTrue(app.buttons["selfhost.connectButton"].exists)
        app.buttons["取消"].tap()
    }

    func testInviteScanSheetOpensCleanly() {
        let app = XCUIApplication()
        app.launchEnvironment["VORTO_V2_CLEAN_START"] = "1"
        app.launchArguments = ["-AppleLanguages", "(zh-Hans)", "-AppleLocale", "zh_CN"]
        app.launch()

        let scanBtn = app.buttons["auth.scanInviteButton"]
        XCTAssertTrue(scanBtn.waitForExistence(timeout: 8))
        scanBtn.tap()

        XCTAssertTrue(app.navigationBars["扫码加入空间"].waitForExistence(timeout: 5))
        app.buttons["关闭"].tap()
        XCTAssertTrue(app.buttons["auth.platformOAuthButton"].waitForExistence(timeout: 5))
    }
}
