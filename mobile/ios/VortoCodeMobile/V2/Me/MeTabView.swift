import MobileCore
import SwiftUI

/// Tab 3：团队与空间（暖纸质编辑排版，彻底告别系统设置表单感：团队架构、人-AI 协作关系、多空间与安全同步）。
struct MeTabView: View {
    @ObservedObject var store: WorkspaceStore

    @State private var showWorkspaceSwitcher: Bool = false
    @State private var showAddServer: Bool = false
    @State private var showSignOutConfirm: Bool = false
    @State private var generatedInvite: V2InvitationResponse?
    @State private var showInviteSheet: Bool = false
    @State private var showDiagnostics: Bool = false

    @Environment(\.colorScheme) private var scheme

    private var displayName: String {
        let n = store.bootstrap?.me.name ?? store.activeWorkspace?.userName ?? ""
        return n.isEmpty ? "VortoOne 用户" : n
    }

    private var displayEmail: String {
        store.bootstrap?.me.email ?? store.activeWorkspace?.userEmail ?? ""
    }

    private var canInvite: Bool {
        store.isOwner || (store.bootstrap?.home.permissions.contains("invite_people") == true)
    }

    private var teamModeBadge: String {
        let count = max(1, store.conversations.members.count)
        return store.isPersonalWorkspace ? "个人模式（1 人空间）" : "\(count) 人协作团队"
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    // 1. Space & Identity Hero Card
                    workspaceHeroCard

                    // 2. Team & AI Relationship Map (Personal = 1-person Team automatically)
                    teamAndAIMatrixSection

                    // 3. 管理（只读）：持有「看用量」「看审计」的人才显示（ADR-039 第 4 步）
                    if store.canViewUsage || store.canViewAudit {
                        adminReadSection
                    }

                    // 3. Security, Devices & Offline Sync
                    securityAndSyncSection

                    // 4. Appearance & Diagnostics
                    appearanceAndAccountSection
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
                .padding(.bottom, 32)
            }
            .background(Palette.bg.ignoresSafeArea())
            .refreshable {
                await store.refreshAll()
            }
            .navigationTitle("团队")
            .navigationBarTitleDisplayMode(.large)
            .confirmationDialog(
                "确认退出 \(store.currentWorkspaceName)？",
                isPresented: $showSignOutConfirm,
                titleVisibility: .visible
            ) {
                Button("确认退出", role: .destructive) {
                    Task { await store.signOutCurrentWorkspace() }
                }
                Button("取消", role: .cancel) {}
            } message: {
                Text("将撤销本设备在该空间的移动会话并清除本地令牌与离线缓存。")
            }
            .sheet(isPresented: $showWorkspaceSwitcher) {
                WorkspaceSwitcherSheet(
                    store: store,
                    onAddWorkspace: {
                        showWorkspaceSwitcher = false
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                            showAddServer = true
                        }
                    }
                )
            }
            .sheet(isPresented: $showAddServer) {
                SelfHostConnectSheet(store: store)
            }
            .sheet(isPresented: $showInviteSheet) {
                if let invite = generatedInvite {
                    InviteLinkGeneratedSheet(invite: invite)
                }
            }
        }
    }

    // MARK: - 1. Workspace & Identity Hero Card

    private var workspaceHeroCard: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                WorkspaceMonogramBadge(
                    name: store.currentWorkspaceName,
                    logoUrl: store.bootstrap?.home.logo,
                    size: 46
                )
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Text(store.currentWorkspaceName)
                            .font(.system(size: 18, weight: .bold))
                            .foregroundStyle(Palette.ink)
                            .lineLimit(1)
                    }
                    HStack(spacing: 6) {
                        SectionTagPill(
                            text: teamModeBadge,
                            tint: store.isPersonalWorkspace ? Palette.accent : Palette.okText
                        )
                        HStack(spacing: 4) {
                            Circle()
                                .fill(store.isOfflineMode ? Palette.warnText : (store.isConnectedRealtime ? Palette.okText : Palette.accent))
                                .frame(width: 6, height: 6)
                            Text(store.isOfflineMode ? "离线浏览" : (store.isConnectedRealtime ? "与电脑端实时同步" : "正在连接…"))
                                .font(.system(size: 11, weight: .medium))
                                .foregroundStyle(Palette.inkMuted)
                        }
                    }
                }
                Spacer()
            }

            Divider().opacity(0.6)

            // Current Member Identity Row
            HStack(spacing: 10) {
                PersonAvatar(name: displayName, online: !store.isOfflineMode, size: 36)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(displayName)
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(Palette.ink)
                        SectionTagPill(
                            text: (store.bootstrap?.me.role ?? store.activeWorkspace?.role ?? .member).displayTitle,
                            tint: store.isOwner ? Palette.accent : Palette.okText
                        )
                    }
                    if !displayEmail.isEmpty {
                        Text(displayEmail)
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)
                    }
                }
                Spacer()
            }

            // Primary Quick Actions
            HStack(spacing: 10) {
                Button {
                    showWorkspaceSwitcher = true
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "square.stack.3d.up")
                            .font(.system(size: 13, weight: .semibold))
                        Text("切换空间")
                            .font(.system(size: 13, weight: .semibold))
                        if store.workspaces.count > 1 {
                            Text("\(store.workspaces.count)")
                                .font(.system(size: 11, weight: .bold).monospacedDigit())
                                .padding(.horizontal, 5)
                                .padding(.vertical, 1)
                                .background(Capsule().fill(Palette.accent.opacity(0.14)))
                        }
                    }
                    .foregroundStyle(Palette.ink)
                    .frame(maxWidth: .infinity)
                    .frame(height: 38)
                    .background(
                        RoundedRectangle(cornerRadius: 11, style: .continuous)
                            .fill(Palette.surface)
                            .overlay(
                                RoundedRectangle(cornerRadius: 11, style: .continuous)
                                    .strokeBorder(Palette.borderStrong.opacity(0.6), lineWidth: 1)
                            )
                    )
                }
                .buttonStyle(.plain)

                if canInvite {
                    Button {
                        Task {
                            if let invite = await store.createInvitation() {
                                generatedInvite = invite
                                showInviteSheet = true
                            }
                        }
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "person.badge.plus")
                                .font(.system(size: 13, weight: .semibold))
                            Text("邀请成员")
                                .font(.system(size: 13, weight: .semibold))
                        }
                        .foregroundStyle(Palette.onInk)
                        .frame(maxWidth: .infinity)
                        .frame(height: 38)
                        .background(
                            RoundedRectangle(cornerRadius: 11, style: .continuous)
                                .fill(Palette.ink)
                        )
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(16)
        .background(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .fill(
                    LinearGradient(
                        colors: scheme == .dark
                            ? [Color(red: 0.10, green: 0.13, blue: 0.19), Palette.surface]
                            : [Palette.sidebar, Palette.surface],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 20, style: .continuous)
                        .strokeBorder(Palette.accent.opacity(scheme == .dark ? 0.22 : 0.15), lineWidth: 1)
                )
                .shadow(color: Color.black.opacity(scheme == .dark ? 0.24 : 0.04), radius: 10, y: 3)
        )
    }

    // MARK: - 2. Team & AI Collaboration Matrix

    private var teamAndAIMatrixSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            // Compact Team Structure Summary Strip
            HStack(spacing: 10) {
                statMiniCard(
                    value: "\(max(1, store.conversations.members.count))",
                    label: "成员",
                    icon: "person.2.fill",
                    tint: Palette.okText
                )
                statMiniCard(
                    value: "\(store.conversations.agents.count)",
                    label: "AI 成员",
                    icon: "sparkles",
                    tint: Palette.accent
                )
                statMiniCard(
                    value: "\(store.conversations.channels.filter(\.isMember).count)",
                    label: "协作频道",
                    icon: "number",
                    tint: Palette.warnText
                )
            }

            // Teammates Card (Gracefully invites collaboration in 1-person mode)
            VortoSectionHeader(
                title: "团队成员",
                subtitle: store.isPersonalWorkspace ? "个人即 1 人团队" : "可随时发起真人私聊",
                count: max(1, store.conversations.members.count),
                tint: Palette.okText
            )

            VortoEditorialCard(padding: 0) {
                if store.otherMembers.isEmpty {
                    HStack(spacing: 12) {
                        PersonAvatar(name: displayName, online: true, size: 38)
                        VStack(alignment: .leading, spacing: 3) {
                            Text("当前为个人空间（1 人团队）")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(Palette.ink)
                            Text("邀请同事加入后，这里会自动展示成员列表并启用频道与共享 AI 协作。")
                                .font(.system(size: 12))
                                .foregroundStyle(Palette.inkMuted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer(minLength: 4)
                    }
                    .padding(14)
                } else {
                    VStack(spacing: 0) {
                        ForEach(Array(store.conversations.members.enumerated()), id: \.element.id) { idx, member in
                            HStack(spacing: 12) {
                                PersonAvatar(name: member.name, online: true, size: 38)
                                VStack(alignment: .leading, spacing: 2) {
                                    HStack(spacing: 6) {
                                        Text(member.name)
                                            .font(.system(size: 15, weight: .semibold))
                                            .foregroundStyle(Palette.ink)
                                        if member.userId == store.myUserId {
                                            SectionTagPill(text: "我", tint: Palette.accent)
                                        } else {
                                            SectionTagPill(text: member.role.displayTitle, tint: Palette.okText)
                                        }
                                    }
                                    Text("@\(member.handle)")
                                        .font(.system(size: 12))
                                        .foregroundStyle(Palette.inkMuted)
                                }
                                Spacer()
                                if member.userId != store.myUserId {
                                    Button("私聊") {
                                        openMemberDM(member.userId)
                                    }
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(Palette.accent)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 6)
                                    .background(Capsule().fill(Palette.accentSoft))
                                    .buttonStyle(.plain)
                                }
                            }
                            .padding(.horizontal, 14)
                            .padding(.vertical, 11)

                            if idx < store.conversations.members.count - 1 {
                                Divider().padding(.leading, 64)
                            }
                        }
                    }
                }
            }

            // AI Agents Card (Private Assistant vs Shared Specialists clearly differentiated)
            VortoSectionHeader(
                title: "AI 协作角色",
                subtitle: "形象与职责与电脑端完全一致",
                count: store.conversations.agents.count,
                tint: Palette.accent
            )

            VortoEditorialCard(padding: 0) {
                if store.conversations.agents.isEmpty {
                    Text("暂未配置 AI 专员")
                        .font(.system(size: 13))
                        .foregroundStyle(Palette.inkMuted)
                        .padding(14)
                } else {
                    let orderedAgents = (store.privateAssistantAgent.map { [$0] } ?? []) + store.sharedSpecialists
                    let statusMap = Dictionary(uniqueKeysWithValues: store.conversations.agentStatus.map { ($0.agentId, $0) })
                    VStack(spacing: 0) {
                        ForEach(Array(orderedAgents.enumerated()), id: \.element.id) { idx, agent in
                            let st = statusMap[agent.id]
                            let busy = st?.isBusy == true
                            let managerName = agent.reportsToAgentId.flatMap { store.agent(for: $0)?.name }

                            HStack(spacing: 12) {
                                AgentAvatarBadge(
                                    name: agent.name,
                                    isPrivateAssistant: agent.isPrivateAssistant,
                                    isBusy: busy,
                                    appearance: agent.appearance,
                                    size: 40,
                                    showPresence: agent.isPrivateAssistant || busy
                                )
                                VStack(alignment: .leading, spacing: 3) {
                                    HStack(spacing: 6) {
                                        Text(agent.name)
                                            .font(.system(size: 15, weight: .semibold))
                                            .foregroundStyle(Palette.ink)
                                        SectionTagPill(
                                            text: agent.isPrivateAssistant ? "私人助理" : (store.isPersonalWorkspace ? "专员" : "共享专员"),
                                            tint: agent.isPrivateAssistant ? Palette.accent : Palette.infoText
                                        )
                                    }
                                    Text(agentSubtitle(agent: agent, status: st, managerName: managerName))
                                        .font(.system(size: 12))
                                        .foregroundStyle(busy ? Palette.warnText : Palette.inkMuted)
                                        .lineLimit(1)
                                }
                                Spacer()
                                if agent.canTalk != false {
                                    Button("对话") {
                                        openAgentChat(agent.id)
                                    }
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(Palette.ink)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 6)
                                    .background(
                                        Capsule()
                                            .fill(Palette.surfaceMuted)
                                            .overlay(Capsule().strokeBorder(Palette.border, lineWidth: 1))
                                    )
                                    .buttonStyle(.plain)
                                }
                            }
                            .padding(.horizontal, 14)
                            .padding(.vertical, 11)

                            if idx < orderedAgents.count - 1 {
                                Divider().padding(.leading, 66)
                            }
                        }
                    }
                }
            }
        }
    }

    private func agentSubtitle(agent: V2Agent, status: V2AgentStatus?, managerName: String?) -> String {
        if status?.isBusy == true {
            return status?.detail ?? "正在执行任务…"
        }
        var parts: [String] = []
        if !agent.role.isEmpty {
            parts.append(agent.role)
        } else {
            parts.append("@\(agent.handle)")
        }
        if let managerName, !managerName.isEmpty {
            parts.append("汇报给 \(managerName)")
        } else if agent.isPrivateAssistant {
            parts.append("仅你可见")
        }
        return parts.joined(separator: " · ")
    }

    private func statMiniCard(value: String, label: String, icon: String, tint: Color) -> some View {
        VortoEditorialCard(padding: 12, cornerRadius: 14) {
            HStack(spacing: 8) {
                Image(systemName: icon)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(tint)
                    .frame(width: 26, height: 26)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(tint.opacity(0.12)))
                VStack(alignment: .leading, spacing: 1) {
                    Text(value)
                        .font(.system(size: 16, weight: .bold).monospacedDigit())
                        .foregroundStyle(Palette.ink)
                    Text(label)
                        .font(.system(size: 11))
                        .foregroundStyle(Palette.inkMuted)
                }
                Spacer(minLength: 0)
            }
        }
    }

    // MARK: - 管理（只读）

    private var adminReadSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            VortoSectionHeader(title: "管理", subtitle: "手机上只能查看，修改请到电脑上")

            VortoEditorialCard(padding: 0) {
                VStack(spacing: 0) {
                    if store.canViewUsage {
                        adminLink(icon: "chart.bar", title: "用量", subtitle: "这个月每个人用了多少") {
                            UsageReadView(store: store)
                        }
                    }
                    if store.canViewUsage && store.canViewAudit {
                        Divider().padding(.leading, 56)
                    }
                    if store.canViewAudit {
                        adminLink(icon: "list.bullet.rectangle", title: "团队审计", subtitle: "谁做了哪些管理操作") {
                            TeamAuditReadView(store: store)
                        }
                    }
                }
            }
        }
    }

    private func adminLink<Destination: View>(icon: String, title: String, subtitle: String,
                                              @ViewBuilder destination: @escaping () -> Destination) -> some View {
        NavigationLink {
            destination()
        } label: {
            HStack(spacing: 12) {
                iconTile(icon, tint: Palette.ink)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title)
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                    Text(subtitle)
                        .font(.system(size: 12))
                        .foregroundStyle(Palette.inkMuted)
                }
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(Palette.inkMuted.opacity(0.6))
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 12)
            .contentShape(Rectangle())        // 整行都能点，不只是有字的地方
        }
        .buttonStyle(.plain)
    }

    // MARK: - 3. Security, Devices & Offline Sync

    private var securityAndSyncSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            VortoSectionHeader(title: "安全与多端接力", subtitle: "Face ID 签名 · 设备 · 离线缓存")

            VortoEditorialCard(padding: 0) {
                VStack(spacing: 0) {
                    HStack(spacing: 12) {
                        iconTile("person.badge.key.fill", tint: Palette.accent)
                        VStack(alignment: .leading, spacing: 2) {
                            Text("VortoOne 统一账号")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(Palette.ink)
                            if store.isCurrentWorkspaceInPlatformDirectory {
                                Text(store.platformEmail.map { "已同步至 \($0) 的多空间目录" } ?? "已同步至统一工作空间目录")
                                    .font(.system(size: 12))
                                    .foregroundStyle(Palette.inkMuted)
                            } else {
                                Text("关联后可在其他手机与电脑一键免密切换此空间")
                                    .font(.system(size: 12))
                                    .foregroundStyle(Palette.inkMuted)
                            }
                        }
                        Spacer()
                        if store.isCurrentWorkspaceInPlatformDirectory {
                            SectionTagPill(text: "已关联", tint: Palette.okText)
                        } else if store.isBindingPlatform {
                            ProgressView()
                                .controlSize(.small)
                        } else {
                            Button("立即关联") {
                                Task { _ = await store.bindCurrentWorkspaceToPlatform() }
                            }
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(Palette.accent)
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 12)

                    Divider().padding(.leading, 56)

                    HStack(spacing: 12) {
                        iconTile("bell.badge.fill", tint: Palette.okText)
                        VStack(alignment: .leading, spacing: 2) {
                            Text("远程消息推送")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(Palette.ink)
                            Text(store.isPushEnabled ? "端到端密文推送已开启，锁屏可接收提醒" : "开启后在后台与锁屏也能及时收到消息与审批")
                                .font(.system(size: 12))
                                .foregroundStyle(Palette.inkMuted)
                        }
                        Spacer()
                        if store.isPushEnabled {
                            SectionTagPill(text: "已开启", tint: Palette.okText)
                        } else if store.isEnablingPush {
                            ProgressView()
                                .controlSize(.small)
                        } else {
                            Button("开启推送") {
                                Task { _ = await store.requestAndEnableRemotePush() }
                            }
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(Palette.accent)
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 12)

                    Divider().padding(.leading, 56)

                    if store.isOwner {
                        HStack(spacing: 12) {
                            iconTile("faceid", tint: Palette.accent)
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Face ID 审批钥匙")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(Palette.ink)
                                Text(store.bootstrap?.device.hasApprovalKey == true ? "已绑定 Secure Enclave 安全芯片" : "绑定后可在手机直接拍板关键操作")
                                    .font(.system(size: 12))
                                    .foregroundStyle(Palette.inkMuted)
                            }
                            Spacer()
                            if store.bootstrap?.device.hasApprovalKey == true {
                                SectionTagPill(text: "已启用", tint: Palette.okText)
                            } else {
                                Button("立即绑定") {
                                    Task { await store.ensureSigningKeysBound() }
                                }
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(Palette.accent)
                            }
                        }
                        .padding(.horizontal, 14)
                        .padding(.vertical, 12)

                        Divider().padding(.leading, 56)
                    }

                    NavigationLink {
                        DevicesManagementView(store: store)
                    } label: {
                        HStack(spacing: 12) {
                            iconTile("iphone.gen3", tint: Palette.ink)
                            VStack(alignment: .leading, spacing: 2) {
                                Text("已登录设备管理")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(Palette.ink)
                                Text("查看或一键吊销其他手机会话")
                                    .font(.system(size: 12))
                                    .foregroundStyle(Palette.inkMuted)
                            }
                            Spacer()
                            Image(systemName: "chevron.right")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(Palette.inkMuted.opacity(0.6))
                        }
                        .padding(.horizontal, 14)
                        .padding(.vertical, 12)
                    }
                    .buttonStyle(.plain)

                    Divider().padding(.leading, 56)

                    HStack(spacing: 12) {
                        iconTile("arrow.triangle.2.circlepath.circle", tint: Palette.okText)
                        VStack(alignment: .leading, spacing: 2) {
                            Text("本地离线缓存")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(Palette.ink)
                            let syncText = store.lastSyncedAt.map { "上次同步 \(CompactDateFormat.short($0))" } ?? "尚未缓存"
                            Text("\(store.localCacheSizeText) · \(syncText)")
                                .font(.system(size: 12))
                                .foregroundStyle(Palette.inkMuted)
                        }
                        Spacer()
                        Button("清除") {
                            store.clearLocalCache()
                        }
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(Palette.inkMuted)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 12)
                }
            }
        }
    }

    // MARK: - 4. Appearance & Account

    private var appearanceAndAccountSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            VortoSectionHeader(title: "外观与账号")

            VortoEditorialCard(padding: 14) {
                VStack(alignment: .leading, spacing: 14) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("界面外观")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(Palette.ink)
                        Picker("界面外观", selection: $store.appearance) {
                            Text("跟随系统").tag("system")
                            Text("浅色").tag("light")
                            Text("深色").tag("dark")
                        }
                        .pickerStyle(.segmented)
                    }

                    Divider()

                    DisclosureGroup("连接与版本诊断", isExpanded: $showDiagnostics) {
                        VStack(alignment: .leading, spacing: 6) {
                            diagnosticRow("空间地址", store.activeWorkspace?.origin ?? "—")
                            diagnosticRow("设备编号", store.activeWorkspace?.deviceId ?? "—")
                            diagnosticRow("实时通道", store.isConnectedRealtime ? "WebSocket 在线" : "待重连")
                            diagnosticRow("待发队列", "\(store.pendingOutbox.count) 条")
                            diagnosticRow("版本", "VortoOne iOS \(AppVersionInfo.shortVersion) · v2")
                        }
                        .padding(.top, 8)
                    }
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(Palette.ink)

                    Divider()

                    Button(role: .destructive) {
                        showSignOutConfirm = true
                    } label: {
                        HStack {
                            Spacer()
                            Text("退出当前工作空间")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(Palette.dangerText)
                            Spacer()
                        }
                        .frame(height: 38)
                        .background(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .fill(Palette.dangerBg)
                        )
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("me.signOutButton")
                }
            }
        }
    }

    private func iconTile(_ name: String, tint: Color) -> some View {
        Image(systemName: name)
            .font(.system(size: 15, weight: .semibold))
            .foregroundStyle(tint)
            .frame(width: 32, height: 32)
            .background(RoundedRectangle(cornerRadius: 9, style: .continuous).fill(tint.opacity(0.11)))
    }

    private func diagnosticRow(_ label: String, _ value: String) -> some View {
        HStack {
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(Palette.inkMuted)
            Spacer()
            Text(value)
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(Palette.ink)
                .lineLimit(1)
        }
    }

    private func openMemberDM(_ userId: String) {
        Task {
            if let target = await store.openPersonDM(userId: userId) {
                store.selectedTab = .messages
                store.navigationPath = NavigationPath()
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) {
                    store.navigationPath.append(target)
                }
            }
        }
    }

    private func openAgentChat(_ agentId: String) {
        Task {
            if let target = await store.openAgentDM(agentId: agentId) {
                store.selectedTab = .messages
                store.navigationPath = NavigationPath()
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) {
                    store.navigationPath.append(target)
                }
            }
        }
    }
}

// MARK: - Devices Management View

private struct DevicesManagementView: View {
    @ObservedObject var store: WorkspaceStore

    var body: some View {
        List {
            if store.devices.isEmpty {
                Text("暂无已登记的移动设备")
                    .foregroundStyle(Palette.inkMuted)
            } else {
                ForEach(store.devices) { dev in
                    HStack(spacing: 12) {
                        Image(systemName: dev.platform == "ios" ? "iphone" : "laptopcomputer")
                            .font(.system(size: 20))
                            .foregroundStyle(dev.current ? Palette.accent : Palette.inkMuted)
                            .frame(width: 30)
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(spacing: 6) {
                                Text(dev.name)
                                    .font(.system(size: 15, weight: .semibold))
                                if dev.current {
                                    SectionTagPill(text: "本机", tint: Palette.okText)
                                }
                            }
                            Text(dev.hasApprovalKey ? "已绑定安全芯片审批钥匙" : "标准协作会话")
                                .font(.system(size: 12))
                                .foregroundStyle(Palette.inkMuted)
                        }
                        Spacer()
                        if !dev.current {
                            Button("移除", role: .destructive) {
                                Task { await store.revokeDevice(dev.deviceId) }
                            }
                            .font(.system(size: 13, weight: .medium))
                        }
                    }
                }
            }
        }
        .navigationTitle("已登录设备")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            await store.refreshDevices()
        }
    }
}

// MARK: - Invite Link Sheet

private struct InviteLinkGeneratedSheet: View {
    let invite: V2InvitationResponse
    @State private var copied: Bool = false
    @Environment(\.dismiss) private var dismiss

    private var primaryLink: String {
        invite.platformJoinUrl ?? invite.url ?? ""
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 18) {
                Image(systemName: "person.badge.plus.fill")
                    .font(.system(size: 40))
                    .foregroundStyle(Palette.accent)
                    .padding(.top, 16)

                Text("邀请已生成")
                    .font(.system(size: 20, weight: .bold))

                Text("发送给团队成员，对方登录 VortoOne 后输入邀请码或打开链接即可一键加入当前空间。")
                    .font(.system(size: 14))
                    .foregroundStyle(Palette.inkMuted)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 24)

                if let code = invite.platformCode, !code.isEmpty {
                    VStack(spacing: 6) {
                        Text("统一邀请码")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(Palette.inkMuted)
                        Text(code)
                            .font(.system(size: 22, weight: .bold, design: .monospaced))
                            .foregroundStyle(Palette.ink)
                            .textSelection(.enabled)
                    }
                    .padding(.vertical, 12)
                    .frame(maxWidth: .infinity)
                    .background(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .fill(Palette.accentSoft)
                    )
                    .padding(.horizontal, 20)
                }

                if !primaryLink.isEmpty {
                    Text(primaryLink)
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(Palette.ink)
                        .padding(12)
                        .frame(maxWidth: .infinity)
                        .background(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .fill(Palette.surfaceMuted)
                        )
                        .padding(.horizontal, 20)
                }

                HStack(spacing: 12) {
                    Button {
                        UIPasteboard.general.string = invite.platformCode ?? primaryLink
                        copied = true
                        Haptics.success()
                    } label: {
                        Label(copied ? "已复制" : (invite.platformCode != nil ? "复制邀请码" : "复制链接"), systemImage: copied ? "checkmark" : "doc.on.doc")
                            .font(.system(size: 15, weight: .semibold))
                            .frame(maxWidth: .infinity)
                            .frame(height: 46)
                            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Palette.ink))
                            .foregroundStyle(Palette.bg)
                    }

                    if !primaryLink.isEmpty {
                        ShareLink(item: primaryLink) {
                            Label("分享", systemImage: "square.and.arrow.up")
                                .font(.system(size: 15, weight: .semibold))
                                .frame(width: 96, height: 46)
                                .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Palette.surfaceMuted))
                                .foregroundStyle(Palette.ink)
                        }
                    }
                }
                .padding(.horizontal, 20)

                Spacer()
            }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                }
            }
        }
        .presentationDetents([.medium])
    }
}
