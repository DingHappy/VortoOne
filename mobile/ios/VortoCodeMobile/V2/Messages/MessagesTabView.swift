import MobileCore
import SwiftUI

/// Tab 1：消息优先主屏（空间切换 + 条件灵动条 + 置顶私人助理 + 频道/真人私聊/团队专员统一流）。
struct MessagesTabView: View {
    @ObservedObject var store: WorkspaceStore
    @State private var showWorkspaceSwitcher: Bool = false
    @State private var showNewConversation: Bool = false
    @State private var showAddServer: Bool = false

    var body: some View {
        NavigationStack(path: $store.navigationPath) {
            let projection = store.directoryProjection

            List {
                // Conditional Live Action Strip (Approvals or Busy AI)
                if store.pendingApprovalCount > 0 || !store.busyAgents.isEmpty {
                    Section {
                        liveStatusBanner
                    }
                    .listRowInsets(EdgeInsets(top: 6, leading: 16, bottom: 4, trailing: 16))
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                }

                // Compact Filter Pills
                Section {
                    filterStrip
                }
                .listRowInsets(EdgeInsets(top: 4, leading: 0, bottom: 6, trailing: 0))
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)

                // Pinned Private Assistant (Sky-tinted living anchor)
                if let assistant = projection.pinnedAssistant {
                    Section {
                        Button {
                            store.navigationPath.append(assistant)
                        } label: {
                            PinnedAssistantRow(item: assistant)
                        }
                        .buttonStyle(.plain)
                        .listRowInsets(EdgeInsets(top: 6, leading: 16, bottom: 6, trailing: 16))
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                        .accessibilityIdentifier("messages.pinnedAssistant")
                    }
                }

                // Flat Native IM Conversation Stream
                Section {
                    if projection.rows.isEmpty && projection.pinnedAssistant == nil {
                        emptyStateView
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    } else {
                        ForEach(projection.rows) { item in
                            Button {
                                store.navigationPath.append(item)
                            } label: {
                                ConversationRow(item: item)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .listRowInsets(EdgeInsets(top: 10, leading: 16, bottom: 10, trailing: 16))
                            .listRowBackground(Palette.bg)
                            .accessibilityIdentifier("messages.row.\(item.id)")
                            .swipeActions(edge: .leading, allowsFullSwipe: true) {
                                if item.unreadCount > 0 {
                                    Button {
                                        Task { await store.markConversationRead(item.id) }
                                    } label: {
                                        Label("标为已读", systemImage: "checkmark.circle")
                                    }
                                    .tint(Palette.accent)
                                }
                            }
                            .swipeActions(edge: .trailing) {
                                if item.kind == .channel {
                                    Button {
                                        Task { await store.toggleMute(channelId: item.id, currentlyMuted: item.muted) }
                                    } label: {
                                        Label(
                                            item.muted ? "取消静音" : "静音",
                                            systemImage: item.muted ? "bell.fill" : "bell.slash.fill"
                                        )
                                    }
                                    .tint(.orange)
                                }
                            }
                        }
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(Palette.bg.ignoresSafeArea())
            .searchable(text: $store.searchText, placement: .navigationBarDrawer(displayMode: .automatic), prompt: "搜索频道、同事或 AI")
            .refreshable {
                await store.refreshAll()
            }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        showWorkspaceSwitcher = true
                    } label: {
                        ZStack(alignment: .topTrailing) {
                            WorkspaceMonogramBadge(
                                name: store.currentWorkspaceName,
                                logoUrl: store.bootstrap?.home.logo,
                                size: 28
                            )
                            if store.otherWorkspacesUnread > 0 {
                                Circle()
                                    .fill(Palette.dangerText)
                                    .frame(width: 8, height: 8)
                                    .offset(x: 2, y: -2)
                            }
                        }
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("messages.workspaceAvatar")
                }

                ToolbarItem(placement: .principal) {
                    Button {
                        showWorkspaceSwitcher = true
                    } label: {
                        HStack(spacing: 5) {
                            Text(store.currentWorkspaceName)
                                .font(.system(size: 16, weight: .bold))
                                .foregroundStyle(Palette.ink)
                                .lineLimit(1)
                            Image(systemName: "chevron.down")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundStyle(Palette.inkMuted)
                        }
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("messages.workspaceSwitcher")
                }

                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        showNewConversation = true
                    } label: {
                        Image(systemName: "square.and.pencil")
                            .font(.system(size: 16, weight: .semibold))
                    }
                    .accessibilityIdentifier("messages.composeButton")
                }
            }
            .navigationDestination(for: ConversationItem.self) { item in
                ConversationDetailView(store: store, conversation: item)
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
            .sheet(isPresented: $showNewConversation) {
                NewConversationSheet(store: store) { opened in
                    showNewConversation = false
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                        store.navigationPath.append(opened)
                    }
                }
            }
            .sheet(isPresented: $showAddServer) {
                SelfHostConnectSheet(store: store)
            }
        }
    }

    // MARK: - Live Status Strip

    @ViewBuilder
    private var liveStatusBanner: some View {
        if store.pendingApprovalCount > 0 {
            Button {
                store.activityFilter = .waiting
                store.selectedTab = .activity
            } label: {
                HStack(spacing: 10) {
                    Circle()
                        .fill(Palette.warnText)
                        .frame(width: 8, height: 8)
                    Text("\(store.pendingApprovalCount) 项操作等你批准")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(.white)
                    Spacer()
                    Text("去拍板")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.85))
                    Image(systemName: "chevron.right")
                        .font(.system(size: 11, weight: .bold))
                        .foregroundStyle(.white.opacity(0.7))
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .background(
                    Capsule(style: .continuous)
                        .fill(Color(red: 0.11, green: 0.12, blue: 0.14))
                        .overlay(
                            Capsule(style: .continuous)
                                .strokeBorder(Color.white.opacity(0.14), lineWidth: 1)
                        )
                )
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("messages.pendingApprovalPill")
        } else if let firstBusy = store.busyAgents.first {
            Button {
                Task {
                    if let target = await store.openAgentDM(agentId: firstBusy.agent.id) {
                        store.navigationPath.append(target)
                    }
                }
            } label: {
                HStack(spacing: 10) {
                    Image(systemName: "sparkles")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Palette.accent)
                    Text("\(firstBusy.agent.name)：\(firstBusy.status.detail ?? "正在处理任务…")")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(Palette.ink)
                        .lineLimit(1)
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(Palette.inkMuted)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 9)
                .background(
                    Capsule(style: .continuous)
                        .fill(Palette.accentSoft)
                )
            }
            .buttonStyle(.plain)
        }
    }

    // MARK: - Filter Chips

    private var filterStrip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(MessageFilter.allCases) { f in
                    let active = store.messageFilter == f
                    Button {
                        withAnimation(.easeInOut(duration: 0.16)) {
                            store.messageFilter = f
                        }
                    } label: {
                        Text(f.title)
                            .font(.system(size: 13, weight: active ? .semibold : .medium))
                            .foregroundStyle(active ? Palette.bg : Palette.inkMuted)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 7)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(active ? Palette.ink : Palette.surfaceMuted)
                            )
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("messages.filter.\(f.rawValue)")
                }
            }
            .padding(.horizontal, 16)
        }
    }

    // MARK: - Empty State

    private var emptyStateView: some View {
        VStack(spacing: 12) {
            Image(systemName: store.searchText.isEmpty ? "bubble.left.and.bubble.right" : "magnifyingglass")
                .font(.system(size: 30, weight: .light))
                .foregroundStyle(Palette.inkMuted.opacity(0.6))
            Text(store.searchText.isEmpty ? "还没有符合条件的对话" : "未找到「\(store.searchText)」相关会话")
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(Palette.inkMuted)
            if store.messageFilter != .all {
                Button("查看全部消息") {
                    store.messageFilter = .all
                }
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(Palette.accent)
            } else {
                Button("发起新对话") {
                    showNewConversation = true
                }
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(Palette.accent)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 54)
    }
}

// MARK: - Pinned Private Assistant Row

private struct PinnedAssistantRow: View {
    let item: ConversationItem
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        HStack(spacing: 12) {
            AgentAvatarBadge(name: item.title, isPrivateAssistant: true, isBusy: item.isBusy, size: 46, showPresence: true)

            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(item.title)
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                        .lineLimit(1)
                    SectionTagPill(text: "私人助理", tint: Palette.accent)
                    Spacer()
                    if let dt = item.lastActivityAt {
                        Text(CompactDateFormat.short(dt))
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)
                    }
                }

                HStack(spacing: 6) {
                    Text(item.isBusy ? (item.busyDetail ?? "正在处理你的请求…") : item.preview)
                        .font(.system(size: 14))
                        .foregroundStyle(item.isBusy ? Palette.accent : Palette.inkMuted)
                        .lineLimit(1)
                    Spacer(minLength: 4)
                    if item.unreadCount > 0 {
                        UnreadCountPill(count: item.unreadCount)
                    }
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(scheme == .dark ? Color(red: 0.09, green: 0.12, blue: 0.18) : Color(red: 0.94, green: 0.97, blue: 1.0))
                .overlay(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .strokeBorder(Palette.accent.opacity(scheme == .dark ? 0.25 : 0.14), lineWidth: 1)
                )
        )
    }
}

// MARK: - Flat Native IM Conversation Row

private struct ConversationRow: View {
    let item: ConversationItem

    var body: some View {
        HStack(spacing: 12) {
            avatarView

            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(item.title)
                        .font(.system(size: 16, weight: item.unreadCount > 0 || item.mentionCount > 0 ? .bold : .semibold))
                        .foregroundStyle(Palette.ink)
                        .lineLimit(1)

                    if item.kind == .agentDM {
                        SectionTagPill(text: "AI", tint: Palette.accent)
                    } else if item.muted {
                        Image(systemName: "bell.slash.fill")
                            .font(.system(size: 11))
                            .foregroundStyle(Palette.inkMuted.opacity(0.65))
                    }

                    Spacer(minLength: 4)

                    if let dt = item.lastActivityAt {
                        Text(CompactDateFormat.short(dt))
                            .font(.system(size: 12))
                            .foregroundStyle(item.unreadCount > 0 ? Palette.accent : Palette.inkMuted)
                    }
                }

                HStack(spacing: 6) {
                    if item.mentionCount > 0 {
                        Text("@你")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundStyle(Palette.dangerText)
                    }

                    Text(item.isBusy ? (item.busyDetail ?? "正在工作…") : item.preview)
                        .font(.system(size: 14))
                        .foregroundStyle(item.isBusy ? Palette.warnText : Palette.inkMuted)
                        .lineLimit(1)

                    Spacer(minLength: 4)

                    if item.mentionCount > 0 {
                        UnreadCountPill(count: item.mentionCount, emphasized: true)
                    } else if item.unreadCount > 0 {
                        UnreadCountPill(count: item.unreadCount)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var avatarView: some View {
        switch item.kind {
        case .privateAssistant:
            AgentAvatarBadge(name: item.title, isPrivateAssistant: true, isBusy: item.isBusy, size: 46, showPresence: true)
        case .agentDM:
            AgentAvatarBadge(name: item.title, isPrivateAssistant: false, isBusy: item.isBusy, size: 46)
        case .personDM:
            PersonAvatar(name: item.title, online: true, size: 46)
        case .channel:
            ChannelIconBadge(isPrivate: item.isPrivateChannel, size: 46)
        }
    }
}

// MARK: - Multi-Workspace Switcher Sheet

struct WorkspaceSwitcherSheet: View {
    @ObservedObject var store: WorkspaceStore
    let onAddWorkspace: () -> Void
    @Environment(\.dismiss) private var dismiss

    private var additionalPlatformWorkspaces: [PlatformWorkspaceItem] {
        let localIds = Set(store.workspaces.flatMap { [$0.id, $0.homeInstanceId] })
        return store.platformWorkspaces.filter { !localIds.contains($0.homeId) }
    }

    var body: some View {
        NavigationStack {
            List {
                Section("已连接的工作空间") {
                    ForEach(store.workspaces) { ws in
                        let isActive = ws.id == store.activeWorkspace?.id
                        Button {
                            Task {
                                await store.switchWorkspace(to: ws)
                                dismiss()
                            }
                        } label: {
                            HStack(spacing: 12) {
                                WorkspaceMonogramBadge(name: ws.name, size: 38)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(ws.name)
                                        .font(.system(size: 15, weight: .semibold))
                                        .foregroundStyle(Palette.ink)
                                    Text("\(ws.role.displayTitle) · \(ws.origin.replacingOccurrences(of: "https://", with: ""))")
                                        .font(.system(size: 12))
                                        .foregroundStyle(Palette.inkMuted)
                                        .lineLimit(1)
                                }
                                Spacer()
                                if isActive {
                                    Image(systemName: "checkmark.circle.fill")
                                        .foregroundStyle(Palette.accent)
                                } else if ws.unreadBadge > 0 {
                                    UnreadCountPill(count: ws.unreadBadge)
                                }
                            }
                            .padding(.vertical, 2)
                        }
                    }
                }

                if !additionalPlatformWorkspaces.isEmpty {
                    Section("账号下的其他空间") {
                        ForEach(additionalPlatformWorkspaces) { item in
                            let connecting = store.connectingHomeId == item.homeId
                            Button {
                                Task {
                                    if await store.connectPlatformWorkspace(item) {
                                        dismiss()
                                    }
                                }
                            } label: {
                                HStack(spacing: 12) {
                                    WorkspaceMonogramBadge(name: item.name, size: 38)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(item.name)
                                            .font(.system(size: 15, weight: .semibold))
                                            .foregroundStyle(Palette.ink)
                                        Text("\(item.role.displayTitle) · \(item.online == false ? "离线" : "在线")")
                                            .font(.system(size: 12))
                                            .foregroundStyle(item.online == false ? Palette.inkMuted : Palette.okText)
                                    }
                                    Spacer()
                                    if connecting {
                                        ProgressView().tint(Palette.accent)
                                    } else {
                                        Text("进入")
                                            .font(.system(size: 13, weight: .semibold))
                                            .foregroundStyle(Palette.accent)
                                    }
                                }
                                .padding(.vertical, 2)
                            }
                            .disabled(store.connectingHomeId != nil)
                        }
                    }
                }

                Section {
                    if !store.isPlatformSignedIn {
                        Button {
                            Task {
                                if await store.signInWithPlatformOAuth() {
                                    dismiss()
                                }
                            }
                        } label: {
                            Label("登录 VortoOne 账号以发现全部空间", systemImage: "person.badge.key")
                                .font(.system(size: 15, weight: .medium))
                                .foregroundStyle(Palette.accent)
                        }
                    }

                    Button {
                        onAddWorkspace()
                    } label: {
                        Label("添加自建服务器空间", systemImage: "plus.circle.fill")
                            .font(.system(size: 15, weight: .medium))
                            .foregroundStyle(Palette.accent)
                    }
                }
            }
            .navigationTitle("切换工作空间")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("完成") { dismiss() }
                }
            }
            .task {
                if store.isPlatformSignedIn {
                    await store.loadPlatformWorkspaces()
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}
