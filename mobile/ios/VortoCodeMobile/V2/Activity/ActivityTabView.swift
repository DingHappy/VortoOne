import MobileCore
import SwiftUI

/// Tab 2：团队工作台（对齐桌面端 HomePage：等你拍板、正在进行的 AI 与 Mission、交付物与团队知识阅读、例行工作与通知动态）。
struct ActivityTabView: View {
    @ObservedObject var store: WorkspaceStore

    @State private var rejectTarget: V2Approval?
    @State private var rejectReason: String = ""

    private var pendingApprovals: [V2Approval] {
        store.approvals.filter(\.isPending)
    }

    private var waitingNotifications: [V2Notification] {
        store.notifications.filter(\.waiting)
    }

    private var hasWorkbenchItems: Bool {
        !pendingApprovals.isEmpty
            || !store.workbench.proposals.isEmpty
            || !store.workbench.workingRuns.isEmpty
            || !store.workbench.missions.isEmpty
            || !store.workbench.artifacts.isEmpty
            || !store.workbench.wikiPages.isEmpty
            || !store.workbench.routines.isEmpty
            || !waitingNotifications.isEmpty
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if store.isOfflineMode || !store.pendingOutbox.isEmpty {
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
                        .padding(.horizontal, 16)
                    }

                    Picker("工作台视图", selection: $store.activityFilter) {
                        Text("工作台").tag(ActivityFilter.waiting)
                        Text("通知动态").tag(ActivityFilter.all)
                    }
                    .pickerStyle(.segmented)
                    .padding(.horizontal, 16)
                    .padding(.top, 2)

                    if store.activityFilter == .waiting {
                        workbenchBody
                    } else {
                        notificationsFeedBody
                    }
                }
                .padding(.bottom, 28)
            }
            .background(Palette.bg.ignoresSafeArea())
            .refreshable {
                await store.refreshAll()
            }
            .navigationTitle("工作台")
            .navigationBarTitleDisplayMode(.large)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    if store.notifications.contains(where: \.isUnread) {
                        Button("全部已读") {
                            Task { await store.markAllNotificationsRead() }
                        }
                        .font(.system(size: 14, weight: .medium))
                    }
                }
            }
            .sheet(item: $rejectTarget) { item in
                ApprovalRejectReasonSheet(
                    title: item.title,
                    reason: $rejectReason,
                    onConfirm: {
                        let chosen = item
                        let text = rejectReason.trimmingCharacters(in: .whitespacesAndNewlines)
                        rejectTarget = nil
                        Task { await store.decideApproval(chosen, approve: false, reason: text.isEmpty ? nil : text) }
                    }
                )
            }
        }
    }

    // MARK: - Desktop-Aligned Workbench Body

    @ViewBuilder
    private var workbenchBody: some View {
        // 1. 等你拍板（审批 + 提议）
        if !pendingApprovals.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                VortoSectionHeader(
                    title: "等你拍板",
                    subtitle: "硬件钥匙签名确认",
                    count: pendingApprovals.count,
                    tint: Palette.warnText
                )
                .padding(.horizontal, 16)

                ForEach(pendingApprovals) { approval in
                    let ag = store.agent(for: approval.agentId)
                    InlineApprovalCard(
                        approval: approval,
                        agentName: ag?.name ?? "专员",
                        agentAppearance: ag?.appearance,
                        isPrivateAssistant: ag?.isPrivateAssistant ?? false,
                        isDeciding: store.decidingApprovalIds.contains(approval.id),
                        onApprove: {
                            Task { await store.decideApproval(approval, approve: true) }
                        },
                        onReject: {
                            rejectTarget = approval
                            rejectReason = ""
                        }
                    )
                }
            }
        }

        // 2. 团队进行中（AI 实时运行 + 活跃 Mission）
        if !store.workbench.workingRuns.isEmpty || !store.workbench.missions.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                VortoSectionHeader(
                    title: store.isPersonalWorkspace ? "正在进行" : "团队进行中",
                    subtitle: "运行中的 AI 与 Mission 任务",
                    count: store.workbench.workingRuns.count + store.workbench.missions.count,
                    tint: Palette.accent
                )
                .padding(.horizontal, 16)

                VStack(spacing: 10) {
                    ForEach(store.workbench.workingRuns) { run in
                        workingRunCard(run)
                    }
                    ForEach(store.workbench.missions) { mission in
                        missionCard(mission)
                    }
                }
                .padding(.horizontal, 16)
            }
        }

        // 3. 交付物与团队知识（点击直接手机原生阅读，零断层）
        if !store.workbench.artifacts.isEmpty || !store.workbench.wikiPages.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                VortoSectionHeader(
                    title: "交付物与团队知识",
                    subtitle: "点击即可在手机直接阅读",
                    count: store.workbench.artifacts.count + store.workbench.wikiPages.count,
                    tint: Palette.okText
                )
                .padding(.horizontal, 16)

                VortoEditorialCard(padding: 0) {
                    VStack(spacing: 0) {
                        let artifacts = Array(store.workbench.artifacts.prefix(6))
                        let wikis = Array(store.workbench.wikiPages.prefix(6))
                        let total = artifacts.count + wikis.count

                        ForEach(Array(artifacts.enumerated()), id: \.element.id) { idx, art in
                            Button {
                                store.activeDocumentRequest = V2DocumentRequest(
                                    kind: .artifact,
                                    id: art.id,
                                    titleHint: art.title
                                )
                            } label: {
                                deliverableRow(
                                    icon: art.kind == "table" ? "tablecells" : (art.kind == "file" ? "paperclip" : "doc.richtext"),
                                    tint: Palette.accent,
                                    title: art.title,
                                    badge: art.kindLabel,
                                    date: art.parsedDate
                                )
                            }
                            .buttonStyle(.plain)
                            .accessibilityIdentifier("workbench.artifact.\(art.id)")

                            if idx < total - 1 {
                                Divider().padding(.leading, 56)
                            }
                        }

                        ForEach(Array(wikis.enumerated()), id: \.element.id) { idx, page in
                            Button {
                                store.activeDocumentRequest = V2DocumentRequest(
                                    kind: .wiki,
                                    id: page.slug,
                                    titleHint: page.title
                                )
                            } label: {
                                deliverableRow(
                                    icon: "book.pages.fill",
                                    tint: Palette.okText,
                                    title: page.title,
                                    badge: page.folder?.isEmpty == false ? page.folder! : "Wiki",
                                    date: page.parsedDate
                                )
                            }
                            .buttonStyle(.plain)
                            .accessibilityIdentifier("workbench.wiki.\(page.slug)")

                            if artifacts.count + idx < total - 1 {
                                Divider().padding(.leading, 56)
                            }
                        }
                    }
                }
                .padding(.horizontal, 16)
            }
        }

        // 4. 待采纳提议
        if !store.workbench.proposals.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                VortoSectionHeader(
                    title: "背景更新提议",
                    count: store.workbench.proposals.count,
                    tint: Palette.infoText
                )
                .padding(.horizontal, 16)

                VortoEditorialCard(padding: 0) {
                    VStack(spacing: 0) {
                        ForEach(Array(store.workbench.proposals.prefix(5).enumerated()), id: \.element.id) { idx, prop in
                            HStack(alignment: .top, spacing: 10) {
                                Image(systemName: "lightbulb.fill")
                                    .font(.system(size: 14))
                                    .foregroundStyle(Palette.warnText)
                                    .frame(width: 30, height: 30)
                                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Palette.warnBg))
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(prop.title)
                                        .font(.system(size: 14, weight: .semibold))
                                        .foregroundStyle(Palette.ink)
                                    if let sum = prop.summary, !sum.isEmpty {
                                        Text(sum)
                                            .font(.system(size: 12))
                                            .foregroundStyle(Palette.inkMuted)
                                            .lineLimit(2)
                                    }
                                }
                                Spacer()
                            }
                            .padding(.horizontal, 14)
                            .padding(.vertical, 11)

                            if idx < min(store.workbench.proposals.count, 5) - 1 {
                                Divider().padding(.leading, 54)
                            }
                        }
                    }
                }
                .padding(.horizontal, 16)
            }
        }

        // 5. 例行工作
        if !store.workbench.routines.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                VortoSectionHeader(
                    title: "例行工作",
                    subtitle: "按计划自动运行",
                    count: store.workbench.routines.count,
                    tint: Palette.inkMuted
                )
                .padding(.horizontal, 16)

                VortoEditorialCard(padding: 0) {
                    VStack(spacing: 0) {
                        ForEach(Array(store.workbench.routines.prefix(6).enumerated()), id: \.element.id) { idx, rt in
                            let ag = store.agent(for: rt.agentId)
                            HStack(spacing: 12) {
                                if let ag {
                                    AgentAvatarBadge(
                                        name: ag.name,
                                        isPrivateAssistant: ag.isPrivateAssistant,
                                        appearance: ag.appearance,
                                        size: 32
                                    )
                                } else {
                                    Image(systemName: "clock.arrow.2.circlepath")
                                        .font(.system(size: 14, weight: .semibold))
                                        .foregroundStyle(Palette.accent)
                                        .frame(width: 32, height: 32)
                                        .background(RoundedRectangle(cornerRadius: 9, style: .continuous).fill(Palette.accentSoft))
                                }
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(rt.name)
                                        .font(.system(size: 14, weight: .semibold))
                                        .foregroundStyle(Palette.ink)
                                        .lineLimit(1)
                                    Text([rt.agentName ?? ag?.name, rt.schedule].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "))
                                        .font(.system(size: 12))
                                        .foregroundStyle(Palette.inkMuted)
                                        .lineLimit(1)
                                }
                                Spacer()
                                SectionTagPill(
                                    text: rt.enabled == false ? "已暂停" : "自动",
                                    tint: rt.enabled == false ? Palette.inkMuted : Palette.okText
                                )
                            }
                            .padding(.horizontal, 14)
                            .padding(.vertical, 10)

                            if idx < min(store.workbench.routines.count, 6) - 1 {
                                Divider().padding(.leading, 58)
                            }
                        }
                    }
                }
                .padding(.horizontal, 16)
            }
        }

        // 6. 需要关注的 @提及 与待办通知
        if !waitingNotifications.isEmpty {
            notificationsSection(title: "@你与待关注", items: waitingNotifications)
        }

        if !hasWorkbenchItems {
            allClearEmptyState
        }
    }

    @ViewBuilder
    private var notificationsFeedBody: some View {
        if store.notifications.isEmpty && pendingApprovals.isEmpty {
            allClearEmptyState
        } else {
            notificationsSection(title: "全部动态", items: store.notifications)
        }
    }

    // MARK: - Workbench Cards

    private func workingRunCard(_ run: V2WorkingRun) -> some View {
        let ag = store.agent(for: run.agentId)
        let name = run.agentName ?? ag?.name ?? "AI 专员"
        return Button {
            if let cid = run.channelId, let target = store.conversationItem(for: cid) {
                jumpToConversation(target)
            } else if let aid = run.agentId {
                Task {
                    if let target = await store.openAgentDM(agentId: aid) {
                        jumpToConversation(target)
                    }
                }
            }
        } label: {
            VortoEditorialCard(padding: 13) {
                HStack(spacing: 12) {
                    AgentAvatarBadge(
                        name: name,
                        isPrivateAssistant: ag?.isPrivateAssistant ?? false,
                        isBusy: true,
                        appearance: ag?.appearance,
                        size: 38,
                        showPresence: true
                    )
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            Text(name)
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(Palette.ink)
                            SectionTagPill(text: "运行中", tint: Palette.accent)
                        }
                        Text(run.displaySubtitle)
                            .font(.system(size: 13))
                            .foregroundStyle(Palette.inkMuted)
                            .lineLimit(2)
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(Palette.inkMuted.opacity(0.6))
                }
            }
        }
        .buttonStyle(.plain)
    }

    private func missionCard(_ mission: V2MissionSummary) -> some View {
        let ag = store.agent(for: mission.agentId)
        return Button {
            store.activeDocumentRequest = V2DocumentRequest(
                kind: .mission,
                id: mission.id,
                titleHint: mission.title
            )
        } label: {
            VortoEditorialCard(padding: 14) {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 8) {
                        if let ag {
                            AgentAvatarBadge(
                                name: ag.name,
                                isPrivateAssistant: ag.isPrivateAssistant,
                                isBusy: (mission.runningTasks ?? 0) > 0,
                                appearance: ag.appearance,
                                size: 30
                            )
                        }
                        VStack(alignment: .leading, spacing: 1) {
                            Text(mission.title)
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(Palette.ink)
                                .lineLimit(1)
                            if let ag {
                                Text("负责：\(ag.name)")
                                    .font(.system(size: 11))
                                    .foregroundStyle(Palette.inkMuted)
                            }
                        }
                        Spacer()
                        SectionTagPill(
                            text: mission.statusLabel,
                            tint: mission.status == "waiting_you" ? Palette.warnText : Palette.accent
                        )
                    }

                    if let plan = mission.plan, plan.total > 0 {
                        VStack(alignment: .leading, spacing: 5) {
                            ProgressView(value: mission.progressFraction)
                                .tint(mission.status == "waiting_you" ? Palette.warnText : Palette.accent)
                            HStack {
                                Text("已完成 \(plan.done)/\(plan.total) 步")
                                    .font(.system(size: 11, weight: .medium))
                                    .foregroundStyle(Palette.inkMuted)
                                Spacer()
                                Text("查看详情与交付 ›")
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundStyle(Palette.accent)
                            }
                        }
                    }
                }
            }
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("workbench.mission.\(mission.id)")
    }

    private func deliverableRow(icon: String, tint: Color, title: String, badge: String, date: Date?) -> some View {
        HStack(spacing: 12) {
            Image(systemName: icon)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(tint)
                .frame(width: 32, height: 32)
                .background(RoundedRectangle(cornerRadius: 9, style: .continuous).fill(tint.opacity(0.11)))

            VStack(alignment: .leading, spacing: 3) {
                Text(title)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(Palette.ink)
                    .lineLimit(1)
                HStack(spacing: 6) {
                    SectionTagPill(text: badge, tint: tint)
                    if let date {
                        Text(CompactDateFormat.short(date))
                            .font(.system(size: 11))
                            .foregroundStyle(Palette.inkMuted)
                    }
                }
            }
            Spacer()
            Image(systemName: "chevron.right")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(Palette.inkMuted.opacity(0.6))
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .contentShape(Rectangle())
    }

    private func notificationsSection(title: String, items: [V2Notification]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            VortoSectionHeader(title: title, count: items.count)
                .padding(.horizontal, 16)

            VortoEditorialCard(padding: 0) {
                VStack(spacing: 0) {
                    ForEach(Array(items.enumerated()), id: \.element.id) { idx, notice in
                        Button {
                            openNotificationTarget(notice)
                        } label: {
                            NotificationRow(notice: notice)
                        }
                        .buttonStyle(.plain)

                        if idx < items.count - 1 {
                            Divider().padding(.leading, 62)
                        }
                    }
                }
            }
            .padding(.horizontal, 16)
        }
    }

    private func jumpToConversation(_ target: ConversationItem) {
        store.selectedTab = .messages
        store.navigationPath = NavigationPath()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) {
            store.navigationPath.append(target)
        }
    }

    private func openNotificationTarget(_ notice: V2Notification) {
        Task {
            await store.markNotificationRead(notice)
            if let cid = notice.targetChannelId, let target = store.conversationItem(for: cid) {
                jumpToConversation(target)
            }
        }
    }

    private var allClearEmptyState: some View {
        VStack(spacing: 12) {
            Image(systemName: "checkmark.seal.fill")
                .font(.system(size: 36))
                .foregroundStyle(Palette.okText.opacity(0.85))
            Text(store.activityFilter == .waiting ? "一切就绪，没有等你拍板的事" : "暂时没有新的工作动态")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(Palette.ink)
            Text("团队任务、AI 交付物、知识文档与审批请求都会在这里与电脑端实时保持一致。")
                .font(.system(size: 13))
                .foregroundStyle(Palette.inkMuted)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 36)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 64)
    }
}

private struct NotificationRow: View {
    let notice: V2Notification

    private var iconInfo: (name: String, tint: Color) {
        switch notice.kind {
        case "mention": return ("at", Palette.accent)
        case "dm": return ("bubble.left.fill", Palette.accent)
        case "approval": return ("checkmark.shield.fill", Palette.warnText)
        case "task_failed", "task_stuck": return ("exclamationmark.triangle.fill", Palette.dangerText)
        default: return ("sparkles", Palette.accent)
        }
    }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            ZStack(alignment: .topTrailing) {
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .fill(iconInfo.tint.opacity(0.12))
                    .frame(width: 36, height: 36)
                    .overlay(
                        Image(systemName: iconInfo.name)
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(iconInfo.tint)
                    )
                if notice.isUnread {
                    Circle()
                        .fill(Palette.accent)
                        .frame(width: 8, height: 8)
                        .offset(x: 2, y: -2)
                }
            }

            VStack(alignment: .leading, spacing: 4) {
                HStack(alignment: .firstTextBaseline) {
                    Text(notice.headline)
                        .font(.system(size: 14, weight: notice.isUnread ? .semibold : .medium))
                        .foregroundStyle(Palette.ink)
                        .lineLimit(1)
                    Spacer()
                    if let dt = notice.parsedDate {
                        Text(CompactDateFormat.short(dt))
                            .font(.system(size: 11))
                            .foregroundStyle(Palette.inkMuted)
                    }
                }
                if !notice.previewBody.isEmpty {
                    Text(notice.previewBody)
                        .font(.system(size: 13))
                        .foregroundStyle(Palette.inkMuted)
                        .lineLimit(2)
                        .multilineTextAlignment(.leading)
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
        .contentShape(Rectangle())
    }
}
