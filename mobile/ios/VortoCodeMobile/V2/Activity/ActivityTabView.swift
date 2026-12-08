import MobileCore
import SwiftUI

/// Tab 2：团队工作台（对齐桌面端 HomePage：等你拍板、正在进行的 AI 与 Mission、交付物与团队知识阅读、例行工作与通知动态）。
struct ActivityTabView: View {
    @ObservedObject var store: WorkspaceStore

    @State private var rejectTarget: V2Approval?
    @State private var rejectReason: String = ""
    @State private var reviewProject: V2RegisteredProject?
    @State private var dualPipelineProject: V2RegisteredProject?

    private var pendingApprovals: [V2Approval] {
        store.approvals.filter(\.isPending)
    }

    private var waitingNotifications: [V2Notification] {
        store.notifications.filter(\.waiting)
    }

    private static func formatQuotaReset(_ resetsAt: Int?) -> String? {
        guard let resetsAt else { return nil }
        let diff = Double(resetsAt) - Date().timeIntervalSince1970
        if diff <= 0 { return "即将刷新" }
        let mins = Int(ceil(diff / 60.0))
        if mins < 60 { return "约 \(mins) 分钟后刷新" }
        let hours = mins / 60
        let remMins = mins % 60
        if hours < 24 {
            return remMins > 0 ? "约 \(hours) 小时 \(remMins) 分后刷新" : "约 \(hours) 小时后刷新"
        }
        let days = hours / 24
        let remHours = hours % 24
        return remHours > 0 ? "约 \(days) 天 \(remHours) 小时后刷新" : "约 \(days) 天后刷新"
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
            || (store.isOwner && (!store.registeredProjects.isEmpty || !store.harnessQuotas.isEmpty))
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
            .sheet(item: $reviewProject) { project in
                DeliveryReviewSheet(store: store, project: project)
            }
            .sheet(item: $dualPipelineProject) { project in
                DualPipelineSheet(store: store, project: project)
            }
        }
    }

    // MARK: - Desktop-Aligned Workbench Body

    @ViewBuilder
    private var workbenchBody: some View {
        // -1. Owner 专属：我的订阅额度与刷新状态
        if store.isOwner && !store.harnessQuotas.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .center) {
                    VortoSectionHeader(
                        title: "我的订阅额度",
                        subtitle: "仅本人可见 · 各平台窗口与刷新倒计时",
                        count: store.harnessQuotas.count,
                        tint: Palette.accent
                    )
                    Spacer()
                    Button {
                        Task { await store.refreshHarnessQuotas(force: true) }
                    } label: {
                        if store.isRefreshingQuotas {
                            ProgressView().controlSize(.small)
                        } else {
                            Label("刷新", systemImage: "arrow.clockwise")
                                .font(.system(size: 12, weight: .semibold))
                        }
                    }
                    .foregroundStyle(Palette.accent)
                    .padding(.trailing, 16)
                }
                .padding(.leading, 16)

                if !store.harnessQuotaAlerts.isEmpty {
                    let hasRateLimit = store.harnessQuotaAlerts.contains { $0.severity == "rate_limited" }
                    VStack(alignment: .leading, spacing: 4) {
                        Label("额度 / 余额预警", systemImage: "exclamationmark.triangle.fill")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(hasRateLimit ? .red : .orange)
                        ForEach(store.harnessQuotaAlerts) { alert in
                            Text(alert.messageZh)
                                .font(.system(size: 12))
                                .foregroundStyle(Palette.ink)
                        }
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background((hasRateLimit ? Color.red : Color.orange).opacity(0.10), in: RoundedRectangle(cornerRadius: 12))
                    .padding(.horizontal, 16)
                }

                if !store.harnessQuotaRecoveries.isEmpty {
                    VStack(alignment: .leading, spacing: 4) {
                        Label("额度已恢复", systemImage: "checkmark.circle.fill")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(.green)
                        ForEach(store.harnessQuotaRecoveries) { ev in
                            Text(ev.messageZh)
                                .font(.system(size: 12))
                                .foregroundStyle(Palette.ink)
                        }
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.green.opacity(0.10), in: RoundedRectangle(cornerRadius: 12))
                    .padding(.horizontal, 16)
                }

                VStack(spacing: 8) {
                    ForEach(store.harnessQuotas) { item in
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(spacing: 8) {
                                Text(item.name)
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(Palette.ink)
                                Spacer()
                                Text(item.status == "rate_limited" ? "已限流" : item.status == "warning" ? "接近上限" : "正常")
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundStyle(
                                        item.status == "rate_limited"
                                            ? .red
                                            : item.status == "warning"
                                                ? .orange
                                                : .green
                                    )
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                                    .background(
                                        (item.status == "rate_limited"
                                            ? Color.red
                                            : item.status == "warning"
                                                ? Color.orange
                                                : Color.green).opacity(0.12),
                                        in: Capsule()
                                    )
                            }

                            if let balance = item.balance, !balance.entries.isEmpty {
                                ForEach(Array(balance.entries.enumerated()), id: \.offset) { _, b in
                                    let sym = b.currency == "CNY" ? "¥" : b.currency == "USD" ? "$" : "\(b.currency) "
                                    HStack(spacing: 6) {
                                        Text("剩余余额")
                                            .font(.system(size: 12, weight: .medium))
                                            .foregroundStyle(Palette.inkMuted)
                                        Text("\(sym)\(b.totalBalance)")
                                            .font(.system(size: 15, weight: .bold, design: .monospaced))
                                            .foregroundStyle(balance.isAvailable ? Palette.ink : .red)
                                        Spacer()
                                        Text("充值 \(sym)\(b.toppedUpBalance) · 赠金 \(sym)\(b.grantedBalance)")
                                            .font(.system(size: 11))
                                            .foregroundStyle(Palette.inkMuted)
                                    }
                                }
                            }

                            ForEach(Array(item.windows.enumerated()), id: \.offset) { _, w in
                                VStack(alignment: .leading, spacing: 4) {
                                    HStack {
                                        Text(w.label)
                                            .font(.system(size: 12, weight: .medium))
                                            .foregroundStyle(Palette.ink)
                                        if let rem = w.remainingPercent {
                                            Text("剩余 \(Int(rem.rounded()))%")
                                                .font(.system(size: 12))
                                                .foregroundStyle(Palette.inkMuted)
                                        }
                                        Spacer()
                                        if let resetText = Self.formatQuotaReset(w.resetsAt) {
                                            Text(resetText)
                                                .font(.system(size: 11))
                                                .foregroundStyle(Palette.inkMuted)
                                        }
                                    }
                                    if let rem = w.remainingPercent {
                                        GeometryReader { geo in
                                            let clamped = max(0, min(100, rem)) / 100.0
                                            ZStack(alignment: .leading) {
                                                Capsule().fill(Palette.sidebar)
                                                Capsule()
                                                    .fill(rem <= 0 ? Color.red : rem <= 20 ? Color.orange : Color.green)
                                                    .frame(width: geo.size.width * clamped)
                                            }
                                        }
                                        .frame(height: 6)
                                    }
                                }
                            }

                            HStack(spacing: 8) {
                                Text(item.probeError ?? item.noteZh)
                                    .font(.system(size: 11))
                                    .foregroundStyle(Palette.inkMuted)
                                    .lineLimit(2)
                                if item.turnsToday > 0 {
                                    Spacer()
                                    Text("今日 \(item.turnsToday) 轮")
                                        .font(.system(size: 11, weight: .medium))
                                        .foregroundStyle(Palette.accent)
                                }
                            }
                        }
                        .padding(14)
                        .background(Palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }
                }
                .padding(.horizontal, 16)
            }
        }

        // 0. 本地 Git 交付分支审查与跨 Harness 交叉 Review（Owner）
        if store.isOwner && !store.registeredProjects.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                VortoSectionHeader(
                    title: "Git 交付审查",
                    subtitle: "查看分支 Diff · 交叉 Review · 安全合入",
                    count: store.registeredProjects.count,
                    tint: Palette.accent
                )
                .padding(.horizontal, 16)

                VStack(spacing: 8) {
                    let hasBuilder = store.readyHarnesses.contains { ["codex", "claude-code", "opencode"].contains($0.id) }
                    ForEach(store.registeredProjects) { proj in
                        HStack(spacing: 12) {
                            Image(systemName: "arrow.triangle.branch")
                                .font(.system(size: 16, weight: .semibold))
                                .foregroundStyle(Palette.accent)
                                .frame(width: 34, height: 34)
                                .background(Palette.accent.opacity(0.12), in: RoundedRectangle(cornerRadius: 10, style: .continuous))

                            VStack(alignment: .leading, spacing: 2) {
                                Text(proj.name)
                                    .font(.system(size: 15, weight: .semibold))
                                    .foregroundStyle(Palette.ink)
                                    .lineLimit(1)
                                Text(proj.repoRoot)
                                    .font(.system(size: 12))
                                    .foregroundStyle(Palette.inkMuted)
                                    .lineLimit(1)
                            }

                            Spacer()

                            if hasBuilder {
                                Button {
                                    dualPipelineProject = proj
                                } label: {
                                    Text("协作流")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(Palette.accent)
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 6)
                                        .background(Palette.accent.opacity(0.12), in: Capsule())
                                }
                                .buttonStyle(.plain)
                            }

                            Button {
                                reviewProject = proj
                            } label: {
                                HStack(spacing: 3) {
                                    Text("审查")
                                        .font(.system(size: 12, weight: .semibold))
                                    Image(systemName: "chevron.right")
                                        .font(.system(size: 10, weight: .semibold))
                                }
                                .foregroundStyle(Palette.ink)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(Palette.sidebar, in: Capsule())
                            }
                            .buttonStyle(.plain)
                        }
                        .padding(.horizontal, 14)
                        .padding(.vertical, 12)
                        .background(Palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }
                }
                .padding(.horizontal, 16)
            }
        }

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

// MARK: - iOS 2.0 Git Delivery Branch Diff, Cross-Harness Review & Safe Merge Sheet

private struct DeliveryReviewSheet: View {
    @ObservedObject var store: WorkspaceStore
    let project: V2RegisteredProject
    @Environment(\.dismiss) private var dismiss

    @State private var currentBranch: String = "main"
    @State private var branches: [V2ProjectBranch] = []
    @State private var selectedBranch: String = ""
    @State private var diffInfo: V2ProjectDiffResponse?
    @State private var reviewerHarnessId: String = ""
    @State private var focus: String = ""
    @State private var reviewResult: V2CrossReviewResponse?
    @State private var mergeResult: V2MergeBranchResponse?

    @State private var isLoadingBranches: Bool = false
    @State private var isLoadingDiff: Bool = false
    @State private var isRunningReview: Bool = false
    @State private var isMerging: Bool = false
    @State private var errorMessage: String?

    private var nonCurrentBranches: [V2ProjectBranch] {
        branches.filter { !$0.isCurrent }
    }

    private var readyHarnesses: [V2HarnessItem] {
        store.readyHarnesses
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if let err = errorMessage {
                        Text(err)
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(Palette.dangerText)
                            .padding(12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Palette.dangerText.opacity(0.1), in: RoundedRectangle(cornerRadius: 12))
                    }

                    if isLoadingBranches {
                        ProgressView("正在读取分支列表…")
                            .frame(maxWidth: .infinity, alignment: .center)
                            .padding(.vertical, 20)
                    } else if nonCurrentBranches.isEmpty {
                        VStack(spacing: 8) {
                            Image(systemName: "checkmark.circle")
                                .font(.system(size: 28))
                                .foregroundStyle(Palette.inkMuted)
                            Text("当前仓库只有 \(currentBranch) 分支，暂无待审查的交付分支。")
                                .font(.system(size: 14))
                                .foregroundStyle(Palette.inkMuted)
                                .multilineTextAlignment(.center)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 28)
                    } else {
                        // 1. 分支选择
                        VStack(alignment: .leading, spacing: 6) {
                            Text("待审查分支（当前主分支：\(currentBranch)）")
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(Palette.inkMuted)
                            Picker("分支", selection: $selectedBranch) {
                                ForEach(nonCurrentBranches) { b in
                                    Text("\(b.isDelivery ? "★ " : "")\(b.name)")
                                        .tag(b.name)
                                }
                            }
                            .pickerStyle(.menu)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 8)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Palette.surface, in: RoundedRectangle(cornerRadius: 12))
                        }

                        // 2. Diff 预览
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Text("代码变更 Diff")
                                    .font(.system(size: 13, weight: .semibold))
                                    .foregroundStyle(Palette.inkMuted)
                                Spacer()
                                if let d = diffInfo {
                                    SectionTagPill(text: "\(d.filesCount) 个文件", tint: Palette.accent)
                                }
                            }

                            if isLoadingDiff {
                                ProgressView("正在加载 Diff…")
                                    .frame(maxWidth: .infinity, alignment: .center)
                                    .padding(.vertical, 16)
                            } else if let d = diffInfo {
                                ScrollView(.horizontal, showsIndicators: true) {
                                    Text(d.diff.isEmpty ? "（与 \(currentBranch) 无代码差异）" : d.diff)
                                        .font(.system(size: 11, design: .monospaced))
                                        .foregroundStyle(Palette.ink)
                                        .textSelection(.enabled)
                                        .padding(10)
                                }
                                .frame(maxHeight: 220)
                                .background(Palette.surface, in: RoundedRectangle(cornerRadius: 12))
                            }
                        }

                        // 3. 跨 Harness 交叉 Review
                        if !readyHarnesses.isEmpty {
                            VStack(alignment: .leading, spacing: 8) {
                                Text("跨 Harness 交叉 Code Review")
                                    .font(.system(size: 13, weight: .semibold))
                                    .foregroundStyle(Palette.inkMuted)

                                Picker("审查 Harness", selection: $reviewerHarnessId) {
                                    ForEach(readyHarnesses) { h in
                                        Text(h.name).tag(h.id)
                                    }
                                }
                                .pickerStyle(.menu)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 8)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(Palette.surface, in: RoundedRectangle(cornerRadius: 12))

                                TextField("审查侧重点（可选，如：安全/边界条件）", text: $focus)
                                    .font(.system(size: 14))
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 10)
                                    .background(Palette.surface, in: RoundedRectangle(cornerRadius: 12))

                                Button {
                                    Task { await runReview() }
                                } label: {
                                    HStack {
                                        if isRunningReview {
                                            ProgressView().tint(.white)
                                        } else {
                                            Image(systemName: "sparkles")
                                        }
                                        Text(isRunningReview ? "正在交叉审查…" : "发起交叉 Review")
                                            .font(.system(size: 15, weight: .semibold))
                                    }
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 12)
                                    .foregroundStyle(.white)
                                    .background(Palette.accent, in: RoundedRectangle(cornerRadius: 12))
                                }
                                .disabled(isRunningReview || isMerging || selectedBranch.isEmpty || reviewerHarnessId.isEmpty)
                            }
                        }

                        if let rev = reviewResult {
                            VStack(alignment: .leading, spacing: 6) {
                                Text("\(rev.reviewerName) 审查报告")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(Palette.ink)
                                Text(rev.ok ? rev.review : (rev.error ?? "审查失败"))
                                    .font(.system(size: 13))
                                    .foregroundStyle(rev.ok ? Palette.ink : Palette.dangerText)
                                    .textSelection(.enabled)
                            }
                            .padding(12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Palette.surface, in: RoundedRectangle(cornerRadius: 12))
                        }

                        if let merged = mergeResult, merged.ok {
                            Text("已将 \(merged.mergedBranch) 安全合入 \(merged.intoBranch)（提交 \(merged.commitSha)）。")
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(Palette.okText)
                                .padding(12)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(Palette.okText.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
                        }

                        // 4. 一键安全合入
                        Button {
                            Task { await performMerge() }
                        } label: {
                            HStack {
                                if isMerging {
                                    ProgressView()
                                } else {
                                    Image(systemName: "arrow.triangle.merge")
                                }
                                Text(isMerging ? "正在安全合入…" : "安全合入 \(currentBranch)")
                                    .font(.system(size: 15, weight: .semibold))
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 12)
                            .foregroundStyle(Palette.ink)
                            .background(Palette.surface, in: RoundedRectangle(cornerRadius: 12))
                        }
                        .disabled(isMerging || isRunningReview || selectedBranch.isEmpty)
                    }
                }
                .padding(16)
            }
            .background(Palette.bg.ignoresSafeArea())
            .navigationTitle(project.name)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                }
            }
            .task {
                if reviewerHarnessId.isEmpty {
                    reviewerHarnessId = readyHarnesses.first?.id ?? ""
                }
                await loadBranches()
            }
            .onChange(of: selectedBranch) { _, next in
                guard !next.isEmpty else { return }
                reviewResult = nil
                mergeResult = nil
                Task { await loadDiff(branch: next) }
            }
        }
    }

    private func loadBranches() async {
        isLoadingBranches = true
        errorMessage = nil
        defer { isLoadingBranches = false }
        do {
            let resp = try await store.fetchProjectBranches(projectName: project.name)
            currentBranch = resp.currentBranch.isEmpty ? "main" : resp.currentBranch
            branches = resp.branches
            if let first = resp.branches.first(where: { !$0.isCurrent }) {
                selectedBranch = first.name
                await loadDiff(branch: first.name)
            } else {
                selectedBranch = ""
                diffInfo = nil
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private func loadDiff(branch: String) async {
        isLoadingDiff = true
        errorMessage = nil
        defer { isLoadingDiff = false }
        do {
            diffInfo = try await store.fetchProjectDiff(projectName: project.name, branch: branch, base: currentBranch)
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private func runReview() async {
        guard !selectedBranch.isEmpty, !reviewerHarnessId.isEmpty else { return }
        isRunningReview = true
        errorMessage = nil
        reviewResult = nil
        defer { isRunningReview = false }
        do {
            reviewResult = try await store.runCrossHarnessReview(
                projectName: project.name,
                branch: selectedBranch,
                reviewerHarnessId: reviewerHarnessId,
                base: currentBranch,
                focus: focus.trimmingCharacters(in: .whitespacesAndNewlines)
            )
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private func performMerge() async {
        guard !selectedBranch.isEmpty else { return }
        isMerging = true
        errorMessage = nil
        mergeResult = nil
        defer { isMerging = false }
        do {
            mergeResult = try await store.mergeProjectBranch(projectName: project.name, branch: selectedBranch)
            await loadBranches()
        } catch {
            errorMessage = error.localizedDescription
        }
    }
}

// MARK: - Dual-Harness Build + Cross-Review Pipeline Sheet

private struct DualPipelineSheet: View {
    @ObservedObject var store: WorkspaceStore
    let project: V2RegisteredProject
    @Environment(\.dismiss) private var dismiss

    @State private var builderHarnessId: String = ""
    @State private var reviewerHarnessId: String = ""
    @State private var taskText: String = ""
    @State private var focusText: String = ""
    @State private var isRunning: Bool = false
    @State private var isMerging: Bool = false
    @State private var result: V2DualPipelineResponse?
    @State private var mergeResult: V2MergeBranchResponse?
    @State private var historyRuns: [V2DualPipelineRunRecord] = []
    @State private var errorMessage: String?

    private var builderHarnesses: [V2HarnessItem] {
        store.readyHarnesses.filter { ["codex", "claude-code", "opencode"].contains($0.id) }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("隔离副本编码 → 自动落交付分支 → 交叉审查 → 一键安全合入")
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)

                        if builderHarnesses.isEmpty {
                            Text("未检测到已就绪的编码引擎（Codex / Claude Code / OpenCode）")
                                .font(.system(size: 13))
                                .foregroundStyle(.red)
                        } else {
                            HStack(spacing: 10) {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text("编码引擎")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(Palette.inkMuted)
                                    Picker("编码引擎", selection: $builderHarnessId) {
                                        ForEach(builderHarnesses) { h in
                                            Text(h.name).tag(h.id)
                                        }
                                    }
                                    .pickerStyle(.menu)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)

                                VStack(alignment: .leading, spacing: 4) {
                                    Text("审查引擎")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(Palette.inkMuted)
                                    Picker("审查引擎", selection: $reviewerHarnessId) {
                                        ForEach(store.readyHarnesses) { h in
                                            Text(h.name).tag(h.id)
                                        }
                                    }
                                    .pickerStyle(.menu)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                            }
                        }

                        TextField("描述要完成的编码任务（将在隔离 worktree 中执行）", text: $taskText, axis: .vertical)
                            .lineLimit(3...6)
                            .textFieldStyle(.roundedBorder)

                        TextField("审查关注点（可选，例如：检查边界条件与回归）", text: $focusText)
                            .textFieldStyle(.roundedBorder)

                        Button {
                            Task { await runPipeline() }
                        } label: {
                            HStack {
                                if isRunning {
                                    ProgressView().controlSize(.small)
                                } else {
                                    Image(systemName: "bolt.horizontal.fill")
                                }
                                Text(isRunning ? "双引擎协作执行中…" : "启动双引擎协作流")
                                    .font(.system(size: 14, weight: .semibold))
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 10)
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(
                            isRunning
                                || builderHarnessId.isEmpty
                                || reviewerHarnessId.isEmpty
                                || taskText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        )
                    }
                    .padding(14)
                    .background(Palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))

                    if let errorMessage, !errorMessage.isEmpty {
                        Text(errorMessage)
                            .font(.system(size: 13))
                            .foregroundStyle(.red)
                            .padding(12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Color.red.opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
                    }

                    if let result {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack {
                                Label(result.branch ?? "无新分支", systemImage: "arrow.triangle.branch")
                                    .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                    .foregroundStyle(Palette.accent)
                                Spacer()
                                if let files = result.filesCount {
                                    Text("\(files) 个文件改动")
                                        .font(.system(size: 12))
                                        .foregroundStyle(Palette.inkMuted)
                                }
                            }

                            if let summary = result.buildSummary, !summary.isEmpty {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text("编码摘要（\(V2HarnessItem.shortName(for: result.builderHarnessId))）")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(Palette.inkMuted)
                                    Text(summary)
                                        .font(.system(size: 13))
                                        .foregroundStyle(Palette.ink)
                                }
                            }

                            if let diff = result.diff, !diff.isEmpty {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text("交付分支 Diff")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(Palette.inkMuted)
                                    ScrollView(.horizontal, showsIndicators: true) {
                                        Text(diff)
                                            .font(.system(size: 11, design: .monospaced))
                                            .foregroundStyle(Palette.ink)
                                            .textSelection(.enabled)
                                            .padding(10)
                                    }
                                    .frame(maxHeight: 200)
                                    .background(Palette.sidebar, in: RoundedRectangle(cornerRadius: 10))
                                }
                            }

                            if let review = result.review, !review.isEmpty {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text("交叉审查报告（\(V2HarnessItem.shortName(for: result.reviewerHarnessId))）")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(Palette.inkMuted)
                                    Text(review)
                                        .font(.system(size: 13))
                                        .foregroundStyle(Palette.ink)
                                        .textSelection(.enabled)
                                }
                            } else if let revErr = result.reviewError, !revErr.isEmpty {
                                Text("交叉审查失败：\(revErr)")
                                    .font(.system(size: 12))
                                    .foregroundStyle(.orange)
                            }

                            if let mergeResult, mergeResult.ok {
                                Label(
                                    "已安全合入 \(mergeResult.intoBranch)（\(mergeResult.commitSha)）",
                                    systemImage: "checkmark.seal.fill"
                                )
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(.green)
                            } else if result.ok, let targetBranch = result.branch, !targetBranch.isEmpty {
                                Button {
                                    Task { await mergeBranch(targetBranch) }
                                } label: {
                                    HStack {
                                        if isMerging {
                                            ProgressView().controlSize(.small)
                                        } else {
                                            Image(systemName: "checkmark.circle.fill")
                                        }
                                        Text(isMerging ? "正在安全合入…" : "一键安全合入 \(result.baseBranch ?? result.base ?? "主分支")")
                                            .font(.system(size: 14, weight: .semibold))
                                    }
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 10)
                                }
                                .buttonStyle(.borderedProminent)
                                .tint(.green)
                                .disabled(isMerging)
                            }
                        }
                        .padding(14)
                        .background(Palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }

                    if !historyRuns.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("最近协作流记录（\(historyRuns.count)）")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(Palette.inkMuted)
                            ForEach(historyRuns.prefix(5)) { run in
                                Button {
                                    mergeResult = nil
                                    result = V2DualPipelineResponse(
                                        ok: run.ok ?? true,
                                        runId: run.id,
                                        stage: run.stage,
                                        project: run.project,
                                        branch: run.branch,
                                        baseBranch: run.baseBranch,
                                        base: run.baseBranch,
                                        builderHarnessId: run.builderHarnessId,
                                        reviewerHarnessId: run.reviewerHarnessId,
                                        buildSummary: run.buildSummary,
                                        diff: run.diff,
                                        diffStat: run.diffStat,
                                        filesCount: run.filesCount,
                                        truncated: false,
                                        reviewOk: run.reviewOk,
                                        review: run.review,
                                        reviewError: run.reviewError,
                                        error: run.error
                                    )
                                } label: {
                                    HStack(spacing: 8) {
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(run.task)
                                                .font(.system(size: 13, weight: .medium))
                                                .foregroundStyle(Palette.ink)
                                                .lineLimit(1)
                                            Text("\(V2HarnessItem.shortName(for: run.builderHarnessId)) → \(V2HarnessItem.shortName(for: run.reviewerHarnessId)) · \(run.merged == true ? "已合入" : run.stage)")
                                                .font(.system(size: 11))
                                                .foregroundStyle(Palette.inkMuted)
                                        }
                                        Spacer()
                                        Image(systemName: "chevron.right")
                                            .font(.system(size: 11, weight: .semibold))
                                            .foregroundStyle(Palette.inkMuted)
                                    }
                                    .padding(10)
                                    .background(Palette.surface, in: RoundedRectangle(cornerRadius: 10))
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }
                .padding(16)
            }
            .background(Palette.bg.ignoresSafeArea())
            .navigationTitle("\(project.name) · 双引擎协作流")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("关闭") { dismiss() }
                }
            }
            .onAppear {
                if builderHarnessId.isEmpty {
                    if let pref = store.harnessRouting?.buildHarness,
                       store.harnessRouting?.enabled == true,
                       builderHarnesses.contains(where: { $0.id == pref })
                    {
                        builderHarnessId = pref
                    } else if let first = builderHarnesses.first {
                        builderHarnessId = first.id
                    }
                }
                if reviewerHarnessId.isEmpty {
                    if let pref = store.harnessRouting?.reviewHarness,
                       store.harnessRouting?.enabled == true,
                       store.readyHarnesses.contains(where: { $0.id == pref })
                    {
                        reviewerHarnessId = pref
                    } else {
                        let alt = store.readyHarnesses.first { $0.id != builderHarnessId }
                        reviewerHarnessId = alt?.id ?? builderHarnessId
                    }
                }
                Task {
                    if let runs = try? await store.fetchProjectDualPipelines(projectName: project.name) {
                        historyRuns = runs
                    }
                }
            }
        }
    }

    private func runPipeline() async {
        isRunning = true
        errorMessage = nil
        result = nil
        mergeResult = nil
        defer { isRunning = false }
        do {
            result = try await store.runDualPipeline(
                projectName: project.name,
                builderHarnessId: builderHarnessId,
                reviewerHarnessId: reviewerHarnessId,
                task: taskText.trimmingCharacters(in: .whitespacesAndNewlines),
                focus: focusText.trimmingCharacters(in: .whitespacesAndNewlines)
            )
            if let err = result?.error, !err.isEmpty {
                errorMessage = err
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private func mergeBranch(_ branch: String) async {
        isMerging = true
        errorMessage = nil
        defer { isMerging = false }
        do {
            mergeResult = try await store.mergeProjectBranch(projectName: project.name, branch: branch)
        } catch {
            errorMessage = error.localizedDescription
        }
    }
}
