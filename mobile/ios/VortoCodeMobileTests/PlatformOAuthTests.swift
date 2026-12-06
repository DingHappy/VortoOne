import CryptoKit
import XCTest
@testable import VortoCodeMobile

final class PlatformOAuthTests: XCTestCase {
    func testPKCEChallengeMatchesRFC7636S256() {
        let pair = PlatformOAuth.generatePKCE()
        XCTAssertTrue((43...128).contains(pair.verifier.count))
        XCTAssertEqual(pair.challenge.count, 43)
        XCTAssertFalse(pair.challenge.contains("="))
        XCTAssertFalse(pair.challenge.contains("+"))
        XCTAssertFalse(pair.challenge.contains("/"))

        let digest = SHA256.hash(data: Data(pair.verifier.utf8))
        let expected = Data(digest).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
        XCTAssertEqual(pair.challenge, expected)
    }

    func testBuildAuthorizeURLTargetsIOSClientAndExactRedirect() {
        let pair = PlatformOAuth.generatePKCE()
        let url = PlatformOAuth.buildAuthorizeURL(
            platformOrigin: "https://account.vortotech.com/",
            pkce: pair,
            deviceName: "Ding 的 iPhone"
        )
        XCTAssertNotNil(url)
        let components = URLComponents(url: url!, resolvingAgainstBaseURL: false)
        XCTAssertEqual(components?.scheme, "https")
        XCTAssertEqual(components?.host, "account.vortotech.com")
        XCTAssertEqual(components?.path, "/authorize")
        let query = Dictionary(uniqueKeysWithValues: (components?.queryItems ?? []).compactMap { item in
            item.value.map { (item.name, $0) }
        })
        XCTAssertEqual(query["client_id"], "vortocode-mobile-ios")
        XCTAssertEqual(query["redirect_uri"], "vortocode-mobile-auth://callback")
        XCTAssertEqual(query["code_challenge"], pair.challenge)
        XCTAssertEqual(query["code_challenge_method"], "S256")
        XCTAssertEqual(query["state"], pair.state)
    }

    @MainActor
    func testExtractPlatformInviteCodeSupportsAllFormats() {
        let store = WorkspaceStore()
        XCTAssertEqual(store.extractPlatformInviteCode(from: "inv_abcdef123456"), "inv_abcdef123456")
        XCTAssertEqual(
            store.extractPlatformInviteCode(from: "https://account.vortotech.com/join/inv_abcdef123456"),
            "inv_abcdef123456"
        )
        XCTAssertEqual(
            store.extractPlatformInviteCode(from: "vortocode-mobile-auth://join?code=inv_abcdef123456"),
            "inv_abcdef123456"
        )
        XCTAssertNil(store.extractPlatformInviteCode(from: "https://example.com/not-an-invite"))
        XCTAssertNil(store.extractPlatformInviteCode(from: "short"))
    }
}
