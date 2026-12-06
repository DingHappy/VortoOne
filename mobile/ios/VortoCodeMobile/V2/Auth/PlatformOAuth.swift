import AuthenticationServices
import CryptoKit
import Foundation
import Security
import UIKit

enum PlatformOAuthError: LocalizedError {
    case invalidPlatformOrigin
    case cancelled
    case accessDenied
    case invalidCallback(String)

    var errorDescription: String? {
        switch self {
        case .invalidPlatformOrigin: return "统一登录平台地址无效"
        case .cancelled: return "已取消登录"
        case .accessDenied: return "你拒绝了本次登录授权"
        case .invalidCallback(let detail): return detail.isEmpty ? "登录回调校验失败" : detail
        }
    }
}

/// 原生 iOS OAuth 2.0 + PKCE (S256) 启动器，对接 `account.vortotech.com` (`vortocode-mobile-ios`)。
enum PlatformOAuth {
    static let clientId = "vortocode-mobile-ios"
    static let redirectUri = "vortocode-mobile-auth://callback"
    static let callbackScheme = "vortocode-mobile-auth"

    struct Result: Sendable {
        let code: String
        let codeVerifier: String
    }

    struct PKCEPair: Sendable {
        let verifier: String
        let challenge: String
        let state: String
    }

    static func generatePKCE() -> PKCEPair {
        let verifier = randomURLSafe(byteCount: 48)
        let digest = SHA256.hash(data: Data(verifier.utf8))
        let challenge = base64URL(Data(digest))
        let state = randomURLSafe(byteCount: 24)
        return PKCEPair(verifier: verifier, challenge: challenge, state: state)
    }

    static func buildAuthorizeURL(
        platformOrigin: String,
        pkce: PKCEPair,
        deviceName: String
    ) -> URL? {
        let clean = platformOrigin.trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard var components = URLComponents(string: clean + "/authorize") else { return nil }
        components.queryItems = [
            URLQueryItem(name: "client_id", value: clientId),
            URLQueryItem(name: "redirect_uri", value: redirectUri),
            URLQueryItem(name: "code_challenge", value: pkce.challenge),
            URLQueryItem(name: "code_challenge_method", value: "S256"),
            URLQueryItem(name: "state", value: pkce.state),
            URLQueryItem(name: "device_name", value: String(deviceName.prefix(64))),
        ]
        return components.url
    }

    @MainActor
    static func authorize(platformOrigin: String, deviceName: String) async throws -> Result {
        let pkce = generatePKCE()
        guard let url = buildAuthorizeURL(platformOrigin: platformOrigin, pkce: pkce, deviceName: deviceName) else {
            throw PlatformOAuthError.invalidPlatformOrigin
        }

        let presenter = WindowPresentationContextProvider()
        return try await withCheckedThrowingContinuation { continuation in
            let session = ASWebAuthenticationSession(
                url: url,
                callbackURLScheme: callbackScheme
            ) { callbackURL, error in
                // 保持 presenter 存活直至回调完成
                _ = presenter
                if let error {
                    if let asError = error as? ASWebAuthenticationSessionError,
                       asError.code == .canceledLogin {
                        continuation.resume(throwing: PlatformOAuthError.cancelled)
                    } else {
                        continuation.resume(throwing: PlatformOAuthError.invalidCallback(error.localizedDescription))
                    }
                    return
                }
                guard let callbackURL,
                      let items = URLComponents(url: callbackURL, resolvingAgainstBaseURL: false)?.queryItems else {
                    continuation.resume(throwing: PlatformOAuthError.invalidCallback("回调参数缺失"))
                    return
                }
                let dict = Dictionary(uniqueKeysWithValues: items.compactMap { item in
                    item.value.map { (item.name, $0) }
                })
                if dict["state"] != pkce.state {
                    continuation.resume(throwing: PlatformOAuthError.invalidCallback("状态校验不一致，请重试"))
                    return
                }
                if let errCode = dict["error"], !errCode.isEmpty {
                    if errCode == "access_denied" {
                        continuation.resume(throwing: PlatformOAuthError.accessDenied)
                    } else {
                        continuation.resume(throwing: PlatformOAuthError.invalidCallback(errCode))
                    }
                    return
                }
                guard let code = dict["code"], !code.isEmpty else {
                    continuation.resume(throwing: PlatformOAuthError.invalidCallback("未返回授权码"))
                    return
                }
                continuation.resume(returning: Result(code: code, codeVerifier: pkce.verifier))
            }
            session.presentationContextProvider = presenter
            session.prefersEphemeralWebBrowserSession = false
            if !session.start() {
                continuation.resume(throwing: PlatformOAuthError.invalidCallback("无法打开系统登录窗口"))
            }
        }
    }

    private static func randomURLSafe(byteCount: Int) -> String {
        var bytes = [UInt8](repeating: 0, count: byteCount)
        _ = SecRandomCopyBytes(kSecRandomDefault, byteCount, &bytes)
        return base64URL(Data(bytes))
    }

    private static func base64URL(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }
}

@MainActor
private final class WindowPresentationContextProvider: NSObject, ASWebAuthenticationPresentationContextProviding {
    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        for scene in scenes {
            if let key = scene.windows.first(where: \.isKeyWindow) {
                return key
            }
        }
        if let firstWindow = scenes.first?.windows.first {
            return firstWindow
        }
        return ASPresentationAnchor()
    }
}
