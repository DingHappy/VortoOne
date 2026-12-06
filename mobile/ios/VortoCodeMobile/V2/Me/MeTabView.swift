import MobileCore
import SwiftUI

/// Tab 3：我的（个人名片、团队与 AI 名录、空间切换、邀请成员、安全钥匙、设备管理与外观设置）。
struct MeTabView: View {
    @ObservedObject var store: WorkspaceStore

    @State private var showWorkspaceSwitcher: Bool = false
    @State private var showAddServer: Bool = false
    @State private var showSignOutConfirm: Bool = false
    @State private var generatedInvite: V2InvitationResponse?
    @State private var showInviteSheet: Bool = false
    @State private var showDiagnostics: Bool = false

    private var displayName: String {
        let n = store.bootstrap?.me.name ?? store.activeWorkspace?.userName ?? ""
        return n.isEmpty ? "VortoOne 用户" : n
    }

    private var displayEmail: String {
        store.bootstrap?.me.email ?? store.activeWorkspace?.userEmail ?? ""
    }

    var body: some View {
        NavigationStack {
            List {
                // Profile Header
                Section {
                    HStack(spacing: 14) {
                        PersonAvatar(name: displayName, online: store.isConnectedRealtime, size: 54)
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 6) {
                                Text(displayName)
                                    .font(.system(size: 18, weight: .bold))
                                    .foregroundStyle(Palette.ink)
                                SectionTagPill(
                                    text: (store.bootstrap?.me.role ?? store.activeWorkspace?.role ?? .member).displayTitle,
                                    tint: store.isOwner ? Palette.accent : Palette.okText
                                )
                            }
                            if !displayEmail.isEmpty {
                                Text(displayEmail)
                                    .font(.system(size: 13))
                                    .foregroundStyle(Palette.inkMuted)
                            }
                            HStack(spacing: 5) {
                                Circle()
                                    .fill(store.isConnectedRealtime ? Palette.okText : Palette.warnText)
                                    .frame(width: 7, height: 7)
                                Text(store.isConnectedRealtime ? "已连接到 \(store.currentWorkspaceName)" : "正在同步 \(store.currentWorkspaceName)…")
                                    .font(.system(size: 12))
                                    .foregroundStyle(Palette.inkMuted)
                            }
                        }
                    }
                    .padding(.vertical, 6)
                }

                // Workspace & Team
                Section("工作空间与团队") {
                    Button {
                        showWorkspaceSwitcher = true
                    } label: {
                        HStack {
                            Label("切换或添加工作空间", systemImage: "square.stack.3d.up")
                                .foregroundStyle(Palette.ink)
                            Spacer()
                            Text("\(store.workspaces.count) 个")
                                .font(.system(size: 13))
                                .foregroundStyle(Palette.inkMuted)
                            Image(systemName: "chevron.right")
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundStyle(Palette.inkMuted.opacity(0.6))
                        }
                    }

                    NavigationLink {
                        TeamRosterView(store: store)
                    } label: {
                        HStack {
                            Label("团队成员与 AI 名录", systemImage: "person.2")
                            Spacer()
                            Text("\(store.conversations.members.count) 人 · \(store.conversations.agents.count) AI")
                                .font(.system(size: 13))
                                .foregroundStyle(Palette.inkMuted)
                        }
                    }

                    if store.isOwner || (store.bootstrap?.home.permissions.contains("invite_people") == true) {
                        Button {
                            Task {
                                if let invite = await store.createInvitation() {
                                    generatedInvite = invite
                                    showInviteSheet = true
                                }
                            }
                        } label: {
                            Label("邀请新成员加入空间", systemImage: "person.badge.plus")
                                .foregroundStyle(Palette.accent)
                        }
                    }
                }

                // Security & Devices
                Section("安全与设备") {
                    if store.isOwner {
                        HStack {
                            Label("Face ID 审批钥匙", systemImage: "faceid")
                            Spacer()
                            if store.bootstrap?.device.hasApprovalKey == true {
                                Text("已绑定安全芯片")
                                    .font(.system(size: 13, weight: .medium))
                                    .foregroundStyle(Palette.okText)
                            } else {
                                Button("立即绑定") {
                                    Task { await store.ensureSigningKeysBound() }
                                }
                                .font(.system(size: 13, weight: .semibold))
                            }
                        }
                    }

                    NavigationLink {
                        DevicesManagementView(store: store)
                    } label: {
                        Label("已登录设备管理", systemImage: "iphone.gen3")
                    }
                }

                // Appearance & Diagnostics
                Section("偏好与诊断") {
                    Picker(selection: $store.appearance) {
                        Text("跟随系统").tag("system")
                        Text("浅色").tag("light")
                        Text("深色").tag("dark")
                    } label: {
                        Label("界面外观", systemImage: "circle.lefthalf.filled")
                    }

                    DisclosureGroup("连接与版本诊断", isExpanded: $showDiagnostics) {
                        LabeledContent("空间地址", value: store.activeWorkspace?.origin ?? "—")
                        LabeledContent("设备编号", value: store.activeWorkspace?.deviceId ?? "—")
                        LabeledContent("实时通道", value: store.isConnectedRealtime ? "WebSocket 在线" : "待重连")
                        LabeledContent("版本", value: "VortoOne iOS 0.3.25 · v2")
                    }
                    .font(.system(size: 14))
                }

                // Sign Out
                Section {
                    Button(role: .destructive) {
                        showSignOutConfirm = true
                    } label: {
                        HStack {
                            Spacer()
                            Text("退出当前工作空间")
                                .fontWeight(.semibold)
                            Spacer()
                        }
                    }
                    .accessibilityIdentifier("me.signOutButton")
                }
            }
            .navigationTitle("我的")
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
                Text("将撤销本设备在该空间的移动会话并清除本地令牌。")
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
}

// MARK: - Team & AI Roster View

private struct TeamRosterView: View {
    @ObservedObject var store: WorkspaceStore

    var body: some View {
        List {
            Section("团队成员（\(store.conversations.members.count)）") {
                ForEach(store.conversations.members) { member in
                    HStack(spacing: 12) {
                        PersonAvatar(name: member.name, online: true, size: 38)
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                Text(member.name)
                                    .font(.system(size: 15, weight: .semibold))
                                if member.userId == store.myUserId {
                                    SectionTagPill(text: "我", tint: Palette.accent)
                                }
                            }
                            Text("@\(member.handle) · \(member.role.displayTitle)")
                                .font(.system(size: 12))
                                .foregroundStyle(Palette.inkMuted)
                        }
                        Spacer()
                        if member.userId != store.myUserId {
                            Button("发消息") {
                                Task {
                                    if let target = await store.openPersonDM(userId: member.userId) {
                                        store.selectedTab = .messages
                                        store.navigationPath = NavigationPath()
                                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) {
                                            store.navigationPath.append(target)
                                        }
                                    }
                                }
                            }
                            .font(.system(size: 13, weight: .semibold))
                            .buttonStyle(.bordered)
                        }
                    }
                }
            }

            Section("AI 助理与专员（\(store.conversations.agents.count)）") {
                ForEach(store.conversations.agents) { agent in
                    HStack(spacing: 12) {
                        AgentAvatarBadge(name: agent.name, isPrivateAssistant: agent.isPrivateAssistant, size: 38)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(agent.name)
                                .font(.system(size: 15, weight: .semibold))
                            Text(agent.role.isEmpty ? "@\(agent.handle)" : agent.role)
                                .font(.system(size: 12))
                                .foregroundStyle(Palette.inkMuted)
                        }
                        Spacer()
                        if agent.canTalk != false {
                            Button("对话") {
                                Task {
                                    if let target = await store.openAgentDM(agentId: agent.id) {
                                        store.selectedTab = .messages
                                        store.navigationPath = NavigationPath()
                                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) {
                                            store.navigationPath.append(target)
                                        }
                                    }
                                }
                            }
                            .font(.system(size: 13, weight: .semibold))
                            .buttonStyle(.bordered)
                        }
                    }
                }
            }
        }
        .navigationTitle("团队名录")
        .navigationBarTitleDisplayMode(.inline)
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
                    VStack(spacing: 4) {
                        Text("统一邀请码")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(Palette.inkMuted)
                        Text(code)
                            .font(.system(size: 18, weight: .bold, design: .monospaced))
                            .foregroundStyle(Palette.accent)
                    }
                    .padding(.vertical, 10)
                    .frame(maxWidth: .infinity)
                    .background(RoundedRectangle(cornerRadius: 12).fill(Palette.accentSoft))
                    .padding(.horizontal, 20)
                }

                if !primaryLink.isEmpty {
                    Text(primaryLink)
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(Palette.ink)
                        .padding(12)
                        .frame(maxWidth: .infinity)
                        .background(RoundedRectangle(cornerRadius: 12).fill(Palette.surfaceMuted))
                        .padding(.horizontal, 20)
                }

                HStack(spacing: 12) {
                    Button {
                        UIPasteboard.general.string = invite.platformCode ?? primaryLink
                        copied = true
                        Haptics.success()
                    } label: {
                        Label(copied ? "已复制" : (invite.platformCode != nil ? "复制邀请码" : "复制链接"),
                              systemImage: copied ? "checkmark" : "doc.on.doc")
                            .font(.system(size: 15, weight: .semibold))
                            .frame(maxWidth: .infinity)
                            .frame(height: 46)
                            .background(RoundedRectangle(cornerRadius: 12).fill(Palette.ink))
                            .foregroundStyle(Palette.bg)
                    }

                    if let shareURL = URL(string: primaryLink) {
                        ShareLink(item: shareURL) {
                            Label("分享", systemImage: "square.and.arrow.up")
                                .font(.system(size: 15, weight: .semibold))
                                .frame(width: 96, height: 46)
                                .background(RoundedRectangle(cornerRadius: 12).fill(Palette.surfaceMuted))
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
