import MobileCore
import SwiftUI

struct ConversationNoticeDestination: Hashable {
    let conversation: ConversationItem
    let threadId: String?
    let messageId: String?
}

/// Tab 1：协作消息主屏（团队优先关系模型：私人助理 / 团队频道 / 团队同事 / 共享 AI 专员；单人空间自动折叠空团队区块）。
struct MessagesTabView: View {
    @ObservedObject var store: WorkspaceStore
    @State private var showWorkspaceSwitcher: Bool = false
    @State private var showNewConversation: Bool = false
    @State private var showAddServer: Bool = false

    private var visibleFilters: [MessageFilter] {
        // 个人模式本质是 1 人团队：当没有其他成员且没有团队频道时，隐藏团队专属筛选胶囊
        if store.isPersonalWorkspace && store.conversations.channels.isEmpty {
            return [.all, .unread, .agent]
        }
        return MessageFilter.allCases
    }

    private func filterTitle(_ f: MessageFilter) -> String {
        switch f {
        case .dm: return "同事"
        default: return f.title
        }
    }

    var body: some View {
        NavigationStack(path: $store.navigationPath) {
            let projection = store.directoryProjection
            let showGroupedTeamSections = store.messageFilter == .all
                && store.searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty

            List {
                // Offline / Outbox Status Pill (calm, non-intrusive)
                if store.isOfflineMode || !store.pendingOutbox.isEmpty {
                    Section {
                        OfflineStatusPill(
                            isOffline: store.isOfflineMode,
                            lastSyncedAt: store.lastSyncedAt,
                            pendingCount: store.pendingOutbox.count,
                            onRetry: {
                                Task {
                                    await store.refreshAll()
                                    await store.flushPendingOutbox()
                                }
                            }
                        )
                    }
                    .listRowInsets(EdgeInsets(top: 6, leading: 16, bottom: 2, trailing: 16))
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                }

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

                // Pinned Private Assistant (Sky-tinted living anchor — clearly marked private)
                if let assistant = projection.pinnedAssistant {
                    Section {
                        Button {
                            store.navigationPath.append(assistant)
                        } label: {
                            PinnedAssistantRow(item: assistant)
                        }
                        .buttonStyle(.plain)
                        .listRowInsets(EdgeInsets(top: 6, leading: 16, bottom: 8, trailing: 16))
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                        .accessibilityIdentifier("messages.pinnedAssistant")
                    }
                }

                // Team-First Clear Relationship Sections vs Filtered Flat Stream
                if projection.rows.isEmpty && projection.pinnedAssistant == nil {
                    Section {
                        emptyStateView
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                } else if showGroupedTeamSections {
                    let channels = projection.rows.filter { $0.kind == .channel }
                    let teammates = projection.rows.filter { $0.kind == .personDM }
                    let specialists = projection.rows.filter { $0.kind == .agentDM }

                    if !channels.isEmpty {
                        conversationGroupSection(
                            title: "团队频道",
                            subtitle: "同事与 AI 共同协作",
                            count: channels.count,
                            tint: Palette.accent,
                            items: channels
                        )
                    }
                    if !teammates.isEmpty {
                        conversationGroupSection(
                            title: "团队同事",
                            subtitle: "成员私聊",
                            count: teammates.count,
                            tint: Palette.okText,
                            items: teammates
                        )
                    }
                    if !specialists.isEmpty {
                        conversationGroupSection(
                            title: store.isPersonalWorkspace ? "AI 专员" : "共享 AI 专员",
                            subtitle: store.isPersonalWorkspace ? "按需分派专业工作" : "团队共享 · 频道内 @ 即可呼叫",
                            count: specialists.count,
                            tint: Palette.accent,
                            items: specialists
                        )
                    }
                } else {
                    Section {
                        ForEach(projection.rows) { item in
                            conversationRowButton(item)
                        }
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(Palette.bg.ignoresSafeArea())
            .searchable(
                text: $store.searchText,
                placement: .navigationBarDrawer(displayMode: .automatic),
                prompt: store.isPersonalWorkspace ? "搜索助理、专员或对话" : "搜索频道、同事或共享 AI"
            )
            .refreshable {
                await store.refreshAll()
            }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .principal) {
                    Button {
                        showWorkspaceSwitcher = true
                    } label: {
                        HStack(spacing: 8) {
                            ZStack(alignment: .topTrailing) {
                                WorkspaceMonogramBadge(
                                    name: store.currentWorkspaceName,
                                    logoUrl: store.bootstrap?.home.logo,
                                    size: 24
                                )
                                if store.otherWorkspacesUnread > 0 {
                                    Circle()
                                        .fill(Palette.dangerText)
                                        .frame(width: 7, height: 7)
                                        .overlay(Circle().stroke(Palette.bg, lineWidth: 1.5))
                                        .offset(x: 2, y: -2)
                                }
                            }
                            Text(store.currentWorkspaceName)
                                .font(.system(size: 16, weight: .bold))
                                .foregroundStyle(Palette.ink)
                                .lineLimit(1)
                            Image(systemName: "chevron.down")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundStyle(Palette.inkMuted)
                        }
                        .padding(.horizontal, 6)
                        .padding(.vertical, 4)
                        .contentShape(Rectangle())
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
            .navigationDestination(for: ConversationNoticeDestination.self) { target in
                ConversationDetailView(
                    store: store, conversation: target.conversation,
                    threadId: target.threadId, focusMessageId: target.messageId
                )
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

    @ViewBuilder
    private func conversationGroupSection(
        title: String,
        subtitle: String,
        count: Int,
        tint: Color,
        items: [ConversationItem]
    ) -> some View {
        Section {
            ForEach(items) { item in
                conversationRowButton(item)
            }
        } header: {
            VortoSectionHeader(title: title, subtitle: subtitle, count: count, tint: tint)
                .padding(.top, 4)
                .padding(.bottom, 2)
        }
    }

    private func conversationRowButton(_ item: ConversationItem) -> some View {
        Button {
            store.navigationPath.append(item)
        } label: {
            ConversationRow(item: item, isPersonalWorkspace: store.isPersonalWorkspace)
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
                    Text("去工作台")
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
                    AgentAvatarBadge(
                        name: firstBusy.agent.name,
                        isPrivateAssistant: firstBusy.agent.isPrivateAssistant,
                        isBusy: true,
                        appearance: firstBusy.agent.appearance,
                        size: 22
                    )
                    Text("\(firstBusy.agent.name)：\(firstBusy.status.detail ?? "正在处理任务…")")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(Palette.ink)
                        .lineLimit(1)
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(Palette.inkMuted)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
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
                ForEach(visibleFilters) { f in
                    let active = store.messageFilter == f
                    Button {
                        withAnimation(.easeInOut(duration: 0.16)) {
                            store.messageFilter = f
                        }
                    } label: {
                        Text(filterTitle(f))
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
            AgentAvatarBadge(
                name: item.title,
                isPrivateAssistant: true,
                isBusy: item.isBusy,
                appearance: item.appearance,
                size: 46,
                showPresence: true
            )

            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(item.title)
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                        .lineLimit(1)
                    SectionTagPill(
                        text: item.subtitle.hasPrefix("私人助理 · ") ? item.subtitle : "私人助理 · 仅你可见",
                        tint: Palette.accent
                    )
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
        .padding(.vertical, 11)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(scheme == .dark ? Color(red: 0.09, green: 0.12, blue: 0.18) : Palette.sidebar)
                .overlay(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .strokeBorder(Palette.accent.opacity(scheme == .dark ? 0.28 : 0.16), lineWidth: 1)
                )
        )
    }
}

// MARK: - Unified Team Conversation Row

private struct ConversationRow: View {
    let item: ConversationItem
    let isPersonalWorkspace: Bool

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
                        let roleLabel = item.subtitle.isEmpty ? (isPersonalWorkspace ? "AI 专员" : "共享 AI") : item.subtitle
                        SectionTagPill(text: roleLabel, tint: Palette.accent)
                    } else if item.kind == .personDM {
                        SectionTagPill(text: "同事", tint: Palette.okText)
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
            AgentAvatarBadge(
                name: item.title,
                isPrivateAssistant: true,
                isBusy: item.isBusy,
                appearance: item.appearance,
                size: 46,
                showPresence: true
            )
        case .agentDM:
            AgentAvatarBadge(
                name: item.title,
                isPrivateAssistant: false,
                isBusy: item.isBusy,
                appearance: item.appearance,
                size: 46
            )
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
