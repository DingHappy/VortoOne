import XCTest

final class EntryUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    func testSereneAuthEmailStepAndSelfHostSheet() {
        let app = XCUIApplication()
        app.launchEnvironment["VORTO_V2_CLEAN_START"] = "1"
        app.launchArguments = ["-AppleLanguages", "(zh-Hans)", "-AppleLocale", "zh_CN"]
        app.launch()

        let emailField = app.textFields["auth.emailField"]
        XCTAssertTrue(emailField.waitForExistence(timeout: 8))
        XCTAssertTrue(app.buttons["auth.platformOAuthButton"].exists)
        let continueButton = app.buttons["auth.continueButton"]
        XCTAssertFalse(continueButton.isEnabled)

        emailField.tap()
        emailField.typeText("alice@vorto.example")
        XCTAssertTrue(continueButton.isEnabled)
        continueButton.tap()

        XCTAssertTrue(app.secureTextFields["auth.passwordField"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["auth.signInSubmitButton"].exists)

        // Open whisper-quiet self-host escape hatch
        let selfHost = app.buttons["auth.selfHostButton"]
        XCTAssertTrue(selfHost.waitForExistence(timeout: 5))
        selfHost.tap()

        XCTAssertTrue(app.textFields["selfhost.originField"].waitForExistence(timeout: 5))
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
        XCTAssertTrue(app.textFields["auth.emailField"].waitForExistence(timeout: 5))
    }
}
