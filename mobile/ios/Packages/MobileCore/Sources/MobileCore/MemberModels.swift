import Foundation
import Security

/// 成员手机模式的错误（ADR-033）。
public enum MemberAPIError: Error, LocalizedError, Equatable {
    case invalidQR
    case unauthorized
    case rejected(String)
    case unavailable
    case invalidResponse

    public var errorDescription: String? {
        switch self {
        case .invalidQR:
            return "这不是有效的 VortoOne 成员配对二维码，请在电脑端「设置 → 通知 → 手机」重新生成。"
        case .unauthorized:
            return "这台手机的成员授权已失效或已被移除，请重新扫码连接。"
        case .rejected(let detail):
            return detail
        case .unavailable:
            return "暂时连不上工作空间，请稍后重试。"
        case .invalidResponse:
            return "工作空间返回了无法识别的数据，请稍后重试。"
        }
    }
}

/// 成员在 Desktop「设置 → 通知 → 手机」打开配对窗口后生成的二维码载荷：
/// `{"v":1,"origin":"https://...","member":"...","window":"32位小写hex"}`
public struct MemberPairingQR: Equatable, Sendable {
    public let version: Int
    public let entry: AssistantEntry
    public let memberId: String
    public let windowId: String

    private struct Raw: Decodable {
        let v: Int
        let origin: String
        let member: String
        let window: String
    }

    public init(entry: AssistantEntry, memberId: String, windowId: String, version: Int = 1) {
        self.version = version
        self.entry = entry
        self.memberId = memberId
        self.windowId = windowId
    }

    public static func parse(_ text: String, allowLoopback: Bool = false) throws -> MemberPairingQR {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed.utf8.count <= 4096,
              let data = trimmed.data(using: .utf8),
              let raw = try? JSONDecoder().decode(Raw.self, from: data),
              raw.v == 1 else {
            throw MemberAPIError.invalidQR
        }
        let entry: AssistantEntry
        do {
            entry = try AssistantEntry(raw.origin, allowLoopback: allowLoopback)
        } catch {
            throw MemberAPIError.invalidQR
        }
        guard raw.member.range(of: #"^[A-Za-z0-9._-]{1,64}$"#, options: .regularExpression) != nil,
              raw.window.range(of: #"^[a-f0-9]{32}$"#, options: .regularExpression) != nil else {
            throw MemberAPIError.invalidQR
        }
        return MemberPairingQR(entry: entry, memberId: raw.member, windowId: raw.window, version: raw.v)
    }
}

/// 手机端本地生成的配对凭据与请求标识（私钥/明文凭据只留在手机端，服务端仅存摘要）。
public enum MemberTokenGenerator {
    /// 符合服务端 `^vcm_[A-Za-z0-9_-]{43}$` 约束的 256 位随机令牌。
    public static func makeDeviceToken() -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        let status = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
        if status != errSecSuccess {
            for index in bytes.indices { bytes[index] = UInt8.random(in: 0...255) }
        }
        let encoded = Data(bytes).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
        return "vcm_" + encoded
    }

    /// 32 位小写十六进制请求标识。
    public static func makeRequestId() -> String {
        UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
    }
}

/// 成员配对成功后保存在本机钥匙串中的只读/标已读会话。
public struct MemberCredential: Codable, Equatable, Sendable {
    public let origin: String
    public let memberId: String
    public let deviceId: String
    public let deviceName: String
    public let token: String
    public let instanceId: String
    public let expiresAt: Int

    public init(origin: String, memberId: String, deviceId: String, deviceName: String,
                token: String, instanceId: String, expiresAt: Int) {
        self.origin = origin
        self.memberId = memberId
        self.deviceId = deviceId
        self.deviceName = deviceName
        self.token = token
        self.instanceId = instanceId
        self.expiresAt = expiresAt
    }

    public func validate(now: Date = Date()) throws {
        guard token.range(of: #"^vcm_[A-Za-z0-9_-]{43}$"#, options: .regularExpression) != nil,
              memberId.range(of: #"^[A-Za-z0-9._-]{1,64}$"#, options: .regularExpression) != nil,
              deviceId.range(of: #"^[a-f0-9]{32}$"#, options: .regularExpression) != nil,
              !origin.isEmpty,
              Double(expiresAt) > now.timeIntervalSince1970 else {
            throw MemberAPIError.unauthorized
        }
    }
}

public struct MemberPairedDevice: Codable, Equatable, Sendable {
    public let id: String
    public let name: String
    public let createdAt: Int
    public let expiresAt: Int

    enum CodingKeys: String, CodingKey {
        case id, name
        case createdAt = "created_at"
        case expiresAt = "expires_at"
    }
}

/// `POST /api/mobile/member/pairing/{start,status,cancel}` 的返回。
public struct MemberPairingReceipt: Codable, Equatable, Sendable {
    public let schemaVersion: Int
    public let instanceId: String
    public let id: String
    public let name: String
    public let code: String
    public let expiresAt: Int
    public let status: String
    public let scopes: [String]
    public let device: MemberPairedDevice?

    enum CodingKeys: String, CodingKey {
        case id, name, code, status, scopes, device
        case schemaVersion = "schema_version"
        case instanceId = "instance_id"
        case expiresAt = "expires_at"
    }

    public var isPending: Bool { status == "pending" }
    public var isApproved: Bool { status == "approved" && device != nil }
    public var isTerminal: Bool { ["approved", "rejected", "expired", "revoked"].contains(status) }
}

/// 成员收件箱统计计数。
public struct MemberInboxCounts: Codable, Equatable, Sendable {
    public let all: Int
    public let unread: Int
    public let mentions: Int
    public let waiting: Int
    public let reactions: Int

    public init(all: Int = 0, unread: Int = 0, mentions: Int = 0, waiting: Int = 0, reactions: Int = 0) {
        self.all = all
        self.unread = unread
        self.mentions = mentions
        self.waiting = waiting
        self.reactions = reactions
    }
}

/// 成员收件箱单条通知（与 Desktop 收件箱同结构）。
public struct MemberNotice: Codable, Identifiable, Equatable, Sendable {
    public struct Latest: Codable, Equatable, Sendable {
        public let text: String?
        public let title: String?
        public let reason: String?
        public init(text: String? = nil, title: String? = nil, reason: String? = nil) {
            self.text = text; self.title = title; self.reason = reason
        }
    }

    public let id: String
    public let kind: String
    public let waiting: Bool
    public let count: Int
    public let latest: Latest
    public let readAt: String?
    public let doneAt: String?
    public let createdAt: String
    public let updatedAt: String

    public var isUnread: Bool { readAt == nil }

    public var displayTitle: String {
        switch kind {
        case "mention":
            if let channel = latest.title, !channel.isEmpty { return "在 #\(channel) 提到了你" }
            return "在频道里提到了你"
        case "dm":
            if let who = latest.title, !who.isEmpty { return "来自 \(who) 的私信" }
            return "收到新私信"
        case "approval":
            return latest.title?.isEmpty == false ? latest.title! : "待你批准的事项"
        case "admin_ask":
            return "工作空间申请"
        default:
            return "助理消息"
        }
    }

    public var displayBody: String {
        if let text = latest.text, !text.isEmpty { return text }
        if let title = latest.title, !title.isEmpty { return title }
        if let reason = latest.reason, !reason.isEmpty { return reason }
        return "有一条新进展，请到电脑端查看详情。"
    }

    public var parsedDate: Date? {
        MobileDateParser.parse(createdAt) ?? MobileDateParser.parse(updatedAt)
    }
}

/// `GET /api/mobile/member/inbox` 的返回。
public struct MemberInboxResponse: Codable, Equatable, Sendable {
    public let items: [MemberNotice]
    public let counts: MemberInboxCounts
    public let approvalsOnDesktop: Bool

    public init(items: [MemberNotice], counts: MemberInboxCounts, approvalsOnDesktop: Bool = true) {
        self.items = items
        self.counts = counts
        self.approvalsOnDesktop = approvalsOnDesktop
    }
}

/// `GET /api/mobile/member/devices` 中的单台设备。
public struct MemberDevice: Codable, Identifiable, Equatable, Sendable {
    public let id: String
    public let name: String
    public let createdAt: Int
    public let expiresAt: Int
    public let push: Bool
    public let isThisDevice: Bool

    enum CodingKeys: String, CodingKey {
        case id, name, push
        case createdAt = "created_at"
        case expiresAt = "expires_at"
        case isThisDevice = "this"
    }
}

struct MemberDevicesResponse: Decodable {
    let devices: [MemberDevice]
}
