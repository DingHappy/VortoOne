import Foundation
import CryptoKit
import Security
import MobileCore

struct SavedSession: Codable { let origin: String; let credential: NativeCredential }
enum SessionVault {
    static let service = "com.vortoone.mobile.session"
    private static var query: [String: Any] {
        [kSecClass as String:kSecClassGenericPassword, kSecAttrService as String:service, kSecAttrAccount as String:"native-session"]
    }
    static func load() throws -> SavedSession? {
        var query = query; query[kSecReturnData as String] = true; query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = result as? Data else { throw MobileError.secureStorage }
        guard let saved = try? JSONDecoder().decode(SavedSession.self, from: data) else { throw MobileError.secureStorage }
        return saved
    }
    static func save(_ value: SavedSession) throws {
        let data = try JSONEncoder().encode(value)
        let update = [kSecValueData as String:data, kSecAttrAccessible as String:kSecAttrAccessibleWhenUnlockedThisDeviceOnly] as [String: Any]
        var status = SecItemUpdate(query as CFDictionary, update as CFDictionary)
        if status == errSecItemNotFound {
            var add = query; for (key, value) in update { add[key] = value }
            status = SecItemAdd(add as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw MobileError.secureStorage }
    }
    static func clear() throws {
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw MobileError.secureStorage }
    }
}

/// 成员手机模式的钥匙串存储（ADR-033）：与所有者会话分开存放，不写入 UserDefaults。
enum MemberSessionVault {
    static let service = "com.vortoone.mobile.member-session"
    private static var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: "member-credential"]
    }

    static func load() throws -> MemberCredential? {
        var req = query
        req[kSecReturnData as String] = true
        req[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(req as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = result as? Data,
              let saved = try? JSONDecoder().decode(MemberCredential.self, from: data) else {
            throw MobileError.secureStorage
        }
        return saved
    }

    static func save(_ credential: MemberCredential) throws {
        let data = try JSONEncoder().encode(credential)
        let update: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
        ]
        var status = SecItemUpdate(query as CFDictionary, update as CFDictionary)
        if status == errSecItemNotFound {
            var add = query
            for (k, v) in update { add[k] = v }
            status = SecItemAdd(add as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw MobileError.secureStorage }
    }

    static func clear() throws {
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw MobileError.secureStorage }
    }
}

enum OwnerChatVault {
    static func key(_ entry: AssistantEntry, _ credential: NativeCredential) -> String {
        let identity = [entry.id, credential.instanceId, credential.token].joined(separator: "\u{0}")
        return SHA256.hash(data: Data(identity.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    private static func query(_ key: String) throws -> [String: Any] {
        var request: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                     kSecAttrService as String: "com.vortoone.mobile.owner-chat",
                                     kSecAttrAccount as String: key,
                                     kSecAttrSynchronizable as String: false]
        if let group = Bundle.main.object(forInfoDictionaryKey: "VCOwnerChatKeychainGroup") as? String,
           group.range(of: "^[A-Z0-9]{10}\\.", options: .regularExpression) != nil {
            request[kSecAttrAccessGroup as String] = group
        } else {
            #if !targetEnvironment(simulator)
            throw MobileError.secureStorage
            #endif
        }
        return request
    }

    static func load(_ key: String) throws -> OwnerChatOutbox {
        var request = try query(key)
        request[kSecReturnData as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(request as CFDictionary, &result)
        if status == errSecItemNotFound { return OwnerChatOutbox() }
        guard status == errSecSuccess, let data = result as? Data,
              let outbox = try? JSONDecoder().decode(OwnerChatOutbox.self, from: data),
              outbox.queue.isValid else { throw MobileError.secureStorage }
        return outbox
    }

    static func save(_ outbox: OwnerChatOutbox, for key: String) throws {
        let match = try query(key)
        let attributes = [kSecValueData as String: try JSONEncoder().encode(outbox)]
        var status = SecItemUpdate(match as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            var item = match
            item[kSecValueData as String] = attributes[kSecValueData as String]
            item[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
            status = SecItemAdd(item as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw MobileError.secureStorage }
    }
}
