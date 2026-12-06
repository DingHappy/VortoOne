import Foundation

// MARK: - 3-Tab Navigation & Filters (ADR-036)

public enum MobileV2Tab: String, CaseIterable, Hashable, Sendable {
    case messages
    case activity
    case me

    public var title: String {
        switch self {
        case .messages: return "消息"
        case .activity: return "动态"
        case .me: return "我的"
        }
    }

    public var iconName: String {
        switch self {
        case .messages: return "bubble.left.and.bubble.right.fill"
        case .activity: return "bell.badge.fill"
        case .me: return "person.crop.circle.fill"
        }
    }
}

public enum MessageFilter: String, CaseIterable, Identifiable, Sendable {
    case all
    case unread
    case dm
    case channel
    case agent

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .all: return "全部"
        case .unread: return "未读"
        case .dm: return "私聊"
        case .channel: return "频道"
        case .agent: return "AI"
        }
    }
}

public enum ActivityFilter: String, CaseIterable, Identifiable, Sendable {
    case waiting
    case all

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .waiting: return "等你处理"
        case .all: return "全部动态"
        }
    }
}

public enum WorkspaceRole: String, Codable, Equatable, Sendable {
    case owner
    case member

    public var displayTitle: String {
        self == .owner ? "所有者" : "团队成员"
    }
}

// MARK: - Multi-Workspace Connection & Platform Directory

public struct HomeConnection: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public var homeInstanceId: String
    public var name: String
    public var origin: String
    public var role: WorkspaceRole
    public var deviceId: String
    public var userId: String
    public var userName: String
    public var userEmail: String
    public var unreadBadge: Int
    public var lastUsedAt: Date

    public init(
        id: String,
        homeInstanceId: String,
        name: String,
        origin: String,
        role: WorkspaceRole,
        deviceId: String,
        userId: String = "",
        userName: String = "",
        userEmail: String = "",
        unreadBadge: Int = 0,
        lastUsedAt: Date = Date()
    ) {
        self.id = id
        self.homeInstanceId = homeInstanceId
        self.name = name
        self.origin = origin
        self.role = role
        self.deviceId = deviceId
        self.userId = userId
        self.userName = userName
        self.userEmail = userEmail
        self.unreadBadge = unreadBadge
        self.lastUsedAt = lastUsedAt
    }
}

public struct PlatformWorkspaceItem: Codable, Equatable, Identifiable, Sendable {
    public let homeId: String
    public let name: String
    public let endpoint: String
    public let role: WorkspaceRole
    public let online: Bool?
    public let unreadCount: Int?

    public var id: String { homeId }

    public init(
        homeId: String,
        name: String,
        endpoint: String,
        role: WorkspaceRole,
        online: Bool? = nil,
        unreadCount: Int? = nil
    ) {
        self.homeId = homeId
        self.name = name
        self.endpoint = endpoint
        self.role = role
        self.online = online
        self.unreadCount = unreadCount
    }
}

public struct PlatformOAuthTokens: Codable, Equatable, Sendable {
    public let accessToken: String
    public let refreshToken: String
    public let tokenType: String
    public let expiresIn: Int

    enum CodingKeys: String, CodingKey {
        case accessToken = "access_token"
        case refreshToken = "refresh_token"
        case tokenType = "token_type"
        case expiresIn = "expires_in"
    }
}

public struct PlatformMeResponse: Codable, Equatable, Sendable {
    public let userId: Int
    public let email: String

    enum CodingKeys: String, CodingKey {
        case userId = "user_id"
        case email
    }
}

public struct PlatformInviteRedeemResponse: Codable, Equatable, Sendable {
    public let homeId: String
    public let name: String
    public let endpoint: String
    public let role: WorkspaceRole
    public let homeInviteToken: String
    public let assertion: String
    public let expiresIn: Int?
}

// MARK: - Discovery & Auth Responses

public struct V2Discovery: Codable, Equatable, Sendable {
    public let homeId: String
    public let name: String
    public let apiVersion: Int
    public let platformIssuer: String?
    public let platformAssertionEnabled: Bool
    public let emailLoginEnabled: Bool
    public let ownerOAuthPath: String?
}

public struct V2Device: Codable, Equatable, Identifiable, Sendable {
    public let deviceId: String
    public let name: String
    public let platform: String
    public let role: WorkspaceRole
    public let createdAt: String
    public let lastSeenAt: String
    public let expiresAt: String
    public let hasDeviceKey: Bool
    public let hasApprovalKey: Bool
    public let pushRegistered: Bool
    public let current: Bool

    public var id: String { deviceId }
}

public struct V2SessionResponse: Codable, Equatable, Sendable {
    public let token: String
    public let homeId: String
    public let role: WorkspaceRole
    public let memberId: String?
    public let device: V2Device
}

// MARK: - Bootstrap & Profile

public struct V2HomeSummary: Codable, Equatable, Sendable {
    public let id: String
    public let homeInstanceId: String?
    public let name: String
    public let logo: String?
    public let role: WorkspaceRole
    public let permissions: [String]
}

public struct V2Me: Codable, Equatable, Sendable {
    public let id: String
    public let name: String
    public let email: String
    public let image: String?
    public let role: WorkspaceRole
    public let memberId: String?
}

public struct V2UnreadCounts: Codable, Equatable, Sendable {
    public let notifications: Int
    public let waiting: Int
    public let approvals: Int
}

public struct V2Bootstrap: Codable, Equatable, Sendable {
    public let home: V2HomeSummary
    public let me: V2Me
    public let device: V2Device
    public let unread: V2UnreadCounts
}

// MARK: - Conversations, Channels, DMs, Members, Agents

public struct V2ChannelLastMessage: Codable, Equatable, Sendable {
    public let id: String
    public let authorType: String
    public let authorId: String?
    public let authorName: String?
    public let preview: String
    public let createdAt: String
}

public struct V2ChannelCapabilities: Codable, Equatable, Sendable {
    public let post: Bool?
    public let callAgents: Bool?
    public let manage: Bool?
}

public struct V2Channel: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let topic: String
    public let visibility: String
    public let isMember: Bool
    public let canRead: Bool?
    public let createdAt: String
    public let unreadCount: Int?
    public let mentionCount: Int?
    public let muted: Bool?
    public let lastMessage: V2ChannelLastMessage?
    public let can: V2ChannelCapabilities?
    public let department: Bool?
}

public struct V2DmPeer: Codable, Equatable, Sendable {
    public let type: String
    public let id: String
    public let name: String
    public let handle: String?
}

public struct V2DmLastMessage: Codable, Equatable, Sendable {
    public let id: String
    public let body: String
    public let createdAt: String
    public let authorType: String
}

public struct V2DirectMessage: Codable, Equatable, Identifiable, Sendable {
    public let channelId: String
    public let with: V2DmPeer
    public let lastMessage: V2DmLastMessage?
    public let unread: Int
    public let openedAt: String?

    public var id: String { channelId }
}

public struct V2Member: Codable, Equatable, Identifiable, Sendable {
    public let userId: String
    public let name: String
    public let email: String
    public let image: String?
    public let avatarUrl: String?
    public let role: WorkspaceRole
    public let handle: String
    public let timezone: String?

    public var id: String { userId }
}

public struct V2Agent: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let handle: String
    public let role: String
    public let ownerUserId: String?
    public let canTalk: Bool?
    public let builtin: String?

    public var isPrivateAssistant: Bool {
        handle == "assistant" || handle == "personal" || builtin == "right_hand"
    }
}

public struct V2AgentStatus: Codable, Equatable, Identifiable, Sendable {
    public let agentId: String
    public let status: String
    public let detail: String?

    public var id: String { agentId }

    public var isBusy: Bool {
        let lower = status.lowercased()
        return lower == "running" || lower == "working" || lower == "thinking" || lower == "typing"
    }
}

public struct V2Conversations: Codable, Equatable, Sendable {
    public let dms: [V2DirectMessage]
    public let channels: [V2Channel]
    public let members: [V2Member]
    public let agents: [V2Agent]
    public let agentStatus: [V2AgentStatus]

    public static let empty = V2Conversations(dms: [], channels: [], members: [], agents: [], agentStatus: [])
}

public struct V2OpenDMResponse: Codable, Equatable, Sendable {
    public let channelId: String
    public let dm: V2DirectMessage?
}

// MARK: - Messages, Threads & Reactions

public struct V2MessageAuthor: Codable, Equatable, Hashable, Sendable {
    public let type: String
    public let id: String?

    public init(type: String, id: String?) {
        self.type = type
        self.id = id
    }
}

public struct V2ReactionCount: Codable, Equatable, Hashable, Identifiable, Sendable {
    public let reaction: String
    public let count: Int
    public let userIds: [String]
    public let agentIds: [String]?

    public var id: String { reaction }

    public func reacted(by userId: String) -> Bool {
        userIds.contains(userId)
    }
}

/// Loose JSON value for decoding arbitrary metadata/params cleanly without dropping fields.
public enum AnyJSON: Codable, Equatable, Hashable, Sendable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case object([String: AnyJSON])
    case array([AnyJSON])
    case null

    public init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let b = try? container.decode(Bool.self) {
            self = .bool(b)
        } else if let n = try? container.decode(Double.self) {
            self = .number(n)
        } else if let s = try? container.decode(String.self) {
            self = .string(s)
        } else if let arr = try? container.decode([AnyJSON].self) {
            self = .array(arr)
        } else if let obj = try? container.decode([String: AnyJSON].self) {
            self = .object(obj)
        } else {
            self = .null
        }
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .string(let s): try container.encode(s)
        case .number(let n): try container.encode(n)
        case .bool(let b): try container.encode(b)
        case .object(let o): try container.encode(o)
        case .array(let a): try container.encode(a)
        case .null: try container.encodeNil()
        }
    }

    public var stringValue: String? {
        if case .string(let s) = self { return s }
        return nil
    }

    public var intValue: Int? {
        if case .number(let n) = self { return Int(n) }
        return nil
    }

    public var objectValue: [String: AnyJSON]? {
        if case .object(let o) = self { return o }
        return nil
    }

    public var prettySummary: String {
        switch self {
        case .string(let s): return s
        case .number(let n):
            return n.truncatingRemainder(dividingBy: 1) == 0 ? String(Int(n)) : String(n)
        case .bool(let b): return b ? "是" : "否"
        case .null: return "—"
        case .array(let a): return a.map(\.prettySummary).joined(separator: ", ")
        case .object(let o):
            return o.keys.sorted().map { "\($0): \(o[$0]?.prettySummary ?? "")" }.joined(separator: "\n")
        }
    }
}

public struct V2Message: Codable, Equatable, Hashable, Identifiable, Sendable {
    public let id: String
    public let channelId: String
    public let threadId: String?
    public let author: V2MessageAuthor
    public let body: String
    public let mentionedAgentIds: [String]?
    public let agentRunId: String?
    public let meta: [String: AnyJSON]?
    public let clientId: String?
    public var reactions: [V2ReactionCount]?
    public let pinned: Bool?
    public let createdAt: String
    public let sequence: Int?

    public init(
        id: String,
        channelId: String,
        threadId: String? = nil,
        author: V2MessageAuthor,
        body: String,
        mentionedAgentIds: [String]? = nil,
        agentRunId: String? = nil,
        meta: [String: AnyJSON]? = nil,
        clientId: String? = nil,
        reactions: [V2ReactionCount]? = nil,
        pinned: Bool? = nil,
        createdAt: String,
        sequence: Int? = nil
    ) {
        self.id = id
        self.channelId = channelId
        self.threadId = threadId
        self.author = author
        self.body = body
        self.mentionedAgentIds = mentionedAgentIds
        self.agentRunId = agentRunId
        self.meta = meta
        self.clientId = clientId
        self.reactions = reactions
        self.pinned = pinned
        self.createdAt = createdAt
        self.sequence = sequence
    }

    public var parsedDate: Date? {
        V2DateParser.parse(createdAt)
    }

    public var approvalId: String? {
        meta?["approvalId"]?.stringValue
    }

    public var replyToId: String? {
        meta?["replyTo"]?.stringValue
            ?? meta?["replyToMessageId"]?.stringValue
            ?? meta?["reply"]?.objectValue?["id"]?.stringValue
    }

    public var replyPreviewText: String? {
        meta?["reply"]?.objectValue?["preview"]?.stringValue
            ?? meta?["replyPreview"]?.stringValue
    }

    public var threadReplyCount: Int {
        meta?["threadReplyCount"]?.intValue
            ?? meta?["replyCount"]?.intValue
            ?? 0
    }

    public var isAgent: Bool {
        author.type == "agent"
    }
}

public struct V2MessagesResponse: Codable, Equatable, Sendable {
    public let messages: [V2Message]
}

public struct V2ReactionsResponse: Codable, Equatable, Sendable {
    public let reactions: [V2ReactionCount]
}

// MARK: - Notifications & Approvals

public struct V2NotificationActor: Codable, Equatable, Sendable {
    public let type: String
    public let id: String
}

public struct V2NotificationSource: Codable, Equatable, Sendable {
    public let channelId: String?
    public let threadId: String?
    public let messageId: String?
    public let dmId: String?
    public let approvalId: String?
    public let agentId: String?
    public let userId: String?
    public let label: String?
}

public struct V2NotificationLatest: Codable, Equatable, Sendable {
    public let text: String?
    public let title: String?
    public let quote: String?
    public let reason: String?
    public let detail: String?
}

public struct V2Notification: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let kind: String
    public let waiting: Bool
    public let actors: [V2NotificationActor]
    public let count: Int
    public let source: V2NotificationSource
    public let latest: V2NotificationLatest
    public var readAt: String?
    public let doneAt: String?
    public let createdAt: String
    public let updatedAt: String

    public var isUnread: Bool { readAt == nil }
    public var parsedDate: Date? { V2DateParser.parse(updatedAt) ?? V2DateParser.parse(createdAt) }
    public var targetChannelId: String? { source.channelId ?? source.dmId }

    public var headline: String {
        if let title = latest.title, !title.isEmpty { return title }
        if let label = source.label, !label.isEmpty {
            switch kind {
            case "mention": return "在 #\(label) 提到了你"
            case "dm": return "来自 \(label) 的私信"
            case "approval": return "\(label) 等待批准"
            default: return label
            }
        }
        switch kind {
        case "mention": return "有人提到了你"
        case "dm": return "新私信"
        case "approval": return "等待你的确认"
        case "task_done", "reply": return "助理完成了任务"
        case "task_failed", "task_stuck": return "任务需要关注"
        default: return "工作空间动态"
        }
    }

    public var previewBody: String {
        latest.text ?? latest.detail ?? latest.reason ?? latest.quote ?? ""
    }
}

public struct V2NotificationsResponse: Codable, Equatable, Sendable {
    public let items: [V2Notification]
    public let nextCursor: Int?
}

public struct V2Approval: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let runId: String?
    public let agentId: String
    public let channelId: String
    public let threadId: String?
    public let messageId: String?
    public let tool: String
    public let scope: String
    public let title: String
    public let detail: String
    public let why: String?
    public let params: [String: AnyJSON]?
    public let status: String
    public let expiresAt: String
    public let createdAt: String
    public let canDecide: Bool
    public let requiresLocalOwner: Bool?
    public let routine: Bool?

    public var isPending: Bool { status == "pending" }
    public var requiresComputerOnly: Bool { requiresLocalOwner == true || !canDecide }
    public var parsedDate: Date? { V2DateParser.parse(createdAt) }

    public var formattedParams: String {
        guard let params, !params.isEmpty else { return "" }
        return params.keys.sorted().map { "\($0): \(params[$0]?.prettySummary ?? "")" }.joined(separator: "\n")
    }
}

public struct V2ApprovalsResponse: Codable, Equatable, Sendable {
    public let approvals: [V2Approval]
}

public struct V2InvitationResponse: Codable, Equatable, Sendable {
    public let url: String?
    public let id: String?
    public let expiresAt: String?
    public let platformCode: String?
    public let platformJoinUrl: String?
    public let platformDeepLink: String?
}

// MARK: - Realtime WebSocket Frames

public enum V2RealtimeFrame: Equatable, Sendable {
    case ready(orgId: String, userId: String)
    case pong
    case subscribed(channelId: String)
    case unsubscribed(channelId: String)
    case messageCreated(channelId: String, message: V2Message)
    case messageReactions(channelId: String, messageId: String, reactions: [V2ReactionCount])
    case agentRun(channelId: String, agentId: String, status: String, error: String?)
    case agentTyping(channelId: String, agentId: String)
    case agentTool(channelId: String, agentId: String, tool: String?, detail: String?, failed: Bool)
    case runFinished(channelId: String, agentId: String, status: String, error: String?)
    case approvalCreated(channelId: String, approval: V2Approval)
    case approvalDecided(channelId: String, approval: V2Approval)
    case notificationUpserted(notification: V2Notification)
    case notificationCounts(unread: Int, waiting: Int)
    case error(code: String, channelId: String?)
    case unknown

    public static func decode(from data: Data) -> V2RealtimeFrame {
        guard let raw = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let type = raw["type"] as? String else {
            return .unknown
        }
        let decoder = JSONDecoder()
        switch type {
        case "ready":
            return .ready(orgId: raw["orgId"] as? String ?? "", userId: raw["userId"] as? String ?? "")
        case "pong":
            return .pong
        case "subscribed":
            return .subscribed(channelId: raw["channelId"] as? String ?? "")
        case "unsubscribed":
            return .unsubscribed(channelId: raw["channelId"] as? String ?? "")
        case "error":
            return .error(code: raw["code"] as? String ?? "error", channelId: raw["channelId"] as? String)
        case "event":
            guard let event = raw["event"] as? [String: Any],
                  let kind = event["type"] as? String else {
                return .unknown
            }
            let channelId = raw["channelId"] as? String ?? event["channelId"] as? String ?? ""
            switch kind {
            case "message.created":
                if let msgObj = event["message"],
                   let msgData = try? JSONSerialization.data(withJSONObject: msgObj),
                   let msg = try? decoder.decode(V2Message.self, from: msgData) {
                    return .messageCreated(channelId: channelId.isEmpty ? msg.channelId : channelId, message: msg)
                }
            case "message.reactions":
                if let mid = event["messageId"] as? String,
                   let arrObj = event["reactions"],
                   let arrData = try? JSONSerialization.data(withJSONObject: arrObj),
                   let reactions = try? decoder.decode([V2ReactionCount].self, from: arrData) {
                    return .messageReactions(channelId: channelId, messageId: mid, reactions: reactions)
                }
            case "agent.run":
                return .agentRun(
                    channelId: channelId,
                    agentId: event["agentId"] as? String ?? "",
                    status: event["status"] as? String ?? "running",
                    error: event["error"] as? String
                )
            case "agent.typing":
                return .agentTyping(channelId: channelId, agentId: event["agentId"] as? String ?? "")
            case "agent.tool":
                return .agentTool(
                    channelId: channelId,
                    agentId: event["agentId"] as? String ?? "",
                    tool: event["tool"] as? String,
                    detail: event["detail"] as? String,
                    failed: event["failed"] as? Bool ?? false
                )
            case "run.finished":
                return .runFinished(
                    channelId: channelId,
                    agentId: event["agentId"] as? String ?? "",
                    status: event["status"] as? String ?? "done",
                    error: event["error"] as? String
                )
            case "approval.created":
                if let obj = event["approval"],
                   let appData = try? JSONSerialization.data(withJSONObject: obj),
                   let approval = try? decoder.decode(V2Approval.self, from: appData) {
                    return .approvalCreated(channelId: channelId, approval: approval)
                }
            case "approval.decided":
                if let obj = event["approval"],
                   let appData = try? JSONSerialization.data(withJSONObject: obj),
                   let approval = try? decoder.decode(V2Approval.self, from: appData) {
                    return .approvalDecided(channelId: channelId, approval: approval)
                }
            case "notification.upserted":
                if let obj = event["notification"],
                   let nData = try? JSONSerialization.data(withJSONObject: obj),
                   let notice = try? decoder.decode(V2Notification.self, from: nData) {
                    return .notificationUpserted(notification: notice)
                }
            case "notification.counts":
                return .notificationCounts(
                    unread: event["unread"] as? Int ?? 0,
                    waiting: event["waiting"] as? Int ?? 0
                )
            default:
                break
            }
            return .unknown
        default:
            return .unknown
        }
    }
}

// MARK: - Unified Conversation Row Projection (Tab 1: Messages)

public enum ConversationKind: String, Equatable, Hashable, Sendable {
    case privateAssistant
    case personDM
    case agentDM
    case channel
}

public struct ConversationItem: Identifiable, Equatable, Hashable, Sendable {
    public let id: String
    public let kind: ConversationKind
    public let title: String
    public let subtitle: String
    public let preview: String
    public let lastActivityAt: Date?
    public let unreadCount: Int
    public let mentionCount: Int
    public let muted: Bool
    public let isPrivateChannel: Bool
    public let isMember: Bool
    public let peerId: String?
    public let peerHandle: String?
    public let isBusy: Bool
    public let busyDetail: String?

    public init(
        id: String,
        kind: ConversationKind,
        title: String,
        subtitle: String,
        preview: String,
        lastActivityAt: Date?,
        unreadCount: Int,
        mentionCount: Int,
        muted: Bool,
        isPrivateChannel: Bool,
        isMember: Bool,
        peerId: String?,
        peerHandle: String?,
        isBusy: Bool,
        busyDetail: String?
    ) {
        self.id = id
        self.kind = kind
        self.title = title
        self.subtitle = subtitle
        self.preview = preview
        self.lastActivityAt = lastActivityAt
        self.unreadCount = unreadCount
        self.mentionCount = mentionCount
        self.muted = muted
        self.isPrivateChannel = isPrivateChannel
        self.isMember = isMember
        self.peerId = peerId
        self.peerHandle = peerHandle
        self.isBusy = isBusy
        self.busyDetail = busyDetail
    }

    public var isAI: Bool {
        kind == .privateAssistant || kind == .agentDM
    }
}

public enum ConversationDirectory {
    public static func buildRows(
        from data: V2Conversations,
        filter: MessageFilter,
        search: String
    ) -> (pinnedAssistant: ConversationItem?, rows: [ConversationItem]) {
        let agentsById = Dictionary(uniqueKeysWithValues: data.agents.map { ($0.id, $0) })
        let statusByAgent = Dictionary(uniqueKeysWithValues: data.agentStatus.map { ($0.agentId, $0) })
        let membersById = Dictionary(uniqueKeysWithValues: data.members.map { ($0.userId, $0) })
        let needle = search.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()

        var pinned: ConversationItem?
        var items: [ConversationItem] = []

        for dm in data.dms {
            let isAgent = dm.with.type == "agent"
            let agent = isAgent ? agentsById[dm.with.id] : nil
            let member = !isAgent ? membersById[dm.with.id] : nil
            let status = isAgent ? statusByAgent[dm.with.id] : nil
            let isPrivateAssistant = isAgent && (
                agent?.isPrivateAssistant == true
                    || dm.with.handle == "assistant"
                    || dm.with.handle == "personal"
            )
            let kind: ConversationKind = isPrivateAssistant ? .privateAssistant : (isAgent ? .agentDM : .personDM)
            let subtitle: String
            if isPrivateAssistant {
                subtitle = status?.isBusy == true ? (status?.detail ?? "正在思考…") : "你的私人助理"
            } else if let agent {
                subtitle = agent.role.isEmpty ? "@\(agent.handle)" : agent.role
            } else if let member {
                subtitle = member.role == .owner ? "所有者 · @\(member.handle)" : "@\(member.handle)"
            } else {
                subtitle = dm.with.handle.map { "@\($0)" } ?? ""
            }
            let preview = dm.lastMessage?.body.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let date = dm.lastMessage.flatMap { V2DateParser.parse($0.createdAt) }
                ?? dm.openedAt.flatMap { V2DateParser.parse($0) }

            let row = ConversationItem(
                id: dm.channelId,
                kind: kind,
                title: dm.with.name,
                subtitle: subtitle,
                preview: preview.isEmpty ? (isPrivateAssistant ? "随时发消息、派活或询问进展" : "开始新对话") : preview,
                lastActivityAt: date,
                unreadCount: dm.unread,
                mentionCount: 0,
                muted: false,
                isPrivateChannel: false,
                isMember: true,
                peerId: dm.with.id,
                peerHandle: dm.with.handle,
                isBusy: status?.isBusy ?? false,
                busyDetail: status?.detail
            )
            if isPrivateAssistant && pinned == nil {
                pinned = row
            } else {
                items.append(row)
            }
        }

        for ch in data.channels where ch.isMember {
            let preview: String
            if let last = ch.lastMessage {
                let prefix = last.authorName.map { "\($0): " } ?? ""
                preview = "\(prefix)\(last.preview)"
            } else {
                preview = ch.topic.isEmpty ? "暂无消息" : ch.topic
            }
            let date = ch.lastMessage.flatMap { V2DateParser.parse($0.createdAt) }
                ?? V2DateParser.parse(ch.createdAt)
            items.append(
                ConversationItem(
                    id: ch.id,
                    kind: .channel,
                    title: ch.name,
                    subtitle: ch.topic,
                    preview: preview,
                    lastActivityAt: date,
                    unreadCount: ch.muted == true ? 0 : (ch.unreadCount ?? 0),
                    mentionCount: ch.mentionCount ?? 0,
                    muted: ch.muted ?? false,
                    isPrivateChannel: ch.visibility == "private",
                    isMember: ch.isMember,
                    peerId: nil,
                    peerHandle: nil,
                    isBusy: false,
                    busyDetail: nil
                )
            )
        }

        func matches(_ item: ConversationItem) -> Bool {
            switch filter {
            case .all: break
            case .unread: if item.unreadCount == 0 && item.mentionCount == 0 { return false }
            case .dm: if item.kind != .personDM { return false }
            case .channel: if item.kind != .channel { return false }
            case .agent: if !item.isAI { return false }
            }
            if !needle.isEmpty {
                let hay = "\(item.title) \(item.subtitle) \(item.preview) \(item.peerHandle ?? "")".lowercased()
                if !hay.contains(needle) { return false }
            }
            return true
        }

        let filteredPinned = pinned.flatMap { matches($0) ? $0 : nil }
        let filteredRows = items.filter(matches).sorted { lhs, rhs in
            if lhs.mentionCount != rhs.mentionCount { return lhs.mentionCount > rhs.mentionCount }
            let ld = lhs.lastActivityAt ?? .distantPast
            let rd = rhs.lastActivityAt ?? .distantPast
            if ld != rd { return ld > rd }
            return lhs.title.localizedCompare(rhs.title) == .orderedAscending
        }
        return (filteredPinned, filteredRows)
    }
}

// MARK: - @Mention Autocomplete

public struct MentionCandidate: Identifiable, Equatable, Sendable {
    public let id: String
    public let name: String
    public let handle: String
    public let subtitle: String
    public let isAgent: Bool
}

public enum MentionParser {
    /// Extracts the active `@query` suffix from composer text when the user is typing a mention.
    public static func activeQuery(in text: String) -> (range: Range<String.Index>, query: String)? {
        guard let atIdx = text.lastIndex(where: { $0 == "@" || $0 == "＠" }) else { return nil }
        if atIdx > text.startIndex {
            let prev = text[text.index(before: atIdx)]
            if !prev.isWhitespace && !prev.isNewline && prev != "(" && prev != "（" {
                return nil
            }
        }
        let afterAt = text.index(after: atIdx)
        let query = String(text[afterAt...])
        if query.contains(where: { $0.isWhitespace || $0.isNewline }) || query.count > 32 {
            return nil
        }
        return (atIdx..<text.endIndex, query)
    }

    public static func candidates(
        query: String,
        members: [V2Member],
        agents: [V2Agent],
        excludingUserId: String? = nil
    ) -> [MentionCandidate] {
        let needle = query.lowercased()
        var out: [MentionCandidate] = []
        for agent in agents where agent.canTalk != false {
            let item = MentionCandidate(
                id: "agent:\(agent.id)",
                name: agent.name,
                handle: agent.handle,
                subtitle: agent.role.isEmpty ? "AI 专员" : agent.role,
                isAgent: true
            )
            if needle.isEmpty || item.name.lowercased().contains(needle) || item.handle.lowercased().contains(needle) {
                out.append(item)
            }
        }
        for member in members where member.userId != excludingUserId {
            let item = MentionCandidate(
                id: "user:\(member.userId)",
                name: member.name,
                handle: member.handle,
                subtitle: member.role.displayTitle,
                isAgent: false
            )
            if needle.isEmpty || item.name.lowercased().contains(needle) || item.handle.lowercased().contains(needle) {
                out.append(item)
            }
        }
        return out
    }

    public static func insert(_ candidate: MentionCandidate, into text: String) -> String {
        guard let match = activeQuery(in: text) else {
            let sep = text.isEmpty || text.last?.isWhitespace == true ? "" : " "
            return "\(text)\(sep)@\(candidate.handle) "
        }
        var updated = text
        updated.replaceSubrange(match.range, with: "@\(candidate.handle) ")
        return updated
    }
}

// MARK: - Date Parsing Helper

public enum V2DateParser {
    private static let withFractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let basic: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    public static func parse(_ raw: String) -> Date? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        return withFractional.date(from: trimmed) ?? basic.date(from: trimmed)
    }
}
