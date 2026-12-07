import Foundation
import MobileCore
import Security

/// ADR-036 多空间安全凭证存储：
/// - 每个空间的 `v2m_` 会话令牌单独保存在 iOS Keychain（`AfterFirstUnlockThisDeviceOnly`），绝不写明文文件；
/// - 空间列表元数据与当前选中空间 id 存储在本地偏好中，支持一键多空间切换。
enum WorkspaceVault {
    private static let tokenService = "com.vortoone.mobile.v2.tokens"
    private static let platformService = "com.vortoone.mobile.v2.platform"
    private static let workspacesKey = "vortoone.v2.workspaces.v1"
    private static let activeIdKey = "vortoone.v2.activeWorkspaceId.v1"
    private static let appearanceKey = "vortoone.v2.appearance.v1"
    private static let platformOriginKey = "vortoone.v2.platformOrigin.v1"

    static let defaultPlatformOrigin = "https://account.vortotech.com"

    static var platformOrigin: String {
        get {
            let stored = UserDefaults.standard.string(forKey: platformOriginKey)?.trimmingCharacters(in: .whitespacesAndNewlines)
            return (stored?.isEmpty == false ? stored! : defaultPlatformOrigin)
        }
        set {
            let clean = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
            UserDefaults.standard.set(clean.isEmpty ? defaultPlatformOrigin : clean, forKey: platformOriginKey)
        }
    }

    static var appearance: String {
        get { UserDefaults.standard.string(forKey: appearanceKey) ?? "system" }
        set { UserDefaults.standard.set(newValue, forKey: appearanceKey) }
    }

    static func loadWorkspaces() -> [HomeConnection] {
        guard let data = UserDefaults.standard.data(forKey: workspacesKey),
              let decoded = try? JSONDecoder().decode([HomeConnection].self, from: data) else {
            return []
        }
        return decoded.sorted { $0.lastUsedAt > $1.lastUsedAt }
    }

    static func saveWorkspaces(_ list: [HomeConnection]) {
        guard let data = try? JSONEncoder().encode(list) else { return }
        UserDefaults.standard.set(data, forKey: workspacesKey)
    }

    static func activeWorkspaceId() -> String? {
        UserDefaults.standard.string(forKey: activeIdKey)
    }

    static func setActiveWorkspaceId(_ id: String?) {
        if let id, !id.isEmpty {
            UserDefaults.standard.set(id, forKey: activeIdKey)
        } else {
            UserDefaults.standard.removeObject(forKey: activeIdKey)
        }
    }

    static func saveToken(_ token: String, for workspaceId: String) {
        saveKeychainString(token, service: tokenService, account: workspaceId)
    }

    static func loadToken(for workspaceId: String) -> String? {
        loadKeychainString(service: tokenService, account: workspaceId)
    }

    static func deleteToken(for workspaceId: String) {
        deleteKeychainItem(service: tokenService, account: workspaceId)
    }

    static func savePlatformToken(_ token: String) {
        saveKeychainString(token, service: platformService, account: "access_token")
    }

    static func loadPlatformToken() -> String? {
        loadKeychainString(service: platformService, account: "access_token")
    }

    static func savePlatformSession(accessToken: String, refreshToken: String, email: String?) {
        saveKeychainString(accessToken, service: platformService, account: "access_token")
        saveKeychainString(refreshToken, service: platformService, account: "refresh_token")
        if let email, !email.isEmpty {
            saveKeychainString(email, service: platformService, account: "email")
        }
    }

    static func loadPlatformRefreshToken() -> String? {
        loadKeychainString(service: platformService, account: "refresh_token")
    }

    static func loadPlatformEmail() -> String? {
        loadKeychainString(service: platformService, account: "email")
    }

    static func clearPlatformToken() {
        deleteKeychainItem(service: platformService, account: "access_token")
        deleteKeychainItem(service: platformService, account: "refresh_token")
        deleteKeychainItem(service: platformService, account: "email")
    }

    // MARK: - Keychain Helpers

    private static func saveKeychainString(_ value: String, service: String, account: String) {
        let data = Data(value.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(query as CFDictionary)
        var attrs = query
        attrs[kSecValueData as String] = data
        attrs[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemAdd(attrs as CFDictionary, nil)
    }

    private static func loadKeychainString(service: String, account: String) -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var result: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data,
              let text = String(data: data, encoding: .utf8),
              !text.isEmpty else {
            return nil
        }
        return text
    }

    private static func deleteKeychainItem(service: String, account: String) {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(query as CFDictionary)
    }
}
