import XCTest

final class EntryUITests: XCTestCase {
    func testInvalidAddressIsRejectedAndOnlyCanonicalEntryIsSaved() {
        let app = XCUIApplication()
        app.launch()
        app.buttons["entry-settings"].tap()
        let address = app.textFields["entry-address"]
        XCTAssertTrue(address.waitForExistence(timeout: 5))
        if app.buttons["clear-entry-address"].isEnabled { app.buttons["clear-entry-address"].tap() }
        address.tap()
        address.typeText("http://192.168.1.97:8080")
        app.buttons["save-entry"].tap()
        XCTAssertTrue(app.staticTexts["entry-error"].waitForExistence(timeout: 3))
        app.buttons["clear-entry-address"].tap()
        address.tap()
        address.typeText("https://assistant.example.com/mobile/")
        app.buttons["save-entry"].tap()
        XCTAssertTrue(app.buttons["open-assistant"].waitForExistence(timeout: 3))
        XCTAssertEqual(app.staticTexts["saved-entry"].label, "https://assistant.example.com")
        app.terminate()
        app.launch()
        XCTAssertTrue(app.buttons["open-assistant"].waitForExistence(timeout: 3))
        XCTAssertEqual(app.staticTexts["saved-entry"].label, "https://assistant.example.com")
    }

    func testMemberScanSheetOpensAndValidatesQRPayload() {
        let app = XCUIApplication()
        app.launch()
        let memberBtn = app.buttons["member-scan-entry"]
        XCTAssertTrue(memberBtn.waitForExistence(timeout: 5))
        memberBtn.tap()

        let input = app.textViews["member-qr-input"].exists ? app.textViews["member-qr-input"] : app.textFields["member-qr-input"]
        XCTAssertTrue(input.waitForExistence(timeout: 5))
        input.tap()
        input.typeText("not-valid-qr")
        app.buttons["member-qr-parse"].tap()
        XCTAssertTrue(app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "有效的 VortoOne")).firstMatch.waitForExistence(timeout: 3))
    }
}
