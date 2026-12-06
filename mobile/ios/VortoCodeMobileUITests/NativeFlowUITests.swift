import XCTest

final class NativeFlowUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    @MainActor
    func testMobileV2EndToEndFlowAgainstFixture() async throws {
        guard let origin = ProcessInfo.processInfo.environment["VORTO_V2_FIXTURE_ORIGIN"],
              let email = ProcessInfo.processInfo.environment["VORTO_V2_FIXTURE_EMAIL"],
              let password = ProcessInfo.processInfo.environment["VORTO_V2_FIXTURE_PASSWORD"] else {
            throw XCTSkip("Requires isolated Mobile v2 loopback fixture")
        }

        let app = XCUIApplication()
        app.launchEnvironment["VORTO_V2_CLEAN_START"] = "1"
        app.launchArguments = ["-AppleLanguages", "(zh-Hans)", "-AppleLocale", "zh_CN"]
        app.launch()

        let selfHost = app.buttons["auth.selfHostButton"]
        XCTAssertTrue(selfHost.waitForExistence(timeout: 10))
        selfHost.tap()

        let originField = app.textFields["selfhost.originField"]
        XCTAssertTrue(originField.waitForExistence(timeout: 5))
        originField.tap()
        originField.press(forDuration: 1.0)
        if app.menuItems["Select All"].exists { app.menuItems["Select All"].tap() }
        else if app.menuItems["全选"].exists { app.menuItems["全选"].tap() }
        originField.typeText(origin)

        let emailField = app.textFields["selfhost.emailField"]
        emailField.tap()
        emailField.typeText(email)

        let passField = app.secureTextFields["selfhost.passwordField"]
        passField.tap()
        passField.typeText(password)

        app.buttons["selfhost.connectButton"].tap()

        // Verify 3-Tab V2 Shell appears
        XCTAssertTrue(app.buttons["messages.workspaceSwitcher"].waitForExistence(timeout: 15))
        XCTAssertTrue(app.tabBars.buttons["消息"].exists)
        XCTAssertTrue(app.tabBars.buttons["动态"].exists)
        XCTAssertTrue(app.tabBars.buttons["我的"].exists)

        // Switch through all 3 tabs
        app.tabBars.buttons["动态"].tap()
        XCTAssertTrue(app.navigationBars["动态"].waitForExistence(timeout: 5))

        app.tabBars.buttons["我的"].tap()
        XCTAssertTrue(app.navigationBars["我的"].waitForExistence(timeout: 5))

        // Sign out cleanly
        let signOut = app.buttons["me.signOutButton"]
        if signOut.waitForExistence(timeout: 5) {
            signOut.tap()
            let confirm = app.buttons["确认退出"]
            if confirm.waitForExistence(timeout: 3) { confirm.tap() }
            XCTAssertTrue(app.textFields["auth.emailField"].waitForExistence(timeout: 10))
        }
    }
}
