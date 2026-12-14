import Foundation
import MobileCore
import SwiftUI
import UIKit
import UserNotifications

/// VortoOne iOS 2.0 统一协作状态中心（ADR-036）。
@MainActor
final class WorkspaceStore: ObservableObject {
    // MARK: - Navigation & Appearance
    @Published var selectedTab: MobileV2Tab = .messages
    @Published var appearance: String = WorkspaceVault.appearance {
        didSet { WorkspaceVault.appearance = appearance }
    }
    @Published var navigationPath = NavigationPath()

    // MARK: - Multi-Workspace & Thin Platform Directory State
    @Published var workspaces: [HomeConnection] = []
    @Published var activeWorkspace: HomeConnection?
    @Published var bootstrap: V2Bootstrap?
    @Published var isConnectedRealtime: Bool = false

    @Published var platformWorkspaces: [PlatformWorkspaceItem] = []
    @Published var platformEmail: String?
    @Published var isPlatformSignedIn: Bool = false
    @Published var isLoadingPlatformWorkspaces: Bool = false
    @Published var isBindingPlatform: Bool = false
    @Published var connectingHomeId: String?

    // MARK: - Auth UI State
    @Published var isSigningIn: Bool = false
    @Published var authError: String?
    @Published var bannerError: String?
    @Published var pendingInviteCode: String?

    // MARK: - Tab 1: Messages
    @Published var conversations: V2Conversations = .empty
    @Published var messageFilter: MessageFilter = .all
    @Published var searchText: String = ""
    @Published var messagesByChannel: [String: [V2Message]] = [:]
    @Published var typingHintByChannel: [String: String] = [:]
    @Published var toolHintByChannel: [String: String] = [:]
    @Published var sendingChannelIds: Set<String> = []
    @Published var loadingChannelIds: Set<String> = []

    // MARK: - Tab 2: Workbench, Activity & Approvals
    @Published var activityFilter: ActivityFilter = .waiting
    @Published var workbench: V2Workbench = .empty
    @Published var notifications: [V2Notification] = []
    @Published private(set) var notificationCursor: Int?
    @Published private(set) var isLoadingMoreNotifications = false
    @Published private var serverWaitingCount: Int?
    @Published var approvals: [V2Approval] = []
    @Published var decidingApprovalIds: Set<String> = []
    /// 结构化研讨（ADR-038 第 6 步）：消息里的研讨卡、拍板卡按研讨编号取一次存这里。
    @Published var discussions: [String: V2Discussion] = [:]
    @Published var actingDiscussionIds: Set<String> = []
    /// 话题目标（ADR-038 第 7 步）：按目标编号存；`goalIdByThread` 记话题对应哪个目标（空串 = 还没设目标）。
    @Published var goals: [String: V2GoalView] = [:]
    @Published var goalIdByThread: [String: String] = [:]
    @Published var actingGoalIds: Set<String> = []
    @Published var activeDocumentRequest: V2DocumentRequest?

    // MARK: - Offline Resilience & Outbox Queue (Block 3)
    @Published var isOfflineMode: Bool = false
    @Published var lastSyncedAt: Date?
    @Published var pendingOutbox: [V2PendingOutboxMessage] = []
    @Published var isFlushingOutbox: Bool = false

    // MARK: - Tab 3: Team / Devices / Invitations / Harnesses
    @Published var devices: [V2Device] = []
    @Published var harnesses: [V2HarnessItem] = []
    @Published var registeredProjects: [V2RegisteredProject] = []
    @Published var mainHarness: String = "vortocode"
    @Published var mainHarnessSessions: [String: V2MainHarnessSessionSummary] = [:]
    @Published var harnessRouting: V2HarnessRoutingPolicy?
    @Published var harnessQuotas: [V2HarnessQuotaItem] = []
    @Published var harnessQuotaAlerts: [V2HarnessQuotaAlert] = []
    @Published var harnessQuotaRecoveries: [V2HarnessQuotaRecovery] = []
    @Published var isRefreshingQuotas: Bool = false
    @Published var isSwitchingMainHarness: Bool = false
    @Published var isRefreshing: Bool = false
    @Published var isPushEnabled: Bool = false
    @Published var isEnablingPush: Bool = false

    private let api: MobileV2API
    private let realtime = MobileV2RealtimeClient()
    private var realtimeTask: Task<Void, Never>?
    private var pushObserverTask: Task<Void, Never>?
    private var pushTapObserverTask: Task<Void, Never>?
    private var lastRegisteredApnsToken: String?
    private var activeToken: String?
    private var platformOriginOverride: String?
    private var platformAccessTokenOverride: String?

    var effectivePlatformOrigin: String {
        platformOriginOverride ?? WorkspaceVault.platformOrigin
    }

    init(api: MobileV2API = MobileV2API()) {
        self.api = api
        restoreSavedSession()
        startPushObservers()
    }

    deinit {
        realtimeTask?.cancel()
        pushObserverTask?.cancel()
        pushTapObserverTask?.cancel()
    }

    var colorScheme: ColorScheme? {
        switch appearance {
        case "light": return .light
        case "dark": return .dark
        default: return nil
        }
    }

    var isSignedIn: Bool {
        activeWorkspace != nil && activeToken != nil
    }

    var myUserId: String {
        bootstrap?.me.id ?? activeWorkspace?.userId ?? ""
    }

    var isOwner: Bool {
        (bootstrap?.me.role ?? activeWorkspace?.role) == .owner
    }

    // MARK: 管理员只读（ADR-039 第 4 步）：只决定显不显示入口；看不看得到由服务端按权限项判断

    var canViewUsage: Bool {
        isOwner || bootstrap?.home.permissions.contains("view_usage") == true
    }

    var canViewAudit: Bool {
        isOwner || bootstrap?.home.permissions.contains("view_audit") == true
    }

    /// 结果只交给调用的页面自己存，不放进 store：换空间、退出时不会留下上一个空间的数据。
    func loadUsagePeople() async throws -> V2UsagePeople {
        guard let ws = activeWorkspace, let token = activeToken else { throw URLError(.userAuthenticationRequired) }
        return try await api.usagePeople(origin: ws.origin, token: token)
    }

    func loadTeamAudit(before: String? = nil) async throws -> V2AuditPage {
        guard let ws = activeWorkspace, let token = activeToken else { throw URLError(.userAuthenticationRequired) }
        return try await api.teamAudit(origin: ws.origin, token: token, before: before)
    }

    var currentWorkspaceName: String {
        bootstrap?.home.name ?? activeWorkspace?.name ?? "VortoOne"
    }

    var isCurrentWorkspaceInPlatformDirectory: Bool {
        guard isPlatformSignedIn, let ws = activeWorkspace else { return false }
        let targetIds = Set([ws.homeInstanceId, ws.id, bootstrap?.home.homeInstanceId].compactMap { $0 })
        return platformWorkspaces.contains { targetIds.contains($0.homeId) }
    }

    /// 个人模式本质上就是 1 人团队；仅当无其他真人成员时自动折叠团队专属行，不切换产品模型。
    var isPersonalWorkspace: Bool {
        if let tm = workbench.teamMode ?? conversations.teamMode {
            return tm.isPersonal
        }
        return conversations.members.count <= 1
    }

    var otherMembers: [V2Member] {
        conversations.members.filter { $0.userId != myUserId }
    }

    var privateAssistantAgent: V2Agent? {
        conversations.agents.first(where: \.isPrivateAssistant)
    }

    var sharedSpecialists: [V2Agent] {
        conversations.agents.filter { !$0.isPrivateAssistant }
    }

    var readyHarnesses: [V2HarnessItem] {
        harnesses.filter(\.ready)
    }

    var activeMainHarnessSession: V2MainHarnessSessionSummary? {
        mainHarnessSessions[mainHarness]
    }

    func switchMainHarness(to harnessId: String) async {
        guard let ws = activeWorkspace, let token = activeToken, isOwner else { return }
        guard harnessId != mainHarness else { return }
        isSwitchingMainHarness = true
        bannerError = nil
        defer { isSwitchingMainHarness = false }
        do {
            let resp = try await api.setMainHarness(origin: ws.origin, token: token, harnessId: harnessId)
            mainHarness = resp.mainHarness
            if let conv = try? await api.conversations(origin: ws.origin, token: token) {
                conversations = conv
            }
        } catch {
            bannerError = error.localizedDescription
        }
    }

    func resetMainHarnessSession(harnessId: String = "") async {
        guard let ws = activeWorkspace, let token = activeToken, isOwner else { return }
        isSwitchingMainHarness = true
        bannerError = nil
        defer { isSwitchingMainHarness = false }
        do {
            let resp = try await api.resetMainHarnessSession(origin: ws.origin, token: token, harnessId: harnessId)
            mainHarnessSessions = resp.mainHarnessSessions
        } catch {
            bannerError = error.localizedDescription
        }
    }

    func fetchProjectBranches(projectName: String) async throws -> V2ProjectBranchesResponse {
        guard let ws = activeWorkspace, let token = activeToken else {
            throw MobileV2APIError.unauthorized("尚未连接到工作区")
        }
        return try await api.projectBranches(origin: ws.origin, token: token, projectName: projectName)
    }

    func fetchProjectDiff(projectName: String, branch: String, base: String = "") async throws -> V2ProjectDiffResponse {
        guard let ws = activeWorkspace, let token = activeToken else {
            throw MobileV2APIError.unauthorized("尚未连接到工作区")
        }
        return try await api.projectDiff(origin: ws.origin, token: token, projectName: projectName, branch: branch, base: base)
    }

    func runCrossHarnessReview(
        projectName: String,
        branch: String,
        reviewerHarnessId: String,
        base: String = "",
        focus: String = ""
    ) async throws -> V2CrossReviewResponse {
        guard let ws = activeWorkspace, let token = activeToken else {
            throw MobileV2APIError.unauthorized("尚未连接到工作区")
        }
        return try await api.crossReviewBranch(
            origin: ws.origin,
            token: token,
            projectName: projectName,
            branch: branch,
            reviewerHarnessId: reviewerHarnessId,
            base: base,
            focus: focus
        )
    }

    func mergeProjectBranch(projectName: String, branch: String) async throws -> V2MergeBranchResponse {
        guard let ws = activeWorkspace, let token = activeToken else {
            throw MobileV2APIError.unauthorized("尚未连接到工作区")
        }
        return try await api.mergeProjectBranch(origin: ws.origin, token: token, projectName: projectName, branch: branch)
    }

    func updateHarnessRouting(enabled: Bool? = nil, buildHarness: String? = nil, reviewHarness: String? = nil) async {
        guard let ws = activeWorkspace, let token = activeToken, isOwner else { return }
        do {
            harnessRouting = try await api.updateHarnessRouting(
                origin: ws.origin,
                token: token,
                enabled: enabled,
                buildHarness: buildHarness,
                reviewHarness: reviewHarness
            )
        } catch {
            bannerError = error.localizedDescription
        }
    }

    func refreshHarnessQuotas(force: Bool = false) async {
        guard let ws = activeWorkspace, let token = activeToken, isOwner else { return }
        isRefreshingQuotas = true
        defer { isRefreshingQuotas = false }
        if let resp = try? await api.harnessQuotas(origin: ws.origin, token: token, refresh: force) {
            harnessQuotas = resp.items
            harnessQuotaAlerts = resp.alerts ?? []
            harnessQuotaRecoveries = resp.recovered ?? []
        }
    }

    var localCacheSizeText: String {
        guard let id = activeWorkspace?.id else { return "无缓存" }
        return WorkspaceCache.cacheSizeText(workspaceId: id)
    }

    var directoryProjection: (pinnedAssistant: ConversationItem?, rows: [ConversationItem]) {
        ConversationDirectory.buildRows(from: conversations, filter: messageFilter, search: searchText)
    }

    var totalUnreadMessages: Int {
        let dmUnread = conversations.dms.reduce(0) { $0 + $1.unread }
        let chUnread = conversations.channels
            .filter { $0.isMember && $0.muted != true }
            .reduce(0) { $0 + ($1.unreadCount ?? 0) }
        return dmUnread + chUnread
    }

    var pendingApprovalCount: Int {
        approvals.filter(\.isPending).count
    }

    var waitingNotificationsCount: Int {
        serverWaitingCount ?? notifications.filter(\.waiting).count
    }

    var activityBadgeCount: Int {
        serverWaitingCount ?? max(pendingApprovalCount, waitingNotificationsCount)
    }

    var busyAgents: [(agent: V2Agent, status: V2AgentStatus)] {
        let map = Dictionary(uniqueKeysWithValues: conversations.agents.map { ($0.id, $0) })
        return conversations.agentStatus
            .filter(\.isBusy)
            .compactMap { st in map[st.agentId].map { ($0, st) } }
    }

    var otherWorkspacesUnread: Int {
        guard let activeId = activeWorkspace?.id else { return 0 }
        return workspaces.filter { $0.id != activeId }.reduce(0) { $0 + $1.unreadBadge }
    }

    // MARK: - Restore & Debug QA Bootstrap

    private func restoreSavedSession() {
        #if DEBUG
        let env = ProcessInfo.processInfo.environment
        if env["VORTO_V2_CLEAN_START"] == "1" {
            workspaces = []
            activeWorkspace = nil
            activeToken = nil
            platformWorkspaces = []
            platformEmail = nil
            isPlatformSignedIn = false
            return
        }
        if env["VORTO_V2_AUTO_PLATFORM_PICKER"] == "1",
           let platOrigin = env["VORTO_V2_AUTO_PLATFORM_ORIGIN"], !platOrigin.isEmpty {
            workspaces = []
            activeWorkspace = nil
            activeToken = nil
            platformOriginOverride = platOrigin
            platformAccessTokenOverride = env["VORTO_V2_AUTO_PLATFORM_TOKEN"] ?? "qa_plat_token"
            platformEmail = env["VORTO_V2_AUTO_PLATFORM_EMAIL"] ?? "ding@vortotech.com"
            isPlatformSignedIn = true
            Task {
                await loadPlatformWorkspaces()
            }
            return
        }
        if let autoOrigin = env["VORTO_V2_AUTO_ORIGIN"], !autoOrigin.isEmpty,
           let autoToken = env["VORTO_V2_AUTO_TOKEN"], !autoToken.isEmpty {
            let role: WorkspaceRole = (env["VORTO_V2_AUTO_ROLE"] == "member") ? .member : .owner
            let devId = env["VORTO_V2_AUTO_DEVICE_ID"] ?? "mv2_sim_qa_01"
            let name = env["VORTO_V2_AUTO_HOME_NAME"] ?? "VortoOne 团队空间"
            let homeId = env["VORTO_V2_AUTO_HOME_ID"] ?? "qa_home"
            let conn = HomeConnection(
                id: homeId,
                homeInstanceId: homeId,
                name: name,
                origin: autoOrigin,
                role: role,
                deviceId: devId
            )
            workspaces = [conn]
            activeWorkspace = conn
            activeToken = autoToken
            let autoTab = env["VORTO_V2_AUTO_TAB"]
            let autoChannel = env["VORTO_V2_AUTO_CHANNEL"]
            let autoDocKind = env["VORTO_V2_AUTO_DOC_KIND"]
            let autoDocId = env["VORTO_V2_AUTO_DOC_ID"]
            Task {
                await refreshAll()
                await startRealtime()
                if role == .owner {
                    await ensureSigningKeysBound()
                }
                if let autoTab, let tab = MobileV2Tab(rawValue: autoTab) {
                    selectedTab = tab
                }
                if let autoChannel, !autoChannel.isEmpty, let item = conversationItem(for: autoChannel) {
                    selectedTab = .messages
                    try? await Task.sleep(nanoseconds: 300_000_000)
                    navigationPath = NavigationPath()
                    navigationPath.append(item)
                }
                if let autoDocKind, let kind = V2DocumentKind(rawValue: autoDocKind),
                   let autoDocId, !autoDocId.isEmpty {
                    try? await Task.sleep(nanoseconds: 250_000_000)
                    activeDocumentRequest = V2DocumentRequest(kind: kind, id: autoDocId)
                }
            }
            return
        }
        #endif

        let saved = WorkspaceVault.loadWorkspaces()
        workspaces = saved
        platformEmail = WorkspaceVault.loadPlatformEmail()
        isPlatformSignedIn = WorkspaceVault.loadPlatformToken() != nil
        if isPlatformSignedIn {
            Task { await loadPlatformWorkspaces() }
        }
        let preferredId = WorkspaceVault.activeWorkspaceId()
        if let chosen = saved.first(where: { $0.id == preferredId }) ?? saved.first,
           let token = WorkspaceVault.loadToken(for: chosen.id) {
            activeWorkspace = chosen
            activeToken = token
            hydrateFromCache(workspaceId: chosen.id)
            Task {
                await refreshAll()
                await startRealtime()
            }
        }
    }

    // MARK: - Thin Platform OAuth2 + PKCE & Workspace Directory (ADR-036 Phase 2)

    func signInWithPlatformOAuth(autoConnectSole: Bool = true) async -> Bool {
        isSigningIn = true
        authError = nil
        defer { isSigningIn = false }

        do {
            let result = try await PlatformOAuth.authorize(
                platformOrigin: effectivePlatformOrigin,
                deviceName: UIDevice.current.name
            )
            let tokens = try await api.exchangeOAuthCode(
                platformOrigin: effectivePlatformOrigin,
                code: result.code,
                codeVerifier: result.codeVerifier,
                redirectUri: PlatformOAuth.redirectUri,
                clientId: PlatformOAuth.clientId,
                platform: "iOS \(UIDevice.current.systemVersion)",
                appVersion: Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "2.0"
            )
            let me = try? await api.fetchPlatformMe(
                platformOrigin: effectivePlatformOrigin,
                accessToken: tokens.accessToken
            )
            WorkspaceVault.savePlatformSession(
                accessToken: tokens.accessToken,
                refreshToken: tokens.refreshToken,
                email: me?.email
            )
            platformEmail = me?.email
            isPlatformSignedIn = true
            await syncPushRegistrationIfAuthorized()
            if let queuedCode = pendingInviteCode {
                pendingInviteCode = nil
                isSigningIn = false
                return await redeemPlatformInviteCode(queuedCode)
            }
            await loadPlatformWorkspaces()
            // 仅有一个空间时一步直达，多空间或尚未绑定空间时进入 WorkspacePickerView
            if autoConnectSole, !isSignedIn, platformWorkspaces.count == 1, let sole = platformWorkspaces.first {
                _ = await connectPlatformWorkspace(sole)
            }
            return true
        } catch let err as PlatformOAuthError {
            if case .cancelled = err {
                return false
            }
            authError = err.localizedDescription
            return false
        } catch {
            authError = error.localizedDescription
            return false
        }
    }

    /// 将当前已登录的本空间账号（所有者或成员）一键关联到 VortoOne 统一平台账号，实现跨设备工作空间目录自动发现。
    func bindCurrentWorkspaceToPlatform() async -> Bool {
        guard let ws = activeWorkspace, let v2Token = activeToken else { return false }
        if currentPlatformAccessToken() == nil {
            let ok = await signInWithPlatformOAuth(autoConnectSole: false)
            guard ok else {
                if let err = authError { bannerError = err }
                return false
            }
        }
        isBindingPlatform = true
        bannerError = nil
        defer { isBindingPlatform = false }

        do {
            let homeId = bootstrap?.home.homeInstanceId ?? ws.homeInstanceId
            var freshPlatformToken = currentPlatformAccessToken()
            let assertion = try await withPlatformAccessToken { platToken in
                freshPlatformToken = platToken
                return try await api.mintBindAssertion(
                    platformOrigin: effectivePlatformOrigin,
                    accessToken: platToken,
                    homeId: homeId
                )
            }
            _ = try await api.bindPlatformAccount(
                origin: ws.origin,
                token: v2Token,
                assertion: assertion,
                platformAccessToken: isOwner ? freshPlatformToken : nil,
                publicEndpoint: isOwner ? ws.origin : nil,
                homeName: isOwner ? currentWorkspaceName : nil
            )
            await loadPlatformWorkspaces()
            Haptics.success()
            return true
        } catch {
            bannerError = error.localizedDescription
            Haptics.error()
            return false
        }
    }

    func loadPlatformWorkspaces() async {
        guard currentPlatformAccessToken() != nil else { return }
        isLoadingPlatformWorkspaces = true
        defer { isLoadingPlatformWorkspaces = false }
        do {
            let list = try await withPlatformAccessToken { token in
                try await api.fetchPlatformWorkspaces(platformOrigin: effectivePlatformOrigin, accessToken: token)
            }
            platformWorkspaces = list
            authError = nil
        } catch let MobileV2APIError.unauthorized(msg) {
            authError = msg.isEmpty ? "平台登录已过期，请重新登录" : msg
        } catch {
            authError = error.localizedDescription
        }
    }

    func connectPlatformWorkspace(_ item: PlatformWorkspaceItem) async -> Bool {
        connectingHomeId = item.homeId
        authError = nil
        defer { connectingHomeId = nil }

        // 若本地已持有该空间的活跃会话，直接切换
        if let existing = workspaces.first(where: { $0.id == item.homeId || $0.homeInstanceId == item.homeId }),
           WorkspaceVault.loadToken(for: existing.id) != nil {
            if activeWorkspace?.id != existing.id {
                await switchWorkspace(to: existing)
            }
            return true
        }

        do {
            let assertion = try await withPlatformAccessToken { token in
                try await api.mintHomeAssertion(
                    platformOrigin: effectivePlatformOrigin,
                    accessToken: token,
                    homeId: item.homeId
                )
            }
            let cleanOrigin = normalizeOrigin(item.endpoint)
            guard !cleanOrigin.isEmpty else {
                authError = "工作空间地址无效"
                return false
            }
            let resp = try await api.exchangeAssertion(
                origin: cleanOrigin,
                assertion: assertion,
                deviceName: UIDevice.current.name
            )
            await activateNewSession(origin: cleanOrigin, response: resp, preferredName: item.name)
            Haptics.success()
            return true
        } catch {
            authError = error.localizedDescription
            Haptics.error()
            return false
        }
    }

    func redeemPlatformInviteCode(_ rawInput: String) async -> Bool {
        guard let code = extractPlatformInviteCode(from: rawInput) else {
            authError = "邀请码格式无效"
            return false
        }
        if currentPlatformAccessToken() == nil {
            pendingInviteCode = code
            authError = nil
            return await signInWithPlatformOAuth()
        }
        isSigningIn = true
        authError = nil
        defer { isSigningIn = false }

        do {
            let redeemed = try await withPlatformAccessToken { token in
                try await api.redeemPlatformInvite(
                    platformOrigin: effectivePlatformOrigin,
                    accessToken: token,
                    code: code
                )
            }
            let cleanOrigin = normalizeOrigin(redeemed.endpoint)
            guard !cleanOrigin.isEmpty else {
                authError = "工作空间地址无效"
                return false
            }
            let resp = try await api.exchangeAssertion(
                origin: cleanOrigin,
                assertion: redeemed.assertion,
                inviteToken: redeemed.homeInviteToken,
                deviceName: UIDevice.current.name
            )
            await activateNewSession(origin: cleanOrigin, response: resp, preferredName: redeemed.name)
            await loadPlatformWorkspaces()
            Haptics.success()
            return true
        } catch {
            authError = error.localizedDescription
            Haptics.error()
            return false
        }
    }

    func handleIncomingURL(_ url: URL) async {
        let scheme = url.scheme?.lowercased()
        if scheme == PlatformOAuth.callbackScheme {
            if url.host?.lowercased() == "join",
               let code = URLComponents(url: url, resolvingAgainstBaseURL: false)?
                   .queryItems?.first(where: { $0.name == "code" })?.value,
               !code.isEmpty {
                _ = await redeemPlatformInviteCode(code)
            }
            return
        }
        // 支持 Universal Links（https://account.vortotech.com/join/inv_...）
        if scheme == "https", url.path.hasPrefix("/join/"),
           let code = extractPlatformInviteCode(from: url.absoluteString) {
            _ = await redeemPlatformInviteCode(code)
        }
    }

    func signOutPlatformAccount() async {
        if let token = currentPlatformAccessToken(), platformAccessTokenOverride == nil {
            if let apns = PushRegistry.shared.token ?? lastRegisteredApnsToken {
                try? await api.unregisterPlatformPush(
                    platformOrigin: effectivePlatformOrigin,
                    accessToken: token,
                    apnsToken: apns
                )
            }
            try? await api.logoutPlatform(platformOrigin: effectivePlatformOrigin, accessToken: token)
        }
        lastRegisteredApnsToken = nil
        isPushEnabled = false
        platformAccessTokenOverride = nil
        WorkspaceVault.clearPlatformToken()
        platformWorkspaces = []
        platformEmail = nil
        isPlatformSignedIn = false
        authError = nil
    }

    // MARK: - Encrypted Remote Push Registration & Notification Tap Routing (P1 #6)

    private var apnsPlatformTag: String {
        #if DEBUG
        return "ios-sandbox"
        #else
        return "ios"
        #endif
    }

    private func startPushObservers() {
        pushObserverTask = Task { [weak self] in
            for await _ in NotificationCenter.default.notifications(named: PushRegistry.tokenDidUpdateNotification) {
                await self?.syncCurrentApnsTokenToPlatform()
            }
        }
        pushTapObserverTask = Task { [weak self] in
            for await _ in NotificationCenter.default.notifications(named: PushRegistry.notificationDidTapNotification) {
                if let route = PushRegistry.shared.pendingRoute {
                    PushRegistry.shared.pendingRoute = nil
                    await self?.handlePushNotificationTap(route)
                }
            }
        }
        Task { [weak self] in
            await self?.syncPushRegistrationIfAuthorized()
            if let route = PushRegistry.shared.pendingRoute {
                PushRegistry.shared.pendingRoute = nil
                await self?.handlePushNotificationTap(route)
            }
        }
    }

    func syncPushRegistrationIfAuthorized() async {
        let settings = await UNUserNotificationCenter.current().notificationSettings()
        switch settings.authorizationStatus {
        case .authorized, .provisional, .ephemeral:
            isPushEnabled = true
            UIApplication.shared.registerForRemoteNotifications()
            await syncCurrentApnsTokenToPlatform()
        default:
            isPushEnabled = false
        }
    }

    func requestAndEnableRemotePush() async -> Bool {
        isEnablingPush = true
        bannerError = nil
        defer { isEnablingPush = false }
        do {
            let granted = try await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])
            isPushEnabled = granted
            guard granted else {
                bannerError = "请在系统「设置 → 通知」中允许 VortoOne 推送"
                return false
            }
            UIApplication.shared.registerForRemoteNotifications()
            await syncCurrentApnsTokenToPlatform()
            Haptics.success()
            return true
        } catch {
            bannerError = error.localizedDescription
            Haptics.error()
            return false
        }
    }

    func syncCurrentApnsTokenToPlatform() async {
        guard let apnsToken = PushRegistry.shared.token, !apnsToken.isEmpty else { return }
        guard let pubKey = try? DeviceKeys.pushPublicKey() else { return }

        // 1. 优先上报到瘦登录平台（支持自建 VPS 零证书端到端密文推送中继）
        if isPlatformSignedIn, currentPlatformAccessToken() != nil, lastRegisteredApnsToken != apnsToken {
            do {
                try await withPlatformAccessToken { platToken in
                    try await api.registerPlatformPush(
                        platformOrigin: effectivePlatformOrigin,
                        accessToken: platToken,
                        apnsToken: apnsToken,
                        publicKey: pubKey,
                        platform: apnsPlatformTag
                    )
                }
                lastRegisteredApnsToken = apnsToken
                isPushEnabled = true
            } catch {
                // 静默重试，不打断用户当前操作
            }
        }

        // 2. 同时向当前活跃 Home 登记本地推送公钥（兼容自持 APNs 证书的企业直推部署）
        if let ws = activeWorkspace, let v2Token = activeToken {
            _ = try? await api.registerPush(origin: ws.origin, token: v2Token, pushToken: apnsToken, publicKey: pubKey)
        }
    }

    func handlePushNotificationTap(_ route: PushNotificationRoute) async {
        if let targetHomeId = route.homeId, !targetHomeId.isEmpty,
           activeWorkspace?.homeInstanceId != targetHomeId,
           activeWorkspace?.id != targetHomeId {
            if let local = workspaces.first(where: { $0.homeInstanceId == targetHomeId || $0.id == targetHomeId }) {
                await switchWorkspace(to: local)
            } else if let remote = platformWorkspaces.first(where: { $0.homeId == targetHomeId }) {
                _ = await connectPlatformWorkspace(remote)
            }
            guard activeWorkspace?.homeInstanceId == targetHomeId || activeWorkspace?.id == targetHomeId else { return }
        }
        if let approvalId = route.approvalId, !approvalId.isEmpty {
            selectedTab = .activity
            activityFilter = .waiting
            await refreshAll()
            return
        }
        if let channelId = route.channelId, !channelId.isEmpty {
            selectedTab = .messages
            if conversationItem(for: channelId) == nil {
                await refreshAll()
            }
            if let item = conversationItem(for: channelId) {
                navigationPath = NavigationPath()
                navigationPath.append(item)
            }
        } else {
            selectedTab = .activity
            activityFilter = .waiting
            await refreshNotifications()
        }
    }

    func extractPlatformInviteCode(from raw: String) -> String? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        if trimmed.hasPrefix("inv_"), trimmed.count >= 8, !trimmed.contains(" ") {
            return trimmed
        }
        if let url = URL(string: trimmed) {
            if let code = URLComponents(url: url, resolvingAgainstBaseURL: false)?
                .queryItems?.first(where: { $0.name == "code" })?.value,
               code.hasPrefix("inv_") {
                return code
            }
            let last = url.lastPathComponent
            if last.hasPrefix("inv_") {
                return last
            }
        }
        return nil
    }

    private func currentPlatformAccessToken() -> String? {
        platformAccessTokenOverride ?? WorkspaceVault.loadPlatformToken()
    }

    private func withPlatformAccessToken<T>(_ block: (String) async throws -> T) async throws -> T {
        guard let token = currentPlatformAccessToken() else {
            throw MobileV2APIError.unauthorized("尚未登录 VortoOne 平台账号")
        }
        do {
            return try await block(token)
        } catch MobileV2APIError.unauthorized {
            guard platformAccessTokenOverride == nil,
                  let refresh = WorkspaceVault.loadPlatformRefreshToken() else {
                throw MobileV2APIError.unauthorized("平台登录已过期，请重新登录")
            }
            let renewed = try await api.refreshPlatformToken(
                platformOrigin: effectivePlatformOrigin,
                refreshToken: refresh,
                clientId: PlatformOAuth.clientId,
                appVersion: Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "2.0"
            )
            WorkspaceVault.savePlatformSession(
                accessToken: renewed.accessToken,
                refreshToken: renewed.refreshToken,
                email: platformEmail
            )
            return try await block(renewed.accessToken)
        }
    }

    // MARK: - Sign In & Multi-Workspace Switching

    func signInWithEmail(origin: String, email: String, password: String) async -> Bool {
        let cleanOrigin = normalizeOrigin(origin)
        guard !cleanOrigin.isEmpty else {
            authError = "请输入有效的服务器地址（如 https://home.example.com）"
            return false
        }
        isSigningIn = true
        authError = nil
        defer { isSigningIn = false }

        do {
            let deviceName = UIDevice.current.name
            let resp = try await api.signInEmail(
                origin: cleanOrigin,
                email: email.trimmingCharacters(in: .whitespacesAndNewlines),
                password: password,
                deviceName: deviceName
            )
            await activateNewSession(origin: cleanOrigin, response: resp)
            return true
        } catch {
            authError = error.localizedDescription
            return false
        }
    }

    func signInWithPlatformAssertion(origin: String, assertion: String) async -> Bool {
        let cleanOrigin = normalizeOrigin(origin)
        guard !cleanOrigin.isEmpty else {
            authError = "无效的工作空间地址"
            return false
        }
        isSigningIn = true
        authError = nil
        defer { isSigningIn = false }

        do {
            let resp = try await api.exchangeAssertion(
                origin: cleanOrigin,
                assertion: assertion.trimmingCharacters(in: .whitespacesAndNewlines),
                deviceName: UIDevice.current.name
            )
            await activateNewSession(origin: cleanOrigin, response: resp)
            return true
        } catch {
            authError = error.localizedDescription
            return false
        }
    }

    func signInWithOneTimeToken(origin: String, token: String) async -> Bool {
        let cleanOrigin = normalizeOrigin(origin)
        guard !cleanOrigin.isEmpty else {
            authError = "无效的工作空间地址"
            return false
        }
        isSigningIn = true
        authError = nil
        defer { isSigningIn = false }

        do {
            let resp = try await api.exchangeOwnerToken(
                origin: cleanOrigin,
                oneTimeToken: token.trimmingCharacters(in: .whitespacesAndNewlines),
                deviceName: UIDevice.current.name
            )
            await activateNewSession(origin: cleanOrigin, response: resp)
            return true
        } catch {
            authError = error.localizedDescription
            return false
        }
    }

    private func activateNewSession(origin: String, response: V2SessionResponse, preferredName: String? = nil) async {
        await stopRealtime()
        let conn = HomeConnection(
            id: response.homeId,
            homeInstanceId: response.homeId,
            name: preferredName ?? "VortoOne",
            origin: origin,
            role: response.role,
            deviceId: response.device.deviceId,
            lastUsedAt: Date()
        )
        WorkspaceVault.saveToken(response.token, for: conn.id)
        upsertWorkspace(conn)
        activeWorkspace = conn
        activeToken = response.token
        WorkspaceVault.setActiveWorkspaceId(conn.id)

        // Reset view state for clean switch
        bootstrap = nil
        conversations = .empty
        clearNotifications()
        approvals = []
        workbench = .empty
        messagesByChannel = [:]
        pendingOutbox = []
        isOfflineMode = false
        lastSyncedAt = nil
        typingHintByChannel = [:]
        toolHintByChannel = [:]
        navigationPath = NavigationPath()
        selectedTab = .messages
        await refreshAll()
        if response.role == .owner {
            await ensureSigningKeysBound()
        }
        await syncPushRegistrationIfAuthorized()
        await startRealtime()
    }

    func switchWorkspace(to target: HomeConnection) async {
        guard target.id != activeWorkspace?.id else { return }
        guard let token = WorkspaceVault.loadToken(for: target.id) else {
            bannerError = "该空间登录已失效，请重新登录"
            return
        }
        await stopRealtime()
        var updated = target
        updated.lastUsedAt = Date()
        upsertWorkspace(updated)
        activeWorkspace = updated
        activeToken = token
        WorkspaceVault.setActiveWorkspaceId(updated.id)

        bootstrap = nil
        conversations = .empty
        workbench = .empty
        messagesByChannel = [:]
        clearNotifications()
        approvals = []
        pendingOutbox = []
        isOfflineMode = false
        lastSyncedAt = nil
        navigationPath = NavigationPath()
        hydrateFromCache(workspaceId: updated.id)

        await refreshAll()
        await startRealtime()
    }

    func signOutCurrentWorkspace() async {
        guard let current = activeWorkspace, let token = activeToken else { return }
        await stopRealtime()
        try? await api.logout(origin: current.origin, token: token)
        WorkspaceVault.deleteToken(for: current.id)
        WorkspaceCache.clear(workspaceId: current.id)
        workspaces.removeAll { $0.id == current.id }
        WorkspaceVault.saveWorkspaces(workspaces)

        messagesByChannel = [:]
        clearNotifications()
        approvals = []
        conversations = .empty
        workbench = .empty
        bootstrap = nil
        devices = []
        pendingOutbox = []
        isOfflineMode = false
        lastSyncedAt = nil
        navigationPath = NavigationPath()

        if let next = workspaces.first, let nextToken = WorkspaceVault.loadToken(for: next.id) {
            activeWorkspace = next
            activeToken = nextToken
            WorkspaceVault.setActiveWorkspaceId(next.id)
            hydrateFromCache(workspaceId: next.id)
            await refreshAll()
            await startRealtime()
        } else {
            activeWorkspace = nil
            activeToken = nil
            WorkspaceVault.setActiveWorkspaceId(nil)
        }
    }

    // MARK: - Refresh Data & Offline Cache

    func refreshAll() async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        isRefreshing = true
        bannerError = nil
        defer { isRefreshing = false }

        do {
            async let bootTask = api.bootstrap(origin: ws.origin, token: token)
            async let convTask = api.conversations(origin: ws.origin, token: token)
            async let notifTask = api.notifications(origin: ws.origin, token: token, filter: "all", limit: 60)
            async let appTask = api.approvals(origin: ws.origin, token: token)
            async let wbTask: V2Workbench? = try? await api.workbench(origin: ws.origin, token: token)
            async let harnessTask: V2HarnessesResponse? = try? await api.harnesses(origin: ws.origin, token: token)

            let (boot, conv, notifs, apps, wb, harnessResp) = try await (
                bootTask, convTask, notifTask, appTask, wbTask, harnessTask
            )
            guard activeWorkspace?.id == ws.id, activeToken == token else { return }
            bootstrap = boot
            conversations = conv
            applyNotificationPage(notifs)
            approvals = apps
            if let wb {
                workbench = wb
            }
            if let harnessResp {
                harnesses = harnessResp.harnesses
                registeredProjects = harnessResp.projects ?? []
                mainHarness = harnessResp.mainHarness ?? "vortocode"
                mainHarnessSessions = harnessResp.mainHarnessSessions ?? [:]
                harnessRouting = harnessResp.routing
                if let qResp = try? await api.harnessQuotas(origin: ws.origin, token: token, refresh: false) {
                    guard activeWorkspace?.id == ws.id, activeToken == token else { return }
                    harnessQuotas = qResp.items
                    harnessQuotaAlerts = qResp.alerts ?? []
                    harnessQuotaRecoveries = qResp.recovered ?? []
                }
            } else if let activeHid = conv.agents.first(where: \.isPrivateAssistant)?.effectiveHarnessId {
                registeredProjects = []
                mainHarness = activeHid
                mainHarnessSessions = [:]
                harnessRouting = nil
                harnessQuotas = []
                harnessQuotaAlerts = []
                harnessQuotaRecoveries = []
            } else {
                registeredProjects = []
                mainHarness = "vortocode"
                mainHarnessSessions = [:]
                harnessRouting = nil
                harnessQuotas = []
                harnessQuotaAlerts = []
                harnessQuotaRecoveries = []
            }
            isOfflineMode = false
            lastSyncedAt = Date()

            var updated = ws
            updated.name = boot.home.name
            updated.userId = boot.me.id
            updated.userName = boot.me.name
            updated.userEmail = boot.me.email
            updated.role = boot.me.role
            updated.unreadBadge = totalUnreadMessages + apps.count
            updated.lastUsedAt = Date()
            activeWorkspace = updated
            upsertWorkspace(updated)
            persistCache()

            if !pendingOutbox.isEmpty {
                await flushPendingOutbox()
            }
        } catch MobileV2APIError.unauthorized(let msg) {
            bannerError = msg
        } catch {
            if bootstrap != nil || !conversations.dms.isEmpty || !conversations.channels.isEmpty {
                // Keep showing cached content calmly instead of flashing a red failure toast
                isOfflineMode = true
            } else {
                bannerError = error.localizedDescription
            }
        }
    }

    func hydrateFromCache(workspaceId: String) {
        guard let snap = WorkspaceCache.load(workspaceId: workspaceId),
              let userId = activeWorkspace?.userId, snap.bootstrap?.me.id == userId else { return }
        if bootstrap == nil { bootstrap = snap.bootstrap }
        if conversations.dms.isEmpty && conversations.channels.isEmpty { conversations = snap.conversations }
        if workbench == .empty { workbench = snap.workbench }
        if notifications.isEmpty { notifications = snap.notifications }
        if approvals.isEmpty { approvals = snap.approvals }
        if messagesByChannel.isEmpty { messagesByChannel = snap.messagesByChannel }
        if pendingOutbox.isEmpty { pendingOutbox = snap.pendingOutbox }
        lastSyncedAt = snap.savedAt
    }

    func persistCache() {
        guard let wsId = activeWorkspace?.id else { return }
        let snap = V2WorkspaceCacheSnapshot(
            savedAt: lastSyncedAt ?? Date(),
            bootstrap: bootstrap,
            conversations: conversations,
            workbench: workbench,
            notifications: notifications,
            approvals: approvals,
            messagesByChannel: messagesByChannel,
            pendingOutbox: pendingOutbox
        )
        WorkspaceCache.save(snap, workspaceId: wsId)
    }

    func clearLocalCache() {
        guard let wsId = activeWorkspace?.id else { return }
        WorkspaceCache.clear(workspaceId: wsId)
        lastSyncedAt = nil
        Haptics.light()
    }

    func refreshDevices() async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        if let list = try? await api.devices(origin: ws.origin, token: token) {
            devices = list
        }
    }

    func revokeDevice(_ deviceId: String) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        do {
            try await api.revokeDevice(origin: ws.origin, token: token, deviceId: deviceId)
            devices.removeAll { $0.deviceId == deviceId }
            if deviceId == ws.deviceId {
                await signOutCurrentWorkspace()
            }
        } catch {
            bannerError = error.localizedDescription
        }
    }

    func ensureSigningKeysBound() async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        do {
            let devicePub = try DeviceKeys.publicKey(.device)
            let approvalPub = try DeviceKeys.publicKey(.approval)
            _ = try await api.bindKeys(
                origin: ws.origin,
                token: token,
                deviceKey: devicePub,
                approvalKey: approvalPub
            )
            if let boot = try? await api.bootstrap(origin: ws.origin, token: token) {
                bootstrap = boot
            }
        } catch {
            // Non-fatal on devices without Secure Enclave in release
        }
    }

    // MARK: - Messaging & Threads

    func loadMessages(channelId: String, threadId: String = "", focusMessageId: String? = nil) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        let key = threadId.isEmpty ? channelId : "\(channelId)#\(threadId)"
        loadingChannelIds.insert(key)
        defer { loadingChannelIds.remove(key) }

        do {
            var list = try await api.messages(
                origin: ws.origin,
                token: token,
                channelId: channelId,
                limit: 80,
                threadId: threadId
            )
            if let focusMessageId, !list.contains(where: { $0.id == focusMessageId }) {
                if let focused = try? await api.messages(
                    origin: ws.origin, token: token, channelId: channelId, threadId: threadId, anchor: focusMessageId
                ), !focused.isEmpty {
                    list.insert(contentsOf: focused, at: 0)
                } else if activeWorkspace?.id == ws.id, activeToken == token {
                    bannerError = "暂时无法打开原卡片。它可能已删除，或你已没有查看权限。"
                }
            }
            guard activeWorkspace?.id == ws.id, activeToken == token else { return }
            // Keep any unsent outbox rows for this channel pinned at the bottom
            let queued = pendingOutbox
                .filter { $0.channelId == channelId && ($0.threadId ?? "") == threadId }
                .map { queuedMessageRow(from: $0) }
            messagesByChannel[key] = list + queued
            isOfflineMode = false
            persistCache()
            await realtime.subscribe(channelId: channelId)
            if threadId.isEmpty {
                try? await api.markChannelRead(origin: ws.origin, token: token, channelId: channelId)
            }
        } catch {
            if (messagesByChannel[key] ?? []).isEmpty {
                bannerError = error.localizedDescription
            } else {
                isOfflineMode = true
            }
        }
    }

    func uploadAttachment(
        filename: String,
        mimeType: String,
        data: Data,
        title: String? = nil,
        channelId: String? = nil
    ) async -> V2AttachmentRef? {
        guard let ws = activeWorkspace, let token = activeToken else { return nil }
        do {
            return try await api.uploadAttachment(
                origin: ws.origin,
                token: token,
                filename: filename,
                mimeType: mimeType,
                data: data,
                title: title,
                channelId: channelId
            )
        } catch {
            bannerError = error.localizedDescription
            Haptics.error()
            return nil
        }
    }

    func loadDocument(kind: V2DocumentKind, id: String) async throws -> V2DocumentDetail {
        guard let ws = activeWorkspace, let token = activeToken else {
            throw MobileV2APIError.unauthorized("尚未连接到工作空间")
        }
        return try await api.document(origin: ws.origin, token: token, kind: kind, id: id)
    }

    func loadDocumentFileData(id: String) async throws -> Data {
        guard let ws = activeWorkspace, let token = activeToken else {
            throw MobileV2APIError.unauthorized("尚未连接到工作空间")
        }
        return try await api.documentFileData(origin: ws.origin, token: token, id: id)
    }

    private func formatMessagePreviewBody(body: String, attachments: [V2AttachmentRef]) -> String {
        let trimmed = body.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !attachments.isEmpty else { return trimmed }
        let suffix = attachments.map { "[📎 \($0.name)](vorto-artifact://\($0.id))" }.joined(separator: "\n")
        return trimmed.isEmpty ? suffix : "\(trimmed)\n\n\(suffix)"
    }

    private func queuedMessageRow(from item: V2PendingOutboxMessage) -> V2Message {
        V2Message(
            id: item.clientId,
            channelId: item.channelId,
            threadId: item.threadId,
            author: V2MessageAuthor(type: "person", id: myUserId),
            body: formatMessagePreviewBody(body: item.body, attachments: item.attachments),
            meta: ["outbox": .bool(true)],
            clientId: item.clientId,
            createdAt: ISO8601DateFormatter().string(from: item.createdAt)
        )
    }

    func sendMessage(
        channelId: String,
        body: String,
        replyTo: String? = nil,
        threadId: String? = nil,
        attachments: [V2AttachmentRef] = []
    ) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        let trimmed = body.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty || !attachments.isEmpty else { return }

        let key = (threadId?.isEmpty == false) ? "\(channelId)#\(threadId!)" : channelId
        let clientId = "ios-\(UUID().uuidString.lowercased())"
        let displayBody = formatMessagePreviewBody(body: trimmed, attachments: attachments)
        let optimistic = V2Message(
            id: clientId,
            channelId: channelId,
            threadId: threadId,
            author: V2MessageAuthor(type: "person", id: myUserId),
            body: displayBody,
            clientId: clientId,
            createdAt: ISO8601DateFormatter().string(from: Date())
        )
        var list = messagesByChannel[key] ?? []
        list.append(optimistic)
        messagesByChannel[key] = list
        sendingChannelIds.insert(key)
        defer { sendingChannelIds.remove(key) }

        do {
            let sent = try await api.sendMessage(
                origin: ws.origin,
                token: token,
                channelId: channelId,
                body: trimmed,
                clientId: clientId,
                threadId: threadId,
                replyTo: replyTo,
                attachments: attachments
            )
            reconcileMessage(sent, inKey: key, replacingClientId: clientId)
            isOfflineMode = false
            persistCache()
            Haptics.light()
        } catch let MobileV2APIError.network(reason) {
            // Queue into persistent offline outbox instead of discarding the user's message
            let queued = V2PendingOutboxMessage(
                clientId: clientId,
                channelId: channelId,
                body: trimmed,
                threadId: threadId,
                replyTo: replyTo,
                attachments: attachments,
                createdAt: Date(),
                lastError: reason
            )
            pendingOutbox.append(queued)
            reconcileMessage(queuedMessageRow(from: queued), inKey: key, replacingClientId: clientId)
            isOfflineMode = true
            persistCache()
            Haptics.warning()
        } catch {
            messagesByChannel[key]?.removeAll { $0.id == clientId }
            bannerError = error.localizedDescription
            Haptics.error()
        }
    }

    func flushPendingOutbox() async {
        guard !isFlushingOutbox, !pendingOutbox.isEmpty else { return }
        guard let ws = activeWorkspace, let token = activeToken else { return }
        isFlushingOutbox = true
        defer { isFlushingOutbox = false }

        var remaining: [V2PendingOutboxMessage] = []
        for item in pendingOutbox {
            let key = (item.threadId?.isEmpty == false) ? "\(item.channelId)#\(item.threadId!)" : item.channelId
            do {
                let sent = try await api.sendMessage(
                    origin: ws.origin,
                    token: token,
                    channelId: item.channelId,
                    body: item.body,
                    clientId: item.clientId,
                    threadId: item.threadId,
                    replyTo: item.replyTo,
                    attachments: item.attachments
                )
                reconcileMessage(sent, inKey: key, replacingClientId: item.clientId)
            } catch {
                var failed = item
                failed.lastError = error.localizedDescription
                remaining.append(failed)
            }
        }
        pendingOutbox = remaining
        if remaining.isEmpty {
            isOfflineMode = false
        }
        persistCache()
    }

    func toggleReaction(channelId: String, messageId: String, reaction: String, threadId: String = "") async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        let key = threadId.isEmpty ? channelId : "\(channelId)#\(threadId)"
        let existing = messagesByChannel[key]?.first(where: { $0.id == messageId })?.reactions ?? []
        let alreadyMine = existing.first(where: { $0.reaction == reaction })?.reacted(by: myUserId) ?? false

        do {
            let updated = try await api.toggleReaction(
                origin: ws.origin,
                token: token,
                messageId: messageId,
                reaction: reaction,
                enabled: !alreadyMine
            )
            updateReactions(updated, messageId: messageId, inKey: key)
            Haptics.light()
        } catch {
            bannerError = error.localizedDescription
        }
    }

    func openPersonDM(userId: String) async -> ConversationItem? {
        guard let ws = activeWorkspace, let token = activeToken else { return nil }
        do {
            let opened = try await api.openDM(origin: ws.origin, token: token, userId: userId)
            await refreshAll()
            let all = ConversationDirectory.buildRows(from: conversations, filter: .all, search: "")
            return all.rows.first { $0.id == opened.channelId }
                ?? ConversationItem(
                    id: opened.channelId,
                    kind: .personDM,
                    title: opened.dm?.with.name ?? "私聊",
                    subtitle: "",
                    preview: "",
                    lastActivityAt: Date(),
                    unreadCount: 0,
                    mentionCount: 0,
                    muted: false,
                    isPrivateChannel: false,
                    isMember: true,
                    peerId: userId,
                    peerHandle: opened.dm?.with.handle,
                    isBusy: false,
                    busyDetail: nil
                )
        } catch {
            bannerError = error.localizedDescription
            return nil
        }
    }

    func openAgentDM(agentId: String) async -> ConversationItem? {
        guard let ws = activeWorkspace, let token = activeToken else { return nil }
        do {
            let opened = try await api.openDM(origin: ws.origin, token: token, agentId: agentId)
            await refreshAll()
            let all = ConversationDirectory.buildRows(from: conversations, filter: .all, search: "")
            if all.pinnedAssistant?.id == opened.channelId { return all.pinnedAssistant }
            return all.rows.first { $0.id == opened.channelId }
                ?? ConversationItem(
                    id: opened.channelId,
                    kind: .agentDM,
                    title: opened.dm?.with.name ?? "AI 专员",
                    subtitle: "",
                    preview: "",
                    lastActivityAt: Date(),
                    unreadCount: 0,
                    mentionCount: 0,
                    muted: false,
                    isPrivateChannel: false,
                    isMember: true,
                    peerId: agentId,
                    peerHandle: opened.dm?.with.handle,
                    isBusy: false,
                    busyDetail: nil
                )
        } catch {
            bannerError = error.localizedDescription
            return nil
        }
    }

    func createChannel(name: String, topic: String, visibility: String) async -> ConversationItem? {
        guard let ws = activeWorkspace, let token = activeToken else { return nil }
        do {
            let ch = try await api.createChannel(
                origin: ws.origin,
                token: token,
                name: name.trimmingCharacters(in: .whitespacesAndNewlines),
                topic: topic.trimmingCharacters(in: .whitespacesAndNewlines),
                visibility: visibility
            )
            await refreshAll()
            return ConversationDirectory.buildRows(from: conversations, filter: .all, search: "")
                .rows.first { $0.id == ch.id }
        } catch {
            bannerError = error.localizedDescription
            return nil
        }
    }

    func joinChannel(_ channelId: String) async -> ConversationItem? {
        guard let ws = activeWorkspace, let token = activeToken else { return nil }
        do {
            try await api.joinChannel(origin: ws.origin, token: token, channelId: channelId)
            await refreshAll()
            return ConversationDirectory.buildRows(from: conversations, filter: .all, search: "")
                .rows.first { $0.id == channelId }
        } catch {
            bannerError = error.localizedDescription
            return nil
        }
    }

    func toggleMute(channelId: String, currentlyMuted: Bool) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        do {
            try await api.setChannelMute(origin: ws.origin, token: token, channelId: channelId, muted: !currentlyMuted)
            await refreshAll()
        } catch {
            bannerError = error.localizedDescription
        }
    }

    func markConversationRead(_ channelId: String) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        try? await api.markChannelRead(origin: ws.origin, token: token, channelId: channelId)
        await refreshAll()
    }

    // MARK: - Activity Notifications & Approvals

    private func clearNotifications() {
        notifications = []
        notificationCursor = nil
        isLoadingMoreNotifications = false
        serverWaitingCount = nil
    }

    private func applyNotificationPage(_ page: V2NotificationsResponse, append: Bool = false) {
        if append {
            let known = Set(notifications.map(\.id))
            notifications += page.items.filter { !known.contains($0.id) }
        } else {
            notifications = page.items
        }
        notificationCursor = page.nextCursor
        serverWaitingCount = page.counts?["waiting"]
    }

    private func refreshNotifications() async {
        guard let ws = activeWorkspace, let token = activeToken,
              let page = try? await api.notifications(origin: ws.origin, token: token, limit: 60),
              activeWorkspace?.id == ws.id, activeToken == token else { return }
        applyNotificationPage(page)
        persistCache()
    }

    func loadMoreNotifications() async {
        guard !isLoadingMoreNotifications, let cursor = notificationCursor,
              let ws = activeWorkspace, let token = activeToken else { return }
        isLoadingMoreNotifications = true
        defer {
            if activeWorkspace?.id == ws.id, activeToken == token { isLoadingMoreNotifications = false }
        }
        guard let page = try? await api.notifications(origin: ws.origin, token: token, cursor: cursor, limit: 60),
              activeWorkspace?.id == ws.id, activeToken == token, notificationCursor == cursor else { return }
        applyNotificationPage(page, append: true)
    }

    func openWorkNotification(_ notice: V2Notification) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        do {
            let current = try await api.openNotification(origin: ws.origin, token: token, id: notice.id)
            guard activeWorkspace?.id == ws.id, activeToken == token,
                  let channelId = current.targetChannelId else { return }
            if conversationItem(for: channelId) == nil { await refreshAll() }
            guard activeWorkspace?.id == ws.id, activeToken == token else { return }
            guard let conversation = conversationItem(for: channelId) else {
                bannerError = "无法打开原话题。它可能已归档，或你已没有查看权限。"
                return
            }
            selectedTab = .messages
            navigationPath = NavigationPath()
            navigationPath.append(ConversationNoticeDestination(
                conversation: conversation, threadId: current.source.threadId, messageId: current.source.messageId
            ))
        } catch {
            guard activeWorkspace?.id == ws.id, activeToken == token else { return }
            await refreshNotifications()
            bannerError = "暂时无法打开这项待办。它可能已处理，或你已没有查看权限。"
        }
    }

    func markNotificationRead(_ notice: V2Notification) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        if let idx = notifications.firstIndex(where: { $0.id == notice.id }) {
            notifications[idx].readAt = ISO8601DateFormatter().string(from: Date())
        }
        try? await api.markNotificationsRead(origin: ws.origin, token: token, noticeId: notice.id)
    }

    func markAllNotificationsRead() async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        let nowStr = ISO8601DateFormatter().string(from: Date())
        for idx in notifications.indices where notifications[idx].readAt == nil {
            notifications[idx].readAt = nowStr
        }
        try? await api.markNotificationsRead(origin: ws.origin, token: token, readAll: true, filter: "all")
        Haptics.success()
    }

    func decideApproval(_ approval: V2Approval, approve: Bool, reason: String? = nil) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        guard !approval.requiresComputerOnly else {
            bannerError = "该高风险操作需要在电脑端 VortoOne 批准"
            return
        }
        decidingApprovalIds.insert(approval.id)
        defer { decidingApprovalIds.remove(approval.id) }

        do {
            if isOwner && bootstrap?.device.hasApprovalKey != true {
                await ensureSigningKeysBound()
            }
            let decided = try await api.decideApproval(
                origin: ws.origin,
                token: token,
                approvalId: approval.id,
                approve: approve,
                reason: reason,
                deviceId: isOwner ? ws.deviceId : nil,
                signer: isOwner ? DeviceSigner() : nil
            )
            approvals.removeAll { $0.id == decided.id }
            Haptics.success()
        } catch {
            bannerError = error.localizedDescription
            Haptics.error()
        }
    }

    enum DiscussionAction {
        case decide(option: Int, note: String)
        case sendBack(note: String)
        case stop
    }

    /// 取一次研讨（研讨卡、拍板卡共用）；取不到就保持原样，卡片显示正在加载。
    func loadDiscussion(channelId: String, id: String) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        if let shown = try? await api.discussion(origin: ws.origin, token: token, channelId: channelId, id: id) {
            discussions[id] = shown
        }
    }

    /// 拍板、退回或停止：拍板人（所有者、发起研讨的成员）由主服务核对；成功返回 true。
    func actOnDiscussion(channelId: String, id: String, _ action: DiscussionAction) async -> Bool {
        guard let ws = activeWorkspace, let token = activeToken else { return false }
        actingDiscussionIds.insert(id)
        defer { actingDiscussionIds.remove(id) }
        do {
            let result: V2Discussion
            switch action {
            case .decide(let option, let note):
                result = try await api.decideDiscussion(
                    origin: ws.origin, token: token, channelId: channelId, id: id, option: option, note: note
                )
            case .sendBack(let note):
                result = try await api.sendBackDiscussion(origin: ws.origin, token: token, channelId: channelId, id: id, note: note)
            case .stop:
                result = try await api.stopDiscussion(origin: ws.origin, token: token, channelId: channelId, id: id)
            }
            discussions[id] = result
            Haptics.success()
            return true
        } catch {
            bannerError = error.localizedDescription
            Haptics.error()
            return false
        }
    }

    enum GoalAction {
        case control(String)
        case decide(decisionId: String, option: String)
        case accept(deliveryId: String)
        case changes(deliveryId: String, note: String)
    }

    private func remember(_ view: V2GoalView, threadId: String? = nil) {
        if let goal = view.mission {
            goals[goal.id] = view
            if let thread = threadId ?? goal.threadId { goalIdByThread[thread] = goal.id }
        } else if let threadId {
            goalIdByThread[threadId] = ""
        }
    }

    /// 话题的目标（话题头用）；取不到就保持原样。
    func loadGoal(threadId: String) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        if let shown = try? await api.goal(origin: ws.origin, token: token, threadId: threadId) {
            remember(shown, threadId: threadId)
        }
    }

    /// 按目标编号取（话题里的拍板卡、交付卡用）。
    func loadGoal(id: String) async {
        guard let ws = activeWorkspace, let token = activeToken else { return }
        if let shown = try? await api.goal(origin: ws.origin, token: token, id: id) {
            remember(shown)
        }
    }

    /// 开始 / 暂停 / 继续 / 停止、拍板、验收：拍板人由主服务核对；成功返回 true。
    func actOnGoal(id: String, _ action: GoalAction) async -> Bool {
        guard let ws = activeWorkspace, let token = activeToken else { return false }
        actingGoalIds.insert(id)
        defer { actingGoalIds.remove(id) }
        do {
            let result: V2GoalView
            switch action {
            case .control(let verb):
                result = try await api.controlGoal(origin: ws.origin, token: token, id: id, action: verb)
            case .decide(let decisionId, let option):
                result = try await api.decideGoal(origin: ws.origin, token: token, id: id, decisionId: decisionId, option: option)
            case .accept(let deliveryId):
                result = try await api.concludeGoalDelivery(origin: ws.origin, token: token, id: id, deliveryId: deliveryId, action: "accept")
            case .changes(let deliveryId, let note):
                result = try await api.concludeGoalDelivery(
                    origin: ws.origin, token: token, id: id, deliveryId: deliveryId, action: "changes", note: note
                )
            }
            remember(result)
            Haptics.success()
            return true
        } catch {
            bannerError = error.localizedDescription
            Haptics.error()
            return false
        }
    }

    func createInvitation(email: String? = nil) async -> V2InvitationResponse? {
        guard let ws = activeWorkspace, let token = activeToken else { return nil }
        do {
            return try await api.createInvitation(origin: ws.origin, token: token, email: email)
        } catch {
            bannerError = error.localizedDescription
            return nil
        }
    }

    func createInvitationLink(email: String? = nil) async -> String? {
        let res = await createInvitation(email: email)
        return res?.platformJoinUrl ?? res?.url
    }

    func conversationItem(for channelId: String) -> ConversationItem? {
        let all = ConversationDirectory.buildRows(from: conversations, filter: .all, search: "")
        if all.pinnedAssistant?.id == channelId { return all.pinnedAssistant }
        return all.rows.first { $0.id == channelId }
    }

    func memberName(for userId: String?) -> String {
        guard let userId, !userId.isEmpty else { return "成员" }
        if userId == myUserId { return bootstrap?.me.name.isEmpty == false ? bootstrap!.me.name : "我" }
        return conversations.members.first(where: { $0.userId == userId })?.name ?? "团队成员"
    }

    func agent(for agentId: String?) -> V2Agent? {
        guard let agentId, !agentId.isEmpty else { return nil }
        return conversations.agents.first { $0.id == agentId }
    }

    // MARK: - Realtime WebSocket Handling

    private func startRealtime() async {
        await stopRealtime()
        guard let ws = activeWorkspace, let token = activeToken else { return }
        let stream = await realtime.connect(origin: ws.origin, token: token)
        realtimeTask = Task { [weak self] in
            for await frame in stream {
                guard let self, !Task.isCancelled else { return }
                await self.handleRealtimeFrame(frame)
            }
        }
    }

    private func stopRealtime() async {
        realtimeTask?.cancel()
        realtimeTask = nil
        isConnectedRealtime = false
        await realtime.disconnect()
    }

    private func handleRealtimeFrame(_ frame: V2RealtimeFrame) async {
        switch frame {
        case .ready:
            isConnectedRealtime = true
            isOfflineMode = false
            await refreshNotifications()
            if !pendingOutbox.isEmpty {
                Task { await self.flushPendingOutbox() }
            }
        case .messageCreated(let channelId, let msg):
            let key = (msg.threadId?.isEmpty == false) ? "\(channelId)#\(msg.threadId!)" : channelId
            reconcileMessage(msg, inKey: key, replacingClientId: msg.clientId)
            typingHintByChannel.removeValue(forKey: channelId)
            persistCache()
        case .messageReactions(let channelId, let messageId, let reactions):
            updateReactions(reactions, messageId: messageId, inKey: channelId)
        case .agentTyping(let channelId, let agentId):
            let name = agent(for: agentId)?.name ?? "助理"
            typingHintByChannel[channelId] = "\(name) 正在输入…"
        case .agentTool(let channelId, let agentId, let tool, let detail, _):
            if let tool, !tool.isEmpty {
                let name = agent(for: agentId)?.name ?? "助理"
                toolHintByChannel[channelId] = detail?.isEmpty == false ? "\(name)：\(detail!)" : "\(name) 正在执行 \(tool)…"
            } else {
                toolHintByChannel.removeValue(forKey: channelId)
            }
        case .runFinished(let channelId, _, _, _):
            typingHintByChannel.removeValue(forKey: channelId)
            toolHintByChannel.removeValue(forKey: channelId)
        case .approvalCreated(_, let approval):
            if !approvals.contains(where: { $0.id == approval.id }) {
                approvals.insert(approval, at: 0)
            }
        case .approvalDecided(_, let approval):
            approvals.removeAll { $0.id == approval.id }
        case .notificationUpserted(let notice):
            if let idx = notifications.firstIndex(where: { $0.id == notice.id }) {
                notifications[idx] = notice
            } else {
                notifications.insert(notice, at: 0)
            }
            persistCache()
        case .notificationRemoved(let id):
            if let index = notifications.firstIndex(where: { $0.id == id }) {
                notifications.remove(at: index)
                persistCache()
            }
        case .notificationCounts(_, let waiting):
            serverWaitingCount = waiting
        default:
            break
        }
    }

    // MARK: - Helpers

    private func reconcileMessage(_ msg: V2Message, inKey key: String, replacingClientId: String?) {
        var list = messagesByChannel[key] ?? []
        if let cid = replacingClientId, let idx = list.firstIndex(where: { $0.id == cid || $0.clientId == cid }) {
            list[idx] = msg
        } else if let idx = list.firstIndex(where: { $0.id == msg.id }) {
            list[idx] = msg
        } else {
            list.append(msg)
        }
        messagesByChannel[key] = list
    }

    private func updateReactions(_ reactions: [V2ReactionCount], messageId: String, inKey key: String) {
        guard var list = messagesByChannel[key],
              let idx = list.firstIndex(where: { $0.id == messageId }) else { return }
        list[idx].reactions = reactions
        messagesByChannel[key] = list
    }

    private func upsertWorkspace(_ conn: HomeConnection) {
        if let idx = workspaces.firstIndex(where: { $0.id == conn.id }) {
            workspaces[idx] = conn
        } else {
            workspaces.insert(conn, at: 0)
        }
        workspaces.sort { $0.lastUsedAt > $1.lastUsedAt }
        WorkspaceVault.saveWorkspaces(workspaces)
    }

    private func normalizeOrigin(_ raw: String) -> String {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return "" }
        if !text.hasPrefix("http://") && !text.hasPrefix("https://") {
            text = "https://\(text)"
        }
        while text.hasSuffix("/") { text.removeLast() }
        guard let url = URL(string: text), url.scheme != nil, url.host != nil else { return "" }
        return text
    }
}
