import Foundation

// MARK: - 3-Tab Navigation & Filters (ADR-036)

public enum MobileV2Tab: String, CaseIterable, Hashable, Sendable {
    case messages
    case activity
    case me

    public var title: String {
        switch self {
        case .messages: return "消息"
        case .activity: return "工作台"
        case .me: return "团队"
        }
    }

    public var iconName: String {
        switch self {
        case .messages: return "bubble.left.and.bubble.right.fill"
        case .activity: return "square.grid.2x2.fill"
        case .me: return "person.2.fill"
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

public struct V2PlatformBindResponse: Codable, Equatable, Sendable {
    public let ok: Bool
    public let homeId: String
    public let role: WorkspaceRole
    public let issuer: String
    public let subject: String
    public let homeRegistered: Bool
    public let platformSynced: Bool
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

public struct V2AgentAppearance: Codable, Equatable, Hashable, Sendable {
    public let color: String?
    public let eyes: String?
    public let accessory: String?

    public init(color: String? = nil, eyes: String? = nil, accessory: String? = nil) {
        self.color = color
        self.eyes = eyes
        self.accessory = accessory
    }
}

public struct V2TeamMode: Codable, Equatable, Sendable {
    public let memberCount: Int
    public let isPersonal: Bool

    public init(memberCount: Int, isPersonal: Bool) {
        self.memberCount = memberCount
        self.isPersonal = isPersonal
    }
}

public struct V2Agent: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let handle: String
    public let role: String
    public let ownerUserId: String?
    public let canTalk: Bool?
    public let builtin: String?
    public let appearance: V2AgentAppearance?
    public let reportsToAgentId: String?
    public let harnessId: String?
    public let boundProject: String?
    public let personalCodex: Bool?
    public let personalCodexProject: String?

    public init(
        id: String,
        name: String,
        handle: String,
        role: String,
        ownerUserId: String? = nil,
        canTalk: Bool? = nil,
        builtin: String? = nil,
        appearance: V2AgentAppearance? = nil,
        reportsToAgentId: String? = nil,
        harnessId: String? = nil,
        boundProject: String? = nil,
        personalCodex: Bool? = nil,
        personalCodexProject: String? = nil
    ) {
        self.id = id
        self.name = name
        self.handle = handle
        self.role = role
        self.ownerUserId = ownerUserId
        self.canTalk = canTalk
        self.builtin = builtin
        self.appearance = appearance
        self.reportsToAgentId = reportsToAgentId
        self.harnessId = harnessId
        self.boundProject = boundProject
        self.personalCodex = personalCodex
        self.personalCodexProject = personalCodexProject
    }

    public var isPrivateAssistant: Bool {
        handle == "assistant" || handle == "personal" || builtin == "right_hand"
    }

    public var effectiveHarnessId: String? {
        if let hid = harnessId, !hid.isEmpty, hid != "vortocode" {
            return hid
        }
        if personalCodex == true {
            return "codex"
        }
        return nil
    }

    public var effectiveProject: String? {
        if let p = boundProject, !p.isEmpty { return p }
        if let p = personalCodexProject, !p.isEmpty { return p }
        return nil
    }

    public var harnessDisplayName: String? {
        guard let hid = effectiveHarnessId else { return nil }
        return V2HarnessItem.displayName(for: hid)
    }

    public var harnessBadgeText: String? {
        guard let label = harnessDisplayName else { return nil }
        if let proj = effectiveProject {
            return "\(label) · \(proj)"
        }
        return label
    }
}

public struct V2HarnessItem: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let vendor: String
    public let `protocol`: String
    public let status: String
    public let installed: Bool
    public let ready: Bool
    public let model: String?
    public let supportsProjectBinding: Bool?

    public static func displayName(for harnessId: String) -> String {
        switch harnessId {
        case "", "vortocode": return "VortoOne 原生"
        case "codex": return "ChatGPT (Codex)"
        case "claude-code": return "Claude Code"
        case "gemini-cli": return "Gemini CLI"
        case "antigravity": return "Antigravity"
        case "opencode": return "OpenCode"
        case "deepseek-harness": return "DeepSeek"
        case "pi": return "Pi"
        case "qwen-code": return "Qwen Code"
        default: return harnessId
        }
    }

    public static func shortName(for harnessId: String) -> String {
        switch harnessId {
        case "", "vortocode": return "VortoOne"
        case "codex": return "Codex"
        case "claude-code": return "Claude"
        case "gemini-cli": return "Gemini"
        case "antigravity": return "Antigravity"
        case "opencode": return "OpenCode"
        case "deepseek-harness": return "DeepSeek"
        case "pi": return "Pi"
        case "qwen-code": return "Qwen"
        default: return harnessId
        }
    }
}

public struct V2RegisteredProject: Codable, Equatable, Identifiable, Hashable, Sendable {
    public let name: String
    public let repoRoot: String
    public let port: Int

    public var id: String { name }
}

public struct V2ProjectBranch: Codable, Equatable, Identifiable, Hashable, Sendable {
    public let name: String
    public let sha: String
    public let updatedAt: String
    public let subject: String
    public let isDelivery: Bool
    public let isCurrent: Bool

    public var id: String { name }
}

public struct V2ProjectBranchesResponse: Codable, Equatable, Sendable {
    public let currentBranch: String
    public let branches: [V2ProjectBranch]
}

public struct V2ProjectDiffFile: Codable, Equatable, Identifiable, Sendable {
    public let status: String
    public let path: String

    public var id: String { "\(status):\(path)" }
}

public struct V2ProjectDiffResponse: Codable, Equatable, Sendable {
    public let branch: String
    public let base: String
    public let files: [V2ProjectDiffFile]
    public let filesCount: Int
    public let stat: String
    public let diff: String
    public let truncated: Bool
}

public struct V2CrossReviewResponse: Codable, Equatable, Sendable {
    public let ok: Bool
    public let reviewerHarnessId: String
    public let reviewerName: String
    public let branch: String
    public let base: String
    public let filesCount: Int
    public let stat: String
    public let review: String
    public let error: String?
}

public struct V2MergeBranchResponse: Codable, Equatable, Sendable {
    public let ok: Bool
    public let mergedBranch: String
    public let intoBranch: String
    public let commitSha: String
    /// "pull_request"：已推送并开 PR；"local_merge"：仓库没有远端，已在本地合入。旧服务端不返回。
    public let mode: String?
    public let prUrl: String?

    /// 给用户看的一句话：开了 PR 就说 PR，本地合入就说合入。
    public var summary: String {
        if mode == "pull_request" {
            return prUrl.map { "已推送 \(mergedBranch) 并开了 PR：\($0)" } ?? "已推送 \(mergedBranch)，请在网页上开 PR。"
        }
        return "已将 \(mergedBranch) 合入 \(intoBranch)（提交 \(commitSha)）。"
    }
}

public struct V2MainHarnessSessionSummary: Codable, Equatable, Sendable {
    public let active: Bool
    public let turns: Int
    public let updatedAt: String?
}

public struct V2HarnessRoutingRecommended: Codable, Equatable, Sendable {
    public let chatHarness: String
    public let buildHarness: String
    public let reviewHarness: String
}

public struct V2HarnessRoutingPolicy: Codable, Equatable, Sendable {
    public let enabled: Bool
    public let chatHarness: String
    public let buildHarness: String
    public let reviewHarness: String
    public let recommended: V2HarnessRoutingRecommended?
    public let updatedAt: String?
}

public struct V2HarnessesResponse: Codable, Equatable, Sendable {
    public let harnesses: [V2HarnessItem]
    public let mainHarness: String?
    public let mainHarnessSessions: [String: V2MainHarnessSessionSummary]?
    public let routing: V2HarnessRoutingPolicy?
    public let projects: [V2RegisteredProject]?
}

public struct V2MainHarnessResponse: Codable, Equatable, Sendable {
    public let mainHarness: String
}

public struct V2ResetMainHarnessSessionResponse: Codable, Equatable, Sendable {
    public let ok: Bool
    public let reset: [String]
    public let mainHarnessSessions: [String: V2MainHarnessSessionSummary]
}

public struct V2HarnessQuotaWindow: Codable, Equatable, Sendable {
    public let label: String
    public let durationMinutes: Int?
    public let remainingPercent: Double?
    public let resetsAt: Int?
}

public struct V2HarnessBalanceEntry: Codable, Equatable, Sendable {
    public let currency: String
    public let totalBalance: String
    public let grantedBalance: String
    public let toppedUpBalance: String
}

public struct V2HarnessBalanceInfo: Codable, Equatable, Sendable {
    public let isAvailable: Bool
    public let entries: [V2HarnessBalanceEntry]
}

public struct V2HarnessQuotaItem: Codable, Equatable, Identifiable, Sendable {
    public let harnessId: String
    public let name: String
    public let vendor: String
    public let ready: Bool
    public let status: String
    public let source: String
    public let windows: [V2HarnessQuotaWindow]
    public let balance: V2HarnessBalanceInfo?
    public let turnsToday: Int
    public let turnsTotal: Int
    public let inputTokensToday: Int
    public let outputTokensToday: Int
    public let costUsdToday: Double
    public let lastUsedAt: String?
    public let lastRateLimitedAt: String?
    public let quotaFetchedAt: String?
    public let noteZh: String
    public let noteEn: String
    public let probeError: String?

    public var id: String { harnessId }
}

public struct V2HarnessQuotaAlert: Codable, Equatable, Identifiable, Sendable {
    public let harnessId: String
    public let name: String
    public let severity: String
    public let resetsAt: Int?
    public let messageZh: String
    public let messageEn: String

    public var id: String { harnessId }
}

public struct V2HarnessQuotaRecovery: Codable, Equatable, Identifiable, Sendable {
    public let harnessId: String
    public let name: String
    public let recoveredAt: String
    public let messageZh: String
    public let messageEn: String

    public var id: String { "\(harnessId)-\(recoveredAt)" }
}

public struct V2HarnessQuotasResponse: Codable, Equatable, Sendable {
    public let updatedAt: String
    public let items: [V2HarnessQuotaItem]
    public let alerts: [V2HarnessQuotaAlert]?
    public let recovered: [V2HarnessQuotaRecovery]?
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
    public let teamMode: V2TeamMode?

    public init(
        dms: [V2DirectMessage],
        channels: [V2Channel],
        members: [V2Member],
        agents: [V2Agent],
        agentStatus: [V2AgentStatus],
        teamMode: V2TeamMode? = nil
    ) {
        self.dms = dms
        self.channels = channels
        self.members = members
        self.agents = agents
        self.agentStatus = agentStatus
        self.teamMode = teamMode
    }

    public var isPersonalWorkspace: Bool {
        teamMode?.isPersonal ?? (members.count <= 1)
    }

    public static let empty = V2Conversations(
        dms: [],
        channels: [],
        members: [],
        agents: [],
        agentStatus: [],
        teamMode: nil
    )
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

    /// 结构化研讨的研讨卡、拍板卡（ADR-038 第 6 步）：`meta.specCard = {kind: "discussion"|"memo", id: "dsc_…"}`。
    public var discussionCard: V2DiscussionCardRef? {
        V2DiscussionCardRef(meta: meta)
    }

    /// 话题目标的拍板卡、交付卡（ADR-038 第 7 步）：`meta.missionDecision|missionDelivery = {missionId, id}`。
    public var goalCard: V2GoalCardRef? {
        V2GoalCardRef(meta: meta)
    }

    public var personalProxy: V2PersonalProxyReply? {
        guard author.type == "agent", let fields = meta?["personalProxy"]?.objectValue,
              let userId = fields["onBehalfOfUserId"]?.stringValue, !userId.isEmpty,
              author.id == "personal-proxy:\(userId)",
              let source = fields["source"]?.objectValue,
              source["channelId"]?.stringValue == channelId,
              let messageId = source["messageId"]?.stringValue, !messageId.isEmpty
        else { return nil }
        return V2PersonalProxyReply(
            onBehalfOfUserId: userId,
            onBehalfOfName: fields["onBehalfOfName"]?.stringValue,
            sourceMessageId: messageId
        )
    }
}

public struct V2PersonalProxyReply: Equatable, Sendable {
    public let onBehalfOfUserId: String
    public let onBehalfOfName: String?
    public let sourceMessageId: String
}

// MARK: - Topic goals (ADR-038 step 7)

public struct V2GoalCardRef: Equatable, Hashable, Sendable {
    public let missionId: String
    public let id: String
    /// 交付卡；否则是拍板卡。
    public let isDelivery: Bool

    public init?(meta: [String: AnyJSON]?) {
        let delivery = meta?["missionDelivery"]?.objectValue
        guard let card = delivery ?? meta?["missionDecision"]?.objectValue,
              let missionId = card["missionId"]?.stringValue, V2GoalCardRef.isSafeId(missionId),
              let id = card["id"]?.stringValue, V2GoalCardRef.isSafeId(id)
        else { return nil }
        self.missionId = missionId
        self.id = id
        self.isDelivery = delivery != nil
    }

    /// 和网关同一个口径：字母、数字、下划线、连字符，最长 80。
    public static func isSafeId(_ id: String) -> Bool {
        !id.isEmpty && id.count <= 80 && id.unicodeScalars.allSatisfy {
            CharacterSet.alphanumerics.contains($0) && $0.isASCII || $0 == "_" || $0 == "-"
        }
    }
}

public struct V2GoalPending: Codable, Equatable, Sendable {
    public let decisions: Int?
    public let provisional: Int?
    public let deliveries: Int?
}

public struct V2Goal: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let threadId: String?
    public let channelId: String?
    public let agentId: String?
    public let title: String
    public let goal: String?
    /// proposed / active / paused / awaiting_close / done / canceled
    public let status: String
    public let plan: V2MissionPlan?
    public let pending: V2GoalPending?
    public let runningTasks: Int?
    public let openQuestion: String?
    public let closeReason: String?
    /// 拍板人（所有者、设目标的人、被点名的「决定」成员）：能开始、暂停、拍板和验收。
    public let canAct: Bool?

    public var mayAct: Bool { canAct == true }
    public var isOpen: Bool { ["proposed", "active", "paused", "awaiting_close"].contains(status) }

    /// agent 还在做这一步时要隔一会儿再取（没有推送事件）；停着、收尾了就不再取。
    public var needsRefresh: Bool { status == "active" }

    public var statusLabel: String {
        switch status {
        case "proposed": return "还没开始"
        case "active": return (runningTasks ?? 0) > 0 ? "正在推进" : "推进中"
        case "paused": return "已暂停"
        case "awaiting_close": return "等收尾"
        case "done": return "已完成"
        case "canceled": return "已取消"
        default: return status
        }
    }

    public var progressFraction: Double {
        guard let plan, plan.total > 0 else { return 0 }
        return min(1.0, max(0.0, Double(plan.done) / Double(plan.total)))
    }

    /// 在等拍板人的事：拍板、确认 agent 先做了的决定、验收。
    public var waitingCount: Int {
        (pending?.decisions ?? 0) + (pending?.provisional ?? 0) + (pending?.deliveries ?? 0)
    }
}

public struct V2GoalDecision: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let question: String
    public let options: [String]
    public let recommendation: String?
    public let why: String?
    public let impact: String?
    public let blocking: Bool
    /// pending / provisional / taken
    public let status: String
    public let chosen: String?
    public let chosenBy: String?
}

public struct V2GoalCheckItem: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let text: String
    public let checkedBy: [String]
}

public struct V2GoalDelivery: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let summary: String
    public let checklist: [V2GoalCheckItem]
    /// pending / accepted / changes_requested / superseded
    public let status: String
    public let note: String?
    public let decidedBy: String?
}

/// `GET /api/mobile/v2/goal`：话题目标连同拍板卡、交付卡；话题还没设目标时 `mission` 为空。
public struct V2GoalView: Codable, Equatable, Sendable {
    public let mission: V2Goal?
    public let decisions: [V2GoalDecision]
    public let deliveries: [V2GoalDelivery]

    public init(mission: V2Goal?, decisions: [V2GoalDecision] = [], deliveries: [V2GoalDelivery] = []) {
        self.mission = mission
        self.decisions = decisions
        self.deliveries = deliveries
    }

    public func decision(_ id: String) -> V2GoalDecision? { decisions.first { $0.id == id } }
    public func delivery(_ id: String) -> V2GoalDelivery? { deliveries.first { $0.id == id } }
}

// MARK: - Structured discussions (ADR-038 step 6)

public struct V2DiscussionCardRef: Equatable, Hashable, Sendable {
    public let id: String
    /// 拍板卡（备忘与选项）；否则是研讨卡（进度）。
    public let isMemo: Bool

    public init?(meta: [String: AnyJSON]?) {
        guard let card = meta?["specCard"]?.objectValue,
              let kind = card["kind"]?.stringValue, kind == "discussion" || kind == "memo",
              let id = card["id"]?.stringValue, V2DiscussionCardRef.isDiscussionId(id)
        else { return nil }
        self.id = id
        self.isMemo = kind == "memo"
    }

    static func isDiscussionId(_ id: String) -> Bool {
        guard id.hasPrefix("dsc_"), id.count == 36 else { return false }
        return id.dropFirst(4).allSatisfy { ("0"..."9").contains($0) || ("a"..."f").contains($0) }
    }
}

public struct V2DiscussionAuthor: Codable, Equatable, Hashable, Sendable {
    public let handle: String
    /// waiting / running / done / failed
    public let state: String
    public let error: String?

    public var stateLabel: String {
        switch state {
        case "done": return "交了"
        case "failed": return "没交"
        default: return "在写"
        }
    }
}

public struct V2DiscussionOption: Codable, Equatable, Hashable, Sendable {
    public let title: String
    public let summary: String
    public let pros: String?
    public let cons: String?
    public let sources: [Int]
}

public struct V2DiscussionMemo: Codable, Equatable, Hashable, Sendable {
    public let options: [V2DiscussionOption]
    public let disagreements: String?
    public let questions: [String]?
    public let recommend: Int?
    public let recommendReason: String?

    enum CodingKeys: String, CodingKey {
        case options, disagreements, questions, recommend
        case recommendReason = "recommend_reason"
    }
}

public struct V2Discussion: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    /// drafting / critiquing / responding / summarizing / deciding / decided / stopped / failed
    public let state: String
    public let round: Int
    public let rounds: Int
    public let question: String
    public let initiator: String
    public let authors: [V2DiscussionAuthor]
    public let critic: String
    public let summarizer: String
    public let calls: Int
    public let maxCalls: Int
    public let threadId: String?
    public let memo: V2DiscussionMemo?
    public let choice: Int?
    public let note: String?
    public let reason: String?
    public let decidedBy: String?
    public let decidedAt: String?
    /// 所有者或发起研讨的成员，研讨还没结束。
    public let canStop: Bool
    /// 所有者或发起研讨的成员，备忘在等拍板。
    public let canDecide: Bool

    public var isOpen: Bool {
        ["drafting", "critiquing", "responding", "summarizing", "deciding"].contains(state)
    }

    /// 还在进行时要隔一会儿再取（没有推送事件）；结束了就不再取。
    public var needsRefresh: Bool { isOpen }

    public var stateLabel: String {
        let lap = rounds > 1 ? "（第 \(round)/\(rounds) 轮）" : ""
        switch state {
        case "drafting": return "作者各自写方案"
        case "critiquing": return "红队挑刺" + lap
        case "responding": return "作者回应" + lap
        case "summarizing": return "汇总决策备忘"
        case "deciding": return "等拍板"
        case "decided": return "已拍板"
        case "stopped": return "已停止"
        default: return "停下了"
        }
    }

    /// 选项出自哪几份方案：「方案 1（@pm）、方案 2」。
    public func sourcesLabel(_ option: V2DiscussionOption) -> String {
        option.sources.map { number in
            let handle = number >= 1 && number <= authors.count ? authors[number - 1].handle : ""
            return handle.isEmpty ? "方案 \(number)" : "方案 \(number)（@\(handle)）"
        }.joined(separator: "、")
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

public struct V2NotificationRequest: Codable, Equatable, Sendable {
    public let kind: String
    public let state: String
}

public struct V2Notification: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let kind: String
    public let waiting: Bool
    public let actors: [V2NotificationActor]
    public let count: Int
    public let source: V2NotificationSource
    public let latest: V2NotificationLatest
    public let request: V2NotificationRequest?
    public var readAt: String?
    public let doneAt: String?
    public let createdAt: String
    public let updatedAt: String

    public var isUnread: Bool { readAt == nil }
    public var parsedDate: Date? { V2DateParser.parse(updatedAt) ?? V2DateParser.parse(createdAt) }
    public var targetChannelId: String? { source.channelId ?? source.dmId }
    public var isWorkWaiting: Bool {
        ["mission_decision", "mission_delivery", "mission_blocked", "work_blocked", "work_review"].contains(kind)
    }

    public var headline: String {
        let requestLabel: String?
        switch kind {
        case "mission_decision": requestLabel = "等你决定"
        case "mission_delivery": requestLabel = "等你验收"
        case "mission_blocked": requestLabel = "需要检查阻塞来源"
        case "work_blocked": requestLabel = "工作遇到阻碍"
        case "work_review": requestLabel = "等你复核"
        default:
            switch (request?.state, request?.kind) {
        case ("answered", _): requestLabel = "我的助理已代答"
        case ("pending", "decision"): requestLabel = "需要我决定"
        case ("pending", _), ("accepted", _): requestLabel = "有人在等我"
        default: requestLabel = nil
            }
        }
        if let requestLabel {
            if let title = latest.title, !title.isEmpty { return "\(requestLabel) · \(title)" }
            return requestLabel
        }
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
    public let counts: [String: Int]?

    private enum CodingKeys: String, CodingKey { case items, nextCursor, counts }

    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        items = try values.decode([V2Notification].self, forKey: .items)
        counts = try values.decodeIfPresent([String: Int].self, forKey: .counts)
        if let text = try? values.decode(String.self, forKey: .nextCursor) {
            nextCursor = Int(text)
        } else {
            nextCursor = try values.decodeIfPresent(Int.self, forKey: .nextCursor)
        }
    }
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

// MARK: - 管理员只读（ADR-039 第 4 步）：用量与团队审计，服务端按权限项判断

/// 一个人这个月的用量（`GET /api/mobile/v2/usage?view=people`，与电脑上「用量」页同一份数据）。
public struct V2UsagePerson: Codable, Equatable, Identifiable, Sendable {
    public let userId: String
    public let name: String?
    public let owner: Bool
    public let runs: Int
    public let costUsd: Double
    public var id: String { userId }
}

public struct V2UsagePeople: Codable, Equatable, Sendable {
    public let month: String
    public let totalUsd: Double
    public let people: [V2UsagePerson]
}

/// 团队审计的一行（`GET /api/mobile/v2/audit`）。手机上只有管理动作：谁、做了什么、对什么、结果。
public struct V2AuditRow: Codable, Equatable, Identifiable, Sendable {
    public struct Party: Codable, Equatable, Sendable {
        public let type: String
        public let id: String?
        public let name: String?
    }

    public let id: String
    public let at: String
    public let action: String
    public let actor: Party
    public let target: Party?
    public let outcome: String?
}

extension V2AuditRow {
    /// 动作的中文说法，与电脑上审计页同一套（`audit.change`：专门的说法优先，否则「动词 + 对象」）。
    public var actionText: String {
        if let special = Self.special[action] { return special }
        let parts = action.split(separator: ".", maxSplits: 1).map(String.init)
        guard parts.count == 2 else { return action }
        let verb = Self.verbs[parts[1].components(separatedBy: "_").first ?? parts[1]] ?? Self.verbs["other"]!
        let area = Self.areas[parts[0]] ?? Self.areas["other"]!
        return verb + area
    }

    static let special: [String: String] = [
        "member.joined": "加入了工作区", "member.left": "离开了工作区",
        "member.role_changed": "更改了一位成员的角色", "member.password_link": "为成员生成了新密码链接",
        "member.phone_removed": "移除了一位成员的手机", "role.permission_set": "更改了一个身份组的权限",
    ]
    static let verbs: [String: String] = [
        "created": "创建了", "deleted": "删除了", "updated": "更新了", "changed": "更改了", "connected": "连接了",
        "disconnected": "断开了", "removed": "移除了", "started": "启动了", "stopped": "停止了", "renamed": "重命名了",
        "moved": "移动了", "declined": "拒绝了", "approved": "批准了", "rejected": "退回了", "accepted": "验收了",
        "forwarded": "转交了", "pushed": "推送了", "sent": "发送了", "resent": "重新发送了", "revoked": "吊销了",
        "reports": "更改了", "role": "更改了", "change": "退回了", "shown": "查看了", "other": "更改了",
    ]
    static let areas: [String: String] = [
        "routine": "一项例行工作", "wiki": "一个 Wiki 页面", "channel": "一个频道", "agent": "一个智能体",
        "connector": "一个连接器", "secret": "一项机密信息", "organization": "工作区", "member": "一位成员",
        "invitation": "一个邀请", "role": "一个身份组", "credential": "一个 AI 密钥", "spec": "一份规格书",
        "delivery": "一次交付", "mail_account": "一个邮箱账号", "mail": "一封邮件", "other": "工作区",
    ]
}

public struct V2AuditPage: Codable, Equatable, Sendable {
    public let rows: [V2AuditRow]
    public let next: String?
}

public struct V2InvitationResponse: Codable, Equatable, Sendable {
    public let url: String?
    public let id: String?
    public let expiresAt: String?
    public let platformCode: String?
    public let platformJoinUrl: String?
    public let platformDeepLink: String?
}

// MARK: - Attachments, Workbench, Deliverable Reader & Offline Cache

public struct V2AttachmentRef: Codable, Equatable, Hashable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let mimeType: String?
    public let size: Int?
    public let kind: String?

    enum CodingKeys: String, CodingKey {
        case id, name, filename, title, mimeType, size, kind
    }

    public init(id: String, name: String, mimeType: String? = nil, size: Int? = nil, kind: String? = nil) {
        self.id = id
        self.name = name
        self.mimeType = mimeType
        self.size = size
        self.kind = kind
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        name = (try? c.decode(String.self, forKey: .name))
            ?? (try? c.decode(String.self, forKey: .filename))
            ?? (try? c.decode(String.self, forKey: .title))
            ?? id
        mimeType = try? c.decode(String.self, forKey: .mimeType)
        size = try? c.decode(Int.self, forKey: .size)
        kind = try? c.decode(String.self, forKey: .kind)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encode(name, forKey: .name)
        try c.encodeIfPresent(mimeType, forKey: .mimeType)
        try c.encodeIfPresent(size, forKey: .size)
    }

    public var isImage: Bool {
        if let mime = mimeType?.lowercased(), mime.hasPrefix("image/") { return true }
        let ext = (name as NSString).pathExtension.lowercased()
        return ["png", "jpg", "jpeg", "webp", "heic"].contains(ext)
    }

    public var formattedSize: String {
        guard let size, size > 0 else { return "" }
        if size < 1024 { return "\(size) B" }
        if size < 1024 * 1024 { return "\(max(1, size / 1024)) KB" }
        return String(format: "%.1f MB", Double(size) / (1024.0 * 1024.0))
    }
}

public enum V2MessageAttachmentParser {
    private static let pattern = try? NSRegularExpression(
        pattern: #"\[(?:📎\s*)?([^\]]+)\]\(vorto-artifact://([A-Za-z0-9_.\-%]+)\)"#,
        options: []
    )

    public static func parse(_ rawBody: String) -> (cleanBody: String, attachments: [V2AttachmentRef]) {
        guard let regex = pattern, rawBody.contains("vorto-artifact://") else {
            return (rawBody, [])
        }
        let ns = rawBody as NSString
        let matches = regex.matches(in: rawBody, range: NSRange(location: 0, length: ns.length))
        guard !matches.isEmpty else { return (rawBody, []) }

        var attachments: [V2AttachmentRef] = []
        var cleaned = rawBody
        for match in matches.reversed() {
            if match.numberOfRanges >= 3 {
                let label = ns.substring(with: match.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
                let rawId = ns.substring(with: match.range(at: 2))
                let decodedId = rawId.removingPercentEncoding ?? rawId
                attachments.insert(V2AttachmentRef(id: decodedId, name: label.isEmpty ? decodedId : label), at: 0)
            }
            if let range = Range(match.range, in: cleaned) {
                cleaned.removeSubrange(range)
            }
        }
        cleaned = cleaned
            .replacingOccurrences(of: "\n\n\n", with: "\n\n")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return (cleaned, attachments)
    }
}

public struct V2PendingOutboxMessage: Codable, Equatable, Identifiable, Sendable {
    public let clientId: String
    public let channelId: String
    public let body: String
    public let threadId: String?
    public let replyTo: String?
    public let attachments: [V2AttachmentRef]
    public let createdAt: Date
    public var lastError: String?

    public var id: String { clientId }

    public init(
        clientId: String,
        channelId: String,
        body: String,
        threadId: String? = nil,
        replyTo: String? = nil,
        attachments: [V2AttachmentRef] = [],
        createdAt: Date = Date(),
        lastError: String? = nil
    ) {
        self.clientId = clientId
        self.channelId = channelId
        self.body = body
        self.threadId = threadId
        self.replyTo = replyTo
        self.attachments = attachments
        self.createdAt = createdAt
        self.lastError = lastError
    }
}

public struct V2WorkingRun: Codable, Equatable, Identifiable, Sendable {
    public let runId: String
    public let agentId: String?
    public let agentName: String?
    public let channelId: String?
    public let status: String
    public let detail: String?
    public let summary: String?
    public let startedAt: String?

    public var id: String { runId }

    enum CodingKeys: String, CodingKey {
        case runId, id, agentId, agentName, channelId, status, detail, summary, title, startedAt
    }

    public init(
        runId: String,
        agentId: String? = nil,
        agentName: String? = nil,
        channelId: String? = nil,
        status: String = "running",
        detail: String? = nil,
        summary: String? = nil,
        startedAt: String? = nil
    ) {
        self.runId = runId
        self.agentId = agentId
        self.agentName = agentName
        self.channelId = channelId
        self.status = status
        self.detail = detail
        self.summary = summary
        self.startedAt = startedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runId = (try? c.decode(String.self, forKey: .runId))
            ?? (try? c.decode(String.self, forKey: .id))
            ?? UUID().uuidString
        agentId = try? c.decode(String.self, forKey: .agentId)
        agentName = try? c.decode(String.self, forKey: .agentName)
        channelId = try? c.decode(String.self, forKey: .channelId)
        status = (try? c.decode(String.self, forKey: .status)) ?? "running"
        detail = (try? c.decode(String.self, forKey: .detail))
            ?? (try? c.decode(String.self, forKey: .title))
        summary = try? c.decode(String.self, forKey: .summary)
        startedAt = try? c.decode(String.self, forKey: .startedAt)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(runId, forKey: .runId)
        try c.encodeIfPresent(agentId, forKey: .agentId)
        try c.encodeIfPresent(agentName, forKey: .agentName)
        try c.encodeIfPresent(channelId, forKey: .channelId)
        try c.encode(status, forKey: .status)
        try c.encodeIfPresent(detail, forKey: .detail)
        try c.encodeIfPresent(summary, forKey: .summary)
        try c.encodeIfPresent(startedAt, forKey: .startedAt)
    }

    public var displaySubtitle: String {
        let text = detail ?? summary ?? ""
        return text.isEmpty ? "正在执行任务…" : text
    }
}

public struct V2MissionPlanItem: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let title: String
    public let status: String
}

public struct V2MissionPlan: Codable, Equatable, Sendable {
    public let version: Int?
    public let done: Int
    public let total: Int
    public let doing: Int?
    public let waiting: Int?
    public let items: [V2MissionPlanItem]?
}

public struct V2MissionSummary: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let title: String
    public let goal: String?
    public let status: String
    public let agentId: String?
    public let channelId: String?
    public let threadId: String?
    public let plan: V2MissionPlan?
    public let runningTasks: Int?
    public let createdAt: String?
    public let startedAt: String?

    public var statusLabel: String {
        switch status {
        case "waiting_you", "awaiting_close": return "等你确认"
        case "active": return "推进中"
        case "paused": return "已暂停"
        case "proposed": return "待启动"
        case "done": return "已完成"
        default: return status
        }
    }

    public var progressFraction: Double {
        guard let plan, plan.total > 0 else { return 0 }
        return min(1.0, max(0.0, Double(plan.done) / Double(plan.total)))
    }
}

public struct V2MissionCounts: Codable, Equatable, Sendable {
    public let active: Int
    public let waitingYou: Int
    public let closed: Int

    public static let zero = V2MissionCounts(active: 0, waitingYou: 0, closed: 0)
}

public struct V2ProposalItem: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let title: String
    public let summary: String?
    public let status: String?
    public let agentId: String?
    public let createdAt: String?

    enum CodingKeys: String, CodingKey {
        case id, title, text, proposedText, summary, reason, status, agentId, createdAt
    }

    public init(id: String, title: String, summary: String? = nil, status: String? = "pending", agentId: String? = nil, createdAt: String? = nil) {
        self.id = id
        self.title = title
        self.summary = summary
        self.status = status
        self.agentId = agentId
        self.createdAt = createdAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decode(String.self, forKey: .id)) ?? UUID().uuidString
        title = (try? c.decode(String.self, forKey: .title))
            ?? (try? c.decode(String.self, forKey: .summary))
            ?? "团队背景更新提议"
        summary = (try? c.decode(String.self, forKey: .proposedText))
            ?? (try? c.decode(String.self, forKey: .text))
            ?? (try? c.decode(String.self, forKey: .reason))
        status = try? c.decode(String.self, forKey: .status)
        agentId = try? c.decode(String.self, forKey: .agentId)
        createdAt = try? c.decode(String.self, forKey: .createdAt)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encode(title, forKey: .title)
        try c.encodeIfPresent(summary, forKey: .summary)
        try c.encodeIfPresent(status, forKey: .status)
        try c.encodeIfPresent(agentId, forKey: .agentId)
        try c.encodeIfPresent(createdAt, forKey: .createdAt)
    }
}

public struct V2RoutineItem: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let schedule: String?
    public let agentId: String?
    public let agentName: String?
    public let enabled: Bool?
    public let nextRunAt: String?
    public let lastRunAt: String?

    enum CodingKeys: String, CodingKey {
        case id, name, title, schedule, scheduleLabel, agentId, agentName, enabled, active, nextRunAt, lastRunAt
    }

    public init(
        id: String,
        name: String,
        schedule: String? = nil,
        agentId: String? = nil,
        agentName: String? = nil,
        enabled: Bool? = true,
        nextRunAt: String? = nil,
        lastRunAt: String? = nil
    ) {
        self.id = id
        self.name = name
        self.schedule = schedule
        self.agentId = agentId
        self.agentName = agentName
        self.enabled = enabled
        self.nextRunAt = nextRunAt
        self.lastRunAt = lastRunAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decode(String.self, forKey: .id)) ?? UUID().uuidString
        name = (try? c.decode(String.self, forKey: .name))
            ?? (try? c.decode(String.self, forKey: .title))
            ?? "例行工作"
        schedule = (try? c.decode(String.self, forKey: .scheduleLabel))
            ?? (try? c.decode(String.self, forKey: .schedule))
        agentId = try? c.decode(String.self, forKey: .agentId)
        agentName = try? c.decode(String.self, forKey: .agentName)
        enabled = (try? c.decode(Bool.self, forKey: .enabled))
            ?? (try? c.decode(Bool.self, forKey: .active))
        nextRunAt = try? c.decode(String.self, forKey: .nextRunAt)
        lastRunAt = try? c.decode(String.self, forKey: .lastRunAt)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encode(name, forKey: .name)
        try c.encodeIfPresent(schedule, forKey: .schedule)
        try c.encodeIfPresent(agentId, forKey: .agentId)
        try c.encodeIfPresent(agentName, forKey: .agentName)
        try c.encodeIfPresent(enabled, forKey: .enabled)
        try c.encodeIfPresent(nextRunAt, forKey: .nextRunAt)
        try c.encodeIfPresent(lastRunAt, forKey: .lastRunAt)
    }
}

public struct V2ArtifactSummary: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let title: String
    public let kind: String
    public let updatedAt: String?
    public let createdAt: String?
    public let version: Int?

    public var kindLabel: String {
        switch kind.lowercased() {
        case "document", "markdown": return "文档"
        case "table": return "表格"
        case "html": return "报告"
        case "file": return "文件"
        default: return "交付物"
        }
    }

    public var parsedDate: Date? {
        updatedAt.flatMap(V2DateParser.parse) ?? createdAt.flatMap(V2DateParser.parse)
    }
}

public struct V2WikiPageSummary: Codable, Equatable, Identifiable, Sendable {
    public let slug: String
    public let title: String
    public let folder: String?
    public let updatedAt: String?
    public let pinned: Bool?

    public var id: String { slug }

    enum CodingKeys: String, CodingKey {
        case slug, id, title, folder, updatedAt, updated, pinned
    }

    public init(slug: String, title: String, folder: String? = nil, updatedAt: String? = nil, pinned: Bool? = nil) {
        self.slug = slug
        self.title = title
        self.folder = folder
        self.updatedAt = updatedAt
        self.pinned = pinned
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        slug = (try? c.decode(String.self, forKey: .slug))
            ?? (try? c.decode(String.self, forKey: .id))
            ?? UUID().uuidString
        title = (try? c.decode(String.self, forKey: .title)) ?? slug
        folder = try? c.decode(String.self, forKey: .folder)
        updatedAt = (try? c.decode(String.self, forKey: .updatedAt))
            ?? (try? c.decode(String.self, forKey: .updated))
        pinned = try? c.decode(Bool.self, forKey: .pinned)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(slug, forKey: .slug)
        try c.encode(title, forKey: .title)
        try c.encodeIfPresent(folder, forKey: .folder)
        try c.encodeIfPresent(updatedAt, forKey: .updatedAt)
        try c.encodeIfPresent(pinned, forKey: .pinned)
    }

    public var parsedDate: Date? {
        updatedAt.flatMap(V2DateParser.parse)
    }
}

public struct V2Workbench: Codable, Equatable, Sendable {
    public let teamMode: V2TeamMode?
    public let workingRuns: [V2WorkingRun]
    public let missions: [V2MissionSummary]
    public let missionCounts: V2MissionCounts?
    public let proposals: [V2ProposalItem]
    public let routines: [V2RoutineItem]
    public let artifacts: [V2ArtifactSummary]
    public let wikiPages: [V2WikiPageSummary]

    public init(
        teamMode: V2TeamMode? = nil,
        workingRuns: [V2WorkingRun] = [],
        missions: [V2MissionSummary] = [],
        missionCounts: V2MissionCounts? = nil,
        proposals: [V2ProposalItem] = [],
        routines: [V2RoutineItem] = [],
        artifacts: [V2ArtifactSummary] = [],
        wikiPages: [V2WikiPageSummary] = []
    ) {
        self.teamMode = teamMode
        self.workingRuns = workingRuns
        self.missions = missions
        self.missionCounts = missionCounts
        self.proposals = proposals
        self.routines = routines
        self.artifacts = artifacts
        self.wikiPages = wikiPages
    }

    public static let empty = V2Workbench()
}

public enum V2DocumentKind: String, Codable, Hashable, Sendable {
    case artifact
    case wiki
    case mission
}

public struct V2DocumentRequest: Identifiable, Hashable, Sendable {
    public let kind: V2DocumentKind
    public let id: String
    public let titleHint: String

    public init(kind: V2DocumentKind, id: String, titleHint: String = "") {
        self.kind = kind
        self.id = id
        self.titleHint = titleHint
    }
}

public struct V2DocumentDetail: Codable, Equatable, Identifiable, Sendable {
    public let id: String
    public let kind: V2DocumentKind
    public let artifactKind: String?
    public let title: String
    public let subtitle: String?
    public let mimeType: String?
    public let size: Int?
    public let markdown: String?
    public let html: String?
    public let tableColumns: [String]?
    public let tableRows: [[String]]?
    public let updatedAt: String?
    public let authorName: String?
    public let imagePreviewable: Bool?
    public let downloadable: Bool?
}

public struct V2WorkspaceCacheSnapshot: Codable, Equatable, Sendable {
    public let savedAt: Date
    public let bootstrap: V2Bootstrap?
    public let conversations: V2Conversations
    public let workbench: V2Workbench
    public let notifications: [V2Notification]
    public let approvals: [V2Approval]
    public let messagesByChannel: [String: [V2Message]]
    public let pendingOutbox: [V2PendingOutboxMessage]

    public init(
        savedAt: Date = Date(),
        bootstrap: V2Bootstrap? = nil,
        conversations: V2Conversations = .empty,
        workbench: V2Workbench = .empty,
        notifications: [V2Notification] = [],
        approvals: [V2Approval] = [],
        messagesByChannel: [String: [V2Message]] = [:],
        pendingOutbox: [V2PendingOutboxMessage] = []
    ) {
        self.savedAt = savedAt
        self.bootstrap = bootstrap
        self.conversations = conversations
        self.workbench = workbench
        self.notifications = notifications
        self.approvals = approvals
        self.messagesByChannel = messagesByChannel
        self.pendingOutbox = pendingOutbox
    }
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
    case notificationRemoved(id: String)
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
            case "notification.removed":
                if let id = event["id"] as? String {
                    return .notificationRemoved(id: id)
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
    public let appearance: V2AgentAppearance?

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
        busyDetail: String?,
        appearance: V2AgentAppearance? = nil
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
        self.appearance = appearance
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
                if status?.isBusy == true {
                    subtitle = status?.detail ?? "正在思考…"
                } else if let harnessName = agent?.harnessDisplayName {
                    subtitle = "私人助理 · \(harnessName)"
                } else {
                    subtitle = "你的私人助理"
                }
            } else if let agent {
                if let badge = agent.harnessBadgeText {
                    subtitle = badge
                } else {
                    subtitle = agent.role.isEmpty ? "@\(agent.handle)" : agent.role
                }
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
                busyDetail: status?.detail,
                appearance: agent?.appearance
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
