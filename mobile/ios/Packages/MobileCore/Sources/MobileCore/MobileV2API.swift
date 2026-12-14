import Foundation

public enum MobileV2APIError: LocalizedError, Equatable, Sendable {
    case invalidOrigin
    case unauthorized(String)
    case forbidden(String)
    case rateLimited(String)
    case serverError(Int, String)
    case network(String)
    case decoding(String)

    public var errorDescription: String? {
        switch self {
        case .invalidOrigin: return "服务器地址格式无效"
        case .unauthorized(let msg): return msg.isEmpty ? "登录已过期，请重新登录" : msg
        case .forbidden(let msg): return msg.isEmpty ? "当前账号没有执行该操作的权限" : msg
        case .rateLimited(let msg): return msg.isEmpty ? "请求过于频繁，请稍后再试" : msg
        case .serverError(_, let msg): return msg.isEmpty ? "服务端暂时不可用" : msg
        case .network(let msg): return msg.isEmpty ? "网络连接失败，请检查网络" : msg
        case .decoding(let msg): return "数据解析失败：\(msg)"
        }
    }
}

public protocol MobileV2Transport: Sendable {
    func data(for request: URLRequest) async throws -> (Data, URLResponse)
}

extension URLSession: MobileV2Transport {}

/// ADR-036 Mobile Gateway v2 REST + Thin Platform 客户端。
public final class MobileV2API: Sendable {
    public let transport: MobileV2Transport

    public init(transport: MobileV2Transport = URLSession.shared) {
        self.transport = transport
    }

    // MARK: - Discovery & Auth

    public func discovery(origin: String) async throws -> V2Discovery {
        try await request(origin: origin, method: "GET", path: "/api/mobile/v2/discovery")
    }

    public func exchangeAssertion(
        origin: String,
        assertion: String,
        inviteToken: String? = nil,
        displayName: String? = nil,
        deviceName: String = "iPhone"
    ) async throws -> V2SessionResponse {
        struct Body: Encodable {
            let assertion: String
            let inviteToken: String?
            let displayName: String?
            let deviceName: String
            let platform: String
        }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/session/exchange",
            body: Body(
                assertion: assertion,
                inviteToken: inviteToken,
                displayName: displayName,
                deviceName: deviceName,
                platform: "ios"
            )
        )
    }

    public func signInEmail(
        origin: String,
        email: String,
        password: String,
        deviceName: String = "iPhone"
    ) async throws -> V2SessionResponse {
        struct Body: Encodable {
            let email: String
            let password: String
            let deviceName: String
            let platform: String
        }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/session/email",
            body: Body(email: email, password: password, deviceName: deviceName, platform: "ios")
        )
    }

    public func exchangeOwnerToken(
        origin: String,
        oneTimeToken: String? = nil,
        nativeSessionToken: String? = nil,
        deviceName: String = "iPhone"
    ) async throws -> V2SessionResponse {
        struct Body: Encodable {
            let oneTimeToken: String?
            let nativeSessionToken: String?
            let deviceName: String
            let platform: String
        }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/session/owner-token",
            body: Body(
                oneTimeToken: oneTimeToken,
                nativeSessionToken: nativeSessionToken,
                deviceName: deviceName,
                platform: "ios"
            )
        )
    }

    public func logout(origin: String, token: String) async throws {
        let _: OkResponse = try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/session/logout",
            token: token
        )
    }

    public func bindPlatformAccount(
        origin: String,
        token: String,
        assertion: String,
        platformAccessToken: String? = nil,
        publicEndpoint: String? = nil,
        homeName: String? = nil
    ) async throws -> V2PlatformBindResponse {
        struct Body: Encodable {
            let assertion: String
            let platformAccessToken: String?
            let publicEndpoint: String?
            let homeName: String?
        }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/account/bind-platform",
            token: token,
            body: Body(
                assertion: assertion,
                platformAccessToken: platformAccessToken,
                publicEndpoint: publicEndpoint,
                homeName: homeName
            )
        )
    }

    // MARK: - Thin Platform Directory & OAuth (Phase 2 account.vortotech.com)

    public func exchangeOAuthCode(
        platformOrigin: String,
        code: String,
        codeVerifier: String,
        redirectUri: String = "vortocode-mobile-auth://callback",
        clientId: String = "vortocode-mobile-ios",
        platform: String = "iOS",
        appVersion: String = "2.0"
    ) async throws -> PlatformOAuthTokens {
        try await requestForm(
            origin: platformOrigin,
            path: "/oauth/token",
            fields: [
                ("grant_type", "authorization_code"),
                ("client_id", clientId),
                ("code", code),
                ("code_verifier", codeVerifier),
                ("redirect_uri", redirectUri),
                ("platform", platform),
                ("app_version", appVersion),
            ]
        )
    }

    public func refreshPlatformToken(
        platformOrigin: String,
        refreshToken: String,
        clientId: String = "vortocode-mobile-ios",
        appVersion: String = "2.0"
    ) async throws -> PlatformOAuthTokens {
        try await requestForm(
            origin: platformOrigin,
            path: "/oauth/token",
            fields: [
                ("grant_type", "refresh_token"),
                ("client_id", clientId),
                ("refresh_token", refreshToken),
                ("app_version", appVersion),
            ]
        )
    }

    public func fetchPlatformMe(
        platformOrigin: String,
        accessToken: String
    ) async throws -> PlatformMeResponse {
        try await request(
            origin: platformOrigin,
            method: "GET",
            path: "/api/me",
            token: accessToken
        )
    }

    public func logoutPlatform(
        platformOrigin: String,
        accessToken: String
    ) async throws {
        let _: OkResponse = try await request(
            origin: platformOrigin,
            method: "POST",
            path: "/api/logout",
            token: accessToken
        )
    }

    public func fetchPlatformWorkspaces(
        platformOrigin: String,
        accessToken: String
    ) async throws -> [PlatformWorkspaceItem] {
        struct Resp: Decodable { let homes: [PlatformWorkspaceItem] }
        let resp: Resp = try await request(
            origin: platformOrigin,
            method: "GET",
            path: "/v1/homes",
            token: accessToken
        )
        return resp.homes
    }

    public func mintHomeAssertion(
        platformOrigin: String,
        accessToken: String,
        homeId: String
    ) async throws -> String {
        struct Resp: Decodable { let assertion: String }
        let encoded = homeId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? homeId
        let resp: Resp = try await request(
            origin: platformOrigin,
            method: "POST",
            path: "/v1/homes/\(encoded)/assertion",
            token: accessToken
        )
        return resp.assertion
    }

    public func mintBindAssertion(
        platformOrigin: String,
        accessToken: String,
        homeId: String
    ) async throws -> String {
        struct Body: Encodable { let homeId: String }
        struct Resp: Decodable { let assertion: String }
        let resp: Resp = try await request(
            origin: platformOrigin,
            method: "POST",
            path: "/v1/assertions/bind",
            token: accessToken,
            body: Body(homeId: homeId)
        )
        return resp.assertion
    }

    public func redeemPlatformInvite(
        platformOrigin: String,
        accessToken: String,
        code: String
    ) async throws -> PlatformInviteRedeemResponse {
        struct Body: Encodable { let code: String }
        return try await request(
            origin: platformOrigin,
            method: "POST",
            path: "/v1/invites/redeem",
            token: accessToken,
            body: Body(code: code)
        )
    }

    public func registerPlatformPush(
        platformOrigin: String,
        accessToken: String,
        apnsToken: String,
        publicKey: String,
        platform: String = "ios"
    ) async throws {
        struct Body: Encodable {
            let apnsToken: String
            let publicKey: String
            let platform: String
        }
        let _: OkResponse = try await request(
            origin: platformOrigin,
            method: "POST",
            path: "/v1/push/register",
            token: accessToken,
            body: Body(apnsToken: apnsToken, publicKey: publicKey, platform: platform)
        )
    }

    public func unregisterPlatformPush(
        platformOrigin: String,
        accessToken: String,
        apnsToken: String = ""
    ) async throws {
        struct Body: Encodable {
            let apnsToken: String
        }
        let _: OkResponse = try await request(
            origin: platformOrigin,
            method: "DELETE",
            path: "/v1/push/register",
            token: accessToken,
            body: Body(apnsToken: apnsToken)
        )
    }

    // MARK: - Core Collaboration

    public func bootstrap(origin: String, token: String) async throws -> V2Bootstrap {
        try await request(origin: origin, method: "GET", path: "/api/mobile/v2/bootstrap", token: token)
    }

    public func conversations(origin: String, token: String) async throws -> V2Conversations {
        try await request(origin: origin, method: "GET", path: "/api/mobile/v2/conversations", token: token)
    }

    public func openDM(
        origin: String,
        token: String,
        userId: String = "",
        agentId: String = ""
    ) async throws -> V2OpenDMResponse {
        struct Body: Encodable {
            let userId: String
            let agentId: String
        }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/dms/open",
            token: token,
            body: Body(userId: userId, agentId: agentId)
        )
    }

    public func createChannel(
        origin: String,
        token: String,
        name: String,
        topic: String = "",
        visibility: String = "public"
    ) async throws -> V2Channel {
        struct Body: Encodable {
            let name: String
            let topic: String
            let visibility: String
        }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/channels/create",
            token: token,
            body: Body(name: name, topic: topic, visibility: visibility)
        )
    }

    public func joinChannel(origin: String, token: String, channelId: String) async throws {
        struct Body: Encodable { let channelId: String }
        let _: OkResponse = try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/channels/join",
            token: token,
            body: Body(channelId: channelId)
        )
    }

    public func markChannelRead(origin: String, token: String, channelId: String) async throws {
        struct Body: Encodable { let channelId: String }
        let _: OkResponse = try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/channels/read",
            token: token,
            body: Body(channelId: channelId)
        )
    }

    public func setChannelMute(origin: String, token: String, channelId: String, muted: Bool) async throws {
        struct Body: Encodable {
            let channelId: String
            let muted: Bool
        }
        let _: OkResponse = try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/channels/mute",
            token: token,
            body: Body(channelId: channelId, muted: muted)
        )
    }

    // MARK: - External AI Harnesses (Owner)

    public func harnesses(origin: String, token: String) async throws -> V2HarnessesResponse {
        try await request(
            origin: origin,
            method: "GET",
            path: "/api/mobile/v2/harnesses",
            token: token
        )
    }

    public func harnessQuotas(
        origin: String,
        token: String,
        refresh: Bool = false
    ) async throws -> V2HarnessQuotasResponse {
        try await request(
            origin: origin,
            method: "GET",
            path: "/api/mobile/v2/harnesses/quotas",
            query: refresh ? [URLQueryItem(name: "refresh", value: "1")] : [],
            token: token
        )
    }

    public func setMainHarness(origin: String, token: String, harnessId: String) async throws -> V2MainHarnessResponse {
        struct Body: Encodable { let harnessId: String }
        return try await request(
            origin: origin,
            method: "PUT",
            path: "/api/mobile/v2/main-harness",
            token: token,
            body: Body(harnessId: harnessId)
        )
    }

    public func resetMainHarnessSession(
        origin: String,
        token: String,
        harnessId: String = ""
    ) async throws -> V2ResetMainHarnessSessionResponse {
        struct Body: Encodable { let harnessId: String }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/main-harness/reset",
            token: token,
            body: Body(harnessId: harnessId)
        )
    }

    public func projectBranches(origin: String, token: String, projectName: String) async throws -> V2ProjectBranchesResponse {
        let encoded = projectName.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? projectName
        return try await request(
            origin: origin,
            method: "GET",
            path: "/api/mobile/v2/projects/\(encoded)/branches",
            token: token
        )
    }

    public func projectDiff(
        origin: String,
        token: String,
        projectName: String,
        branch: String,
        base: String = ""
    ) async throws -> V2ProjectDiffResponse {
        let encoded = projectName.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? projectName
        var query = [URLQueryItem(name: "branch", value: branch)]
        if !base.isEmpty {
            query.append(URLQueryItem(name: "base", value: base))
        }
        return try await request(
            origin: origin,
            method: "GET",
            path: "/api/mobile/v2/projects/\(encoded)/diff",
            query: query,
            token: token
        )
    }

    public func crossReviewBranch(
        origin: String,
        token: String,
        projectName: String,
        branch: String,
        reviewerHarnessId: String,
        base: String = "",
        focus: String = ""
    ) async throws -> V2CrossReviewResponse {
        struct Body: Encodable {
            let branch: String
            let reviewerHarnessId: String
            let base: String
            let focus: String
        }
        let encoded = projectName.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? projectName
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/projects/\(encoded)/cross-review",
            token: token,
            body: Body(branch: branch, reviewerHarnessId: reviewerHarnessId, base: base, focus: focus)
        )
    }

    public func mergeProjectBranch(
        origin: String,
        token: String,
        projectName: String,
        branch: String
    ) async throws -> V2MergeBranchResponse {
        struct Body: Encodable { let branch: String }
        let encoded = projectName.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? projectName
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/projects/\(encoded)/merge",
            token: token,
            body: Body(branch: branch)
        )
    }

    public func updateHarnessRouting(
        origin: String,
        token: String,
        enabled: Bool? = nil,
        buildHarness: String? = nil,
        reviewHarness: String? = nil
    ) async throws -> V2HarnessRoutingPolicy {
        struct Body: Encodable {
            let enabled: Bool?
            let buildHarness: String?
            let reviewHarness: String?
        }
        return try await request(
            origin: origin,
            method: "PUT",
            path: "/api/mobile/v2/harness-routing",
            token: token,
            body: Body(enabled: enabled, buildHarness: buildHarness, reviewHarness: reviewHarness)
        )
    }

    // MARK: - Messages, Threads & Reactions

    public func messages(
        origin: String,
        token: String,
        channelId: String,
        before: String = "",
        limit: Int = 60,
        threadId: String = "",
        anchor: String? = nil
    ) async throws -> [V2Message] {
        var query = [
            URLQueryItem(name: "channelId", value: channelId),
            URLQueryItem(name: "limit", value: String(limit)),
        ]
        if !before.isEmpty { query.append(URLQueryItem(name: "before", value: before)) }
        if !threadId.isEmpty { query.append(URLQueryItem(name: "threadId", value: threadId)) }
        if let anchor { query.append(URLQueryItem(name: "anchor", value: anchor)) }
        let resp: V2MessagesResponse = try await request(
            origin: origin,
            method: "GET",
            path: "/api/mobile/v2/messages",
            query: query,
            token: token
        )
        return resp.messages
    }

    public func sendMessage(
        origin: String,
        token: String,
        channelId: String,
        body: String,
        clientId: String? = nil,
        threadId: String? = nil,
        replyTo: String? = nil,
        openThread: Bool = false,
        attachments: [V2AttachmentRef] = []
    ) async throws -> V2Message {
        struct Body: Encodable {
            let channelId: String
            let body: String
            let clientId: String?
            let threadId: String?
            let replyTo: String?
            let openThread: Bool
            let attachments: [V2AttachmentRef]
        }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/messages/send",
            token: token,
            body: Body(
                channelId: channelId,
                body: body,
                clientId: clientId,
                threadId: threadId,
                replyTo: replyTo,
                openThread: openThread,
                attachments: attachments
            )
        )
    }

    public func toggleReaction(
        origin: String,
        token: String,
        messageId: String,
        reaction: String,
        enabled: Bool
    ) async throws -> [V2ReactionCount] {
        struct Body: Encodable {
            let messageId: String
            let reaction: String
            let enabled: Bool
        }
        let resp: V2ReactionsResponse = try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/messages/reaction",
            token: token,
            body: Body(messageId: messageId, reaction: reaction, enabled: enabled)
        )
        return resp.reactions
    }

    // MARK: - Activity Notifications & Hardware-Signed Approvals

    public func notifications(
        origin: String,
        token: String,
        filter: String = "all",
        cursor: Int = 0,
        limit: Int = 50
    ) async throws -> V2NotificationsResponse {
        try await request(
            origin: origin,
            method: "GET",
            path: "/api/mobile/v2/notifications",
            query: [
                URLQueryItem(name: "filter", value: filter),
                URLQueryItem(name: "cursor", value: String(cursor)),
                URLQueryItem(name: "limit", value: String(limit)),
            ],
            token: token
        )
    }

    public func markNotificationsRead(
        origin: String,
        token: String,
        noticeId: String? = nil,
        readAll: Bool = false,
        filter: String = "all"
    ) async throws {
        struct Body: Encodable {
            let noticeId: String?
            let read: Bool
            let readAll: Bool
            let filter: String
        }
        let _: OkResponse = try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/notifications/read",
            token: token,
            body: Body(noticeId: noticeId, read: true, readAll: readAll, filter: filter)
        )
    }

    public func openNotification(origin: String, token: String, id: String) async throws -> V2Notification {
        try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/notifications/read",
            token: token,
            body: ["noticeId": id]
        )
    }

    public func approvals(origin: String, token: String) async throws -> [V2Approval] {
        let resp: V2ApprovalsResponse = try await request(
            origin: origin,
            method: "GET",
            path: "/api/mobile/v2/approvals",
            query: [URLQueryItem(name: "status", value: "pending")],
            token: token
        )
        return resp.approvals
    }

    /// 决断审批动作：当传入 `signer` + `deviceId` 时自动使用 Secure Enclave `.approval` 钥匙签名（所有者必填）。
    public func decideApproval(
        origin: String,
        token: String,
        approvalId: String,
        approve: Bool,
        reason: String? = nil,
        deviceId: String? = nil,
        signer: RequestSigner? = nil
    ) async throws -> V2Approval {
        struct Body: Encodable {
            let approvalId: String
            let decision: String
            let reason: String?
        }
        let payload = Body(approvalId: approvalId, decision: approve ? "approve" : "refuse", reason: reason)
        let path = "/api/mobile/v2/approvals/decide"
        let encoded = try JSONEncoder().encode(payload)
        var extraHeaders: [String: String] = [:]
        if let signer, let deviceId, !deviceId.isEmpty {
            let ts = String(Int(Date().timeIntervalSince1970))
            let nonce = RequestSigning.nonce()
            let msg = RequestSigning.message(
                method: "POST",
                path: path,
                body: encoded,
                timestamp: ts,
                nonce: nonce,
                deviceId: deviceId
            )
            let sig = try await signer.sign(msg, with: .approval)
            extraHeaders["X-VC-Timestamp"] = ts
            extraHeaders["X-VC-Nonce"] = nonce
            extraHeaders["X-VC-Signature"] = sig.base64EncodedString()
        }
        return try await requestRaw(
            origin: origin,
            method: "POST",
            path: path,
            token: token,
            rawBody: encoded,
            extraHeaders: extraHeaders
        )
    }

    // MARK: - Structured discussions (ADR-038 step 6)

    public func discussion(origin: String, token: String, channelId: String, id: String) async throws -> V2Discussion {
        try await request(
            origin: origin,
            method: "GET",
            path: "/api/mobile/v2/discussion",
            query: [URLQueryItem(name: "channelId", value: channelId), URLQueryItem(name: "id", value: id)],
            token: token
        )
    }

    /// 拍板：选一个选项（从 1 起），可附一句话；主服务核对拍板人，再请产品 agent 写规格书。
    public func decideDiscussion(
        origin: String,
        token: String,
        channelId: String,
        id: String,
        option: Int,
        note: String = ""
    ) async throws -> V2Discussion {
        struct Body: Encodable { let channelId: String; let id: String; let option: Int; let note: String }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/discussions/decide",
            token: token,
            body: Body(channelId: channelId, id: id, option: option, note: note)
        )
    }

    /// 退回备忘：请汇总人按理由重写。
    public func sendBackDiscussion(
        origin: String,
        token: String,
        channelId: String,
        id: String,
        note: String
    ) async throws -> V2Discussion {
        struct Body: Encodable { let channelId: String; let id: String; let note: String }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/discussions/send-back",
            token: token,
            body: Body(channelId: channelId, id: id, note: note)
        )
    }

    public func stopDiscussion(origin: String, token: String, channelId: String, id: String) async throws -> V2Discussion {
        struct Body: Encodable { let channelId: String; let id: String }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/discussions/stop",
            token: token,
            body: Body(channelId: channelId, id: id)
        )
    }

    // MARK: - Topic goals (ADR-038 step 7)

    /// 按话题取（还没设目标时 `mission` 为空），或按目标编号取。
    public func goal(origin: String, token: String, threadId: String? = nil, id: String? = nil) async throws -> V2GoalView {
        var query: [URLQueryItem] = []
        if let threadId { query.append(URLQueryItem(name: "threadId", value: threadId)) }
        if let id { query.append(URLQueryItem(name: "id", value: id)) }
        return try await request(origin: origin, method: "GET", path: "/api/mobile/v2/goal", query: query, token: token)
    }

    /// 开始 / 暂停 / 继续 / 停止，或确认 agent 先做了的决定（`approve-provisional`）。
    public func controlGoal(origin: String, token: String, id: String, action: String) async throws -> V2GoalView {
        struct Body: Encodable { let id: String; let action: String }
        return try await request(
            origin: origin, method: "POST", path: "/api/mobile/v2/goals/control", token: token,
            body: Body(id: id, action: action)
        )
    }

    /// 拍板：选一个选项（原文）；主服务核对拍板人，阻塞的问题都有答案了 agent 就接着做。
    public func decideGoal(origin: String, token: String, id: String, decisionId: String, option: String) async throws -> V2GoalView {
        struct Body: Encodable { let id: String; let decisionId: String; let option: String }
        return try await request(
            origin: origin, method: "POST", path: "/api/mobile/v2/goals/decide", token: token,
            body: Body(id: id, decisionId: decisionId, option: option)
        )
    }

    /// 验收交付：`accept` 通过（目标完成），`changes` 提出修改（note 必填，agent 带着意见接着做）。
    public func concludeGoalDelivery(
        origin: String, token: String, id: String, deliveryId: String, action: String, note: String = ""
    ) async throws -> V2GoalView {
        struct Body: Encodable { let id: String; let deliveryId: String; let action: String; let note: String }
        return try await request(
            origin: origin, method: "POST", path: "/api/mobile/v2/goals/deliveries", token: token,
            body: Body(id: id, deliveryId: deliveryId, action: action, note: note)
        )
    }

    // MARK: - Keys, Push, Devices & Invitations

    public func bindKeys(
        origin: String,
        token: String,
        deviceKey: String? = nil,
        approvalKey: String? = nil
    ) async throws -> V2Device {
        struct Body: Encodable {
            let deviceKey: String?
            let approvalKey: String?
        }
        struct Resp: Decodable { let device: V2Device }
        let resp: Resp = try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/keys",
            token: token,
            body: Body(deviceKey: deviceKey, approvalKey: approvalKey)
        )
        return resp.device
    }

    public func registerPush(
        origin: String,
        token: String,
        pushToken: String,
        publicKey: String? = nil
    ) async throws -> V2Device {
        struct Body: Encodable {
            let token: String
            let publicKey: String?
        }
        struct Resp: Decodable { let device: V2Device }
        let resp: Resp = try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/push",
            token: token,
            body: Body(token: pushToken, publicKey: publicKey)
        )
        return resp.device
    }

    // MARK: - 管理员只读（ADR-039 第 4 步）

    /// 这个月每个人的用量。持有「看用量」的人看全部；没有的人服务端回 403。
    public func usagePeople(origin: String, token: String, month: String? = nil) async throws -> V2UsagePeople {
        var query = [URLQueryItem(name: "view", value: "people")]
        if let month, !month.isEmpty { query.append(URLQueryItem(name: "month", value: month)) }
        return try await request(origin: origin, method: "GET", path: "/api/mobile/v2/usage", query: query, token: token)
    }

    /// 团队审计（管理动作）。`before` 是上一页的 `next`，翻下一页用。
    public func teamAudit(origin: String, token: String, before: String? = nil) async throws -> V2AuditPage {
        var query: [URLQueryItem] = []
        if let before, !before.isEmpty { query.append(URLQueryItem(name: "before", value: before)) }
        return try await request(origin: origin, method: "GET", path: "/api/mobile/v2/audit", query: query, token: token)
    }

    public func devices(origin: String, token: String) async throws -> [V2Device] {
        struct Resp: Decodable { let devices: [V2Device] }
        let resp: Resp = try await request(origin: origin, method: "GET", path: "/api/mobile/v2/devices", token: token)
        return resp.devices
    }

    public func revokeDevice(origin: String, token: String, deviceId: String) async throws {
        struct Body: Encodable { let deviceId: String }
        let _: OkResponse = try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/devices/revoke",
            token: token,
            body: Body(deviceId: deviceId)
        )
    }

    public func createInvitation(
        origin: String,
        token: String,
        email: String? = nil
    ) async throws -> V2InvitationResponse {
        struct Body: Encodable { let email: String? }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/invitations/create",
            token: token,
            body: Body(email: email)
        )
    }

    // MARK: - Workbench, Deliverables Reader & Attachments

    public func workbench(origin: String, token: String) async throws -> V2Workbench {
        try await request(origin: origin, method: "GET", path: "/api/mobile/v2/workbench", token: token)
    }

    public func document(
        origin: String,
        token: String,
        kind: V2DocumentKind,
        id: String
    ) async throws -> V2DocumentDetail {
        try await request(
            origin: origin,
            method: "GET",
            path: "/api/mobile/v2/document",
            query: [
                URLQueryItem(name: "kind", value: kind.rawValue),
                URLQueryItem(name: "id", value: id),
            ],
            token: token
        )
    }

    public func documentFileData(origin: String, token: String, id: String) async throws -> Data {
        let cleanOrigin = origin.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard var components = URLComponents(string: cleanOrigin + "/api/mobile/v2/document/file") else {
            throw MobileV2APIError.invalidOrigin
        }
        components.queryItems = [URLQueryItem(name: "id", value: id)]
        guard let url = components.url else {
            throw MobileV2APIError.invalidOrigin
        }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.setValue("*/*", forHTTPHeaderField: "Accept")
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await transport.data(for: req)
        } catch {
            throw MobileV2APIError.network(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw MobileV2APIError.network("无效的服务器响应")
        }
        if !(200..<300).contains(http.statusCode) {
            let msg = decodeErrorMessage(from: data)
            switch http.statusCode {
            case 401: throw MobileV2APIError.unauthorized(msg)
            case 403: throw MobileV2APIError.forbidden(msg)
            case 429: throw MobileV2APIError.rateLimited(msg)
            default: throw MobileV2APIError.serverError(http.statusCode, msg)
            }
        }
        return data
    }

    public func uploadAttachment(
        origin: String,
        token: String,
        filename: String,
        mimeType: String,
        data: Data,
        title: String? = nil,
        channelId: String? = nil
    ) async throws -> V2AttachmentRef {
        struct Body: Encodable {
            let filename: String
            let mimeType: String
            let dataBase64: String
            let title: String?
            let channelId: String?
        }
        return try await request(
            origin: origin,
            method: "POST",
            path: "/api/mobile/v2/attachments/upload",
            token: token,
            body: Body(
                filename: filename,
                mimeType: mimeType,
                dataBase64: data.base64EncodedString(),
                title: title,
                channelId: channelId
            )
        )
    }

    // MARK: - Internal Request Execution

    private struct OkResponse: Decodable {
        let ok: Bool?
    }

    private struct ErrorEnvelope: Decodable {
        struct Inner: Decodable {
            let code: String?
            let message: String?
        }
        let error: Inner?
        let detail: String?
    }

    private func request<T: Decodable>(
        origin: String,
        method: String,
        path: String,
        query: [URLQueryItem] = [],
        token: String? = nil
    ) async throws -> T {
        try await requestRaw(origin: origin, method: method, path: path, query: query, token: token, rawBody: nil)
    }

    private func request<T: Decodable, B: Encodable>(
        origin: String,
        method: String,
        path: String,
        query: [URLQueryItem] = [],
        token: String? = nil,
        body: B
    ) async throws -> T {
        let encoded = try JSONEncoder().encode(body)
        return try await requestRaw(
            origin: origin,
            method: method,
            path: path,
            query: query,
            token: token,
            rawBody: encoded
        )
    }

    private func decodeErrorMessage(from data: Data) -> String {
        if let env = try? JSONDecoder().decode(ErrorEnvelope.self, from: data) {
            if let msg = env.error?.message, !msg.isEmpty { return msg }
            if let detail = env.detail, !detail.isEmpty { return detail }
        }
        if let raw = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let desc = raw["error_description"] as? String, !desc.isEmpty { return desc }
            if let err = raw["error"] as? String, !err.isEmpty { return err }
            if let msg = raw["message"] as? String, !msg.isEmpty { return msg }
        }
        return ""
    }

    private func requestForm<T: Decodable>(
        origin: String,
        path: String,
        fields: [(String, String)]
    ) async throws -> T {
        var allowed = CharacterSet.urlQueryAllowed
        allowed.remove(charactersIn: "&+=?")
        let formString = fields
            .map { key, value in
                let k = key.addingPercentEncoding(withAllowedCharacters: allowed) ?? key
                let v = value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
                return "\(k)=\(v)"
            }
            .joined(separator: "&")
        return try await requestRaw(
            origin: origin,
            method: "POST",
            path: path,
            rawBody: Data(formString.utf8),
            contentType: "application/x-www-form-urlencoded"
        )
    }

    private func requestRaw<T: Decodable>(
        origin: String,
        method: String,
        path: String,
        query: [URLQueryItem] = [],
        token: String? = nil,
        rawBody: Data?,
        contentType: String = "application/json",
        extraHeaders: [String: String] = [:]
    ) async throws -> T {
        let cleanOrigin = origin.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard var components = URLComponents(string: cleanOrigin + path) else {
            throw MobileV2APIError.invalidOrigin
        }
        if !query.isEmpty {
            components.queryItems = query
        }
        guard let url = components.url else {
            throw MobileV2APIError.invalidOrigin
        }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let token, !token.isEmpty {
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        if let rawBody {
            req.httpBody = rawBody
            req.setValue(contentType, forHTTPHeaderField: "Content-Type")
        }
        for (k, v) in extraHeaders {
            req.setValue(v, forHTTPHeaderField: k)
        }

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await transport.data(for: req)
        } catch {
            throw MobileV2APIError.network(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw MobileV2APIError.network("无效的服务器响应")
        }
        if !(200..<300).contains(http.statusCode) {
            let msg = decodeErrorMessage(from: data)
            switch http.statusCode {
            case 401: throw MobileV2APIError.unauthorized(msg)
            case 403: throw MobileV2APIError.forbidden(msg)
            case 429: throw MobileV2APIError.rateLimited(msg)
            default: throw MobileV2APIError.serverError(http.statusCode, msg)
            }
        }
        if data.isEmpty, let empty = OkResponse(ok: true) as? T {
            return empty
        }
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch {
            throw MobileV2APIError.decoding(error.localizedDescription)
        }
    }
}
