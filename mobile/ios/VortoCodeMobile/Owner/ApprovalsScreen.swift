import SwiftUI
import MobileCore

/// 统一审批中心（对标 Desktop 0.3.x ApprovalsPage）：
/// 把原本割裂在对话与助理详情「动态」里的待确认事项收拢到同一处，并提供清晰的审批记录标签页。
struct ApprovalsScreen: View {
    let entry: AssistantEntry
    let session: AssistantSession
    @Bindable var owner: OwnerSession
    let waitingUncertain: Bool
    let openChatCard: (String) -> Void

    @State private var filter: ApprovalsFilter = .pending

    private var pendingChatCards: [ChatCard] {
        owner.turn?.pendingCards ?? []
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Picker("审批视图", selection: $filter) {
                    ForEach(ApprovalsFilter.allCases) { tab in
                        Text(tab.title).tag(tab)
                    }
                }
                .pickerStyle(.segmented)
                .padding(.horizontal, VCSpace.space4)
                .padding(.vertical, VCSpace.space2)
                .accessibilityIdentifier("native-approvals-filter")

                if filter == .pending {
                    pendingList
                } else {
                    ApprovalHistoryView(entry: entry, session: session, canWrite: owner.canWrite, readOnlyReason: owner.readOnlyReason)
                }
            }
            .background(Palette.bg)
            .navigationTitle(VCCopy.Nav.approvals)
            .navigationBarTitleDisplayMode(.large)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        VCHaptics.tap()
                        if let c = session.credential {
                            Task { await owner.refresh(entry, c) }
                        }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .accessibilityLabel("刷新审批")
                }
            }
        }
    }

    private var pendingList: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: VCSpace.space4) {
                if !owner.canWrite {
                    infoBanner(icon: "eye.fill", tone: .muted, text: owner.readOnlyReason)
                } else {
                    if !owner.staffActionsError.isEmpty {
                        infoBanner(icon: "exclamationmark.triangle.fill", tone: .warning, text: owner.staffActionsError)
                    } else if !owner.staffActionsComplete {
                        infoBanner(icon: "clock.badge.exclamationmark", tone: .warning,
                                   text: "专员审批来源尚未完整核对，件数可能不全；请下拉刷新确认。")
                    }

                    if owner.staffApproval.blocksDecisions {
                        VStack(alignment: .leading, spacing: VCSpace.space2) {
                            Text(owner.staffApproval.message)
                                .font(.footnote)
                                .foregroundStyle(Palette.waitText)
                            if owner.staffApproval.canCheck {
                                Button("核对专员审批状态") {
                                    guard let c = session.credential else { return }
                                    Task {
                                        await owner.checkStaffActionDecision(entry, c, sessionCurrent: {
                                            session.credential?.token == c.token && session.credential?.instanceId == c.instanceId
                                        })
                                    }
                                }
                                .buttonStyle(VCSecondaryButtonStyle(fullWidth: true))
                                .disabled(owner.working)
                            }
                        }
                        .vcCard()
                    }

                    if !pendingChatCards.isEmpty {
                        sectionHeader("对话中待确认", count: pendingChatCards.count)
                        ForEach(pendingChatCards) { card in
                            ChatApprovalCardView(
                                entry: entry,
                                session: session,
                                owner: owner,
                                card: card,
                                jumpToChat: { openChatCard("card:" + card.id) }
                            )
                        }
                    }

                    if !owner.staffActions.isEmpty {
                        sectionHeader("专员动作审批", count: owner.staffActions.count)
                        ForEach(owner.staffActions) { card in
                            StaffActionApprovalCard(
                                card: card,
                                disabled: owner.working || owner.staffApproval.blocksDecisions || !owner.staffActionsError.isEmpty
                            ) { approve, reason in
                                guard let c = session.credential else { return }
                                Task {
                                    await owner.decideStaffAction(entry, c, card, approve: approve, reason: reason, sessionCurrent: {
                                        session.credential?.token == c.token && session.credential?.instanceId == c.instanceId
                                    })
                                }
                            }
                        }
                    }

                    if pendingChatCards.isEmpty && owner.staffActions.isEmpty && !waitingUncertain {
                        inboxZeroView
                    }
                }
            }
            .padding(VCSpace.space4)
        }
        .refreshable {
            if let c = session.credential {
                await owner.refresh(entry, c)
            }
            await session.refreshAndWait(entry)
        }
    }

    private func sectionHeader(_ title: String, count: Int) -> some View {
        HStack(spacing: VCSpace.space2) {
            Text(title)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(Palette.muted)
                .textCase(.uppercase)
            Text("\(count)")
                .font(.caption2.weight(.bold))
                .foregroundStyle(Palette.waitText)
                .padding(.horizontal, 7)
                .padding(.vertical, 2)
                .background(Palette.waitBg, in: Capsule())
            Spacer()
        }
        .padding(.horizontal, VCSpace.space1)
    }

    private var inboxZeroView: some View {
        VStack(spacing: VCSpace.space4) {
            SlimeAvatar(mood: .idle, size: 60)
            VStack(spacing: 6) {
                Text("全部处理完毕")
                    .font(.headline)
                    .foregroundStyle(Palette.text)
                Text("主助理对话里的确认卡和专员提交的审批动作都会汇总在这里。")
                    .font(.subheadline)
                    .foregroundStyle(Palette.muted)
                    .multilineTextAlignment(.center)
                    .lineSpacing(3)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, VCSpace.space10)
        .padding(.horizontal, VCSpace.space5)
    }

    private enum BannerTone { case warning, muted }

    private func infoBanner(icon: String, tone: BannerTone, text: String) -> some View {
        HStack(alignment: .top, spacing: VCSpace.space2 + 2) {
            Image(systemName: icon)
                .foregroundStyle(tone == .warning ? Palette.waitText : Palette.muted)
                .padding(.top, 1)
            Text(text)
                .font(.footnote)
                .foregroundStyle(tone == .warning ? Palette.waitText : Palette.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(VCSpace.space3)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tone == .warning ? Palette.waitBg : Palette.surface,
                    in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous)
                .strokeBorder(tone == .warning ? Palette.waitDot.opacity(0.35) : Palette.border)
        )
    }
}

// MARK: - 专员动作审批卡（含快捷拒绝理由与结构化参数折叠）

private struct StaffActionApprovalCard: View {
    let card: StaffActionCard
    let disabled: Bool
    let decide: (Bool, String) -> Void

    @State private var showRejectComposer = false
    @State private var reason = ""
    @State private var showParams = false

    private let quickReasons = ["不需要执行", "参数有误", "稍后在电脑处理"]

    var body: some View {
        ApprovalCardFrame(
            title: "\(card.memberName) · \(ApprovalLabels.category(card.kind))",
            subtitle: "\(card.roleTitle) · 第 \(card.round) 轮 · \(card.tool)",
            statusText: card.requiresDesktop ? "需电脑批准" : VCCopy.Status.waiting,
            tainted: card.tainted ? "本回合读过外部内容，请核对这次具体动作；本次批准不产生同类放行。" : nil,
            bodyText: card.message
        ) {
            VStack(alignment: .leading, spacing: VCSpace.space2) {
                Button {
                    withAnimation(.snappy) { showParams.toggle() }
                } label: {
                    HStack(spacing: VCSpace.space2) {
                        Image(systemName: "chevron.right")
                            .font(.caption2.weight(.semibold))
                            .rotationEffect(.degrees(showParams ? 90 : 0))
                        Text("查看完整参数与任务编号")
                            .font(.caption.weight(.medium))
                        Spacer()
                    }
                    .foregroundStyle(Palette.muted)
                    .padding(.vertical, 4)
                }
                .buttonStyle(.plain)

                if showParams {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(card.argsText)
                            .font(.system(.caption, design: .monospaced))
                            .foregroundStyle(Palette.text)
                            .textSelection(.enabled)
                        Text("任务：\(card.taskId) · 工具：\(card.tool)")
                            .font(.caption2)
                            .foregroundStyle(Palette.faint)
                    }
                    .padding(VCSpace.space3)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Palette.sunken, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }

                if card.canDecideOnPhone() && showRejectComposer {
                    VStack(alignment: .leading, spacing: VCSpace.space2) {
                        Text("不执行的理由")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(Palette.secondary)
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: VCSpace.space2) {
                                ForEach(quickReasons, id: \.self) { preset in
                                    Button(preset) {
                                        VCHaptics.tap()
                                        reason = preset
                                    }
                                    .font(.caption.weight(.medium))
                                    .foregroundStyle(reason == preset ? Palette.onAccent : Palette.text)
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 6)
                                    .background(reason == preset ? Palette.accent : Palette.fill, in: Capsule())
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                        TextField("输入或补充理由（最多 2000 字）", text: $reason, axis: .vertical)
                            .lineLimit(2...4)
                            .font(.subheadline)
                            .padding(VCSpace.space3)
                            .background(Palette.sunken, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                            .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(Palette.border))
                            .disabled(disabled)
                    }
                } else if !card.canDecideOnPhone() {
                    Text(card.requiresDesktop && card.isPending
                         ? "该动作风险等级较高，需在电脑端 VortoOne 批准，手机仅可查看。"
                         : "这张卡片状态已变更或过期，请下拉刷新核对。")
                        .font(.caption)
                        .foregroundStyle(Palette.muted)
                }
            }
        } actions: {
            if card.canDecideOnPhone() {
                if showRejectComposer {
                    HStack(spacing: VCSpace.space2 + 2) {
                        Button("取消") {
                            withAnimation(.snappy) { showRejectComposer = false }
                        }
                        .buttonStyle(VCSecondaryButtonStyle())

                        Button("确认不执行") {
                            VCHaptics.warning()
                            decide(false, reason)
                        }
                        .buttonStyle(VCSecondaryButtonStyle(danger: true, fullWidth: true))
                        .disabled(disabled
                                  || reason.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                  || reason.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count > 2000)
                    }
                } else {
                    HStack(spacing: VCSpace.space2 + 2) {
                        Button("不执行") {
                            VCHaptics.tap()
                            withAnimation(.snappy) { showRejectComposer = true }
                        }
                        .buttonStyle(VCSecondaryButtonStyle(danger: true, fullWidth: true))
                        .disabled(disabled)

                        Button("批准这一次") {
                            VCHaptics.confirm()
                            decide(true, "")
                        }
                        .buttonStyle(VCPrimaryButtonStyle(fullWidth: true))
                        .disabled(disabled)
                    }
                }
            }
        }
        .accessibilityIdentifier("native-staff-action-" + card.id)
    }
}

// MARK: - 审批历史与手机权限说明（现代化卡片流替代原 List 长文）

private struct ApprovalHistoryView: View {
    let entry: AssistantEntry
    let session: AssistantSession
    let canWrite: Bool
    let readOnlyReason: String

    @State private var snapshot: OwnerAccessSnapshot?
    @State private var source = ""
    @State private var error = ""
    @State private var loading = false
    @State private var request = UUID()
    @State private var showRules = false

    private var identity: String { entry.displayAddress + ":" + (session.credential?.token ?? "") }
    private var visible: OwnerAccessSnapshot? { source == identity ? snapshot : nil }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: VCSpace.space3) {
                if !canWrite {
                    Text(readOnlyReason)
                        .font(.subheadline)
                        .foregroundStyle(Palette.muted)
                        .vcCard()
                } else {
                    if loading && visible == nil {
                        HStack(spacing: VCSpace.space2) {
                            ProgressView()
                            Text("正在核对审批记录…").font(.subheadline).foregroundStyle(Palette.muted)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, VCSpace.space8)
                    }
                    if !error.isEmpty {
                        Text(error)
                            .font(.footnote)
                            .foregroundStyle(Palette.waitText)
                            .vcCard()
                    }
                    if let value = visible {
                        permissionsSummaryCard(value)

                        if value.history.status != "current" {
                            Text("部分审批记录来源待核对，当前列表可能不完整。")
                                .font(.footnote)
                                .foregroundStyle(Palette.waitText)
                                .padding(.horizontal, VCSpace.space1)
                        }
                        if !value.history.unavailableLabels.isEmpty {
                            Text("待核对来源：" + value.history.unavailableLabels.joined(separator: "、"))
                                .font(.caption)
                                .foregroundStyle(Palette.waitText)
                                .padding(.horizontal, VCSpace.space1)
                        }
                        if value.history.entries.isEmpty {
                            Text(value.history.status == "current" ? "最近没有审批记录。" : "暂时无法确认审批记录。")
                                .font(.subheadline)
                                .foregroundStyle(Palette.muted)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, VCSpace.space8)
                        } else {
                            ForEach(value.history.entries) { row in
                                historyRowCard(row)
                            }
                        }

                        Text("汇总读取时间：\(value.generatedAt)")
                            .font(.caption2)
                            .foregroundStyle(Palette.faint)
                            .padding(.horizontal, VCSpace.space1)
                    }
                }
            }
            .padding(VCSpace.space4)
        }
        .task(id: identity) {
            guard canWrite else { return }
            snapshot = nil
            source = ""
            await refresh()
        }
        .refreshable { await refresh() }
    }

    private func permissionsSummaryCard(_ value: OwnerAccessSnapshot) -> some View {
        VStack(alignment: .leading, spacing: VCSpace.space2) {
            Button {
                withAnimation(.snappy) { showRules.toggle() }
            } label: {
                HStack {
                    Label("手机端权限边界", systemImage: "shield.lefthalf.filled")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Palette.text)
                    Spacer()
                    StatusPill(
                        text: value.permissions.effectiveLevel == "reads" ? "只读免确认" : "每次询问",
                        kind: .info
                    )
                    Image(systemName: "chevron.right")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(Palette.faint)
                        .rotationEffect(.degrees(showRules ? 90 : 0))
                }
            }
            .buttonStyle(.plain)

            if showRules {
                VStack(alignment: .leading, spacing: 6) {
                    Text("• 手机对话可查资料、改自己的事项与记忆；命令执行、任意文件写入、操控电脑与对外发送仅限电脑端。")
                    Text("• 读过外部内容后，已有免确认授权立即失效，全部转为逐次确认。")
                    Text("• 普通确认使用日常芯片钥匙；加强确认与本轮同类授权强制触发 Face ID。")
                }
                .font(.caption)
                .foregroundStyle(Palette.muted)
                .lineSpacing(3)
                .padding(.top, 4)
            }
        }
        .vcCard()
    }

    private func historyRowCard(_ row: OwnerAccessSnapshot.Entry) -> some View {
        VStack(alignment: .leading, spacing: VCSpace.space2) {
            HStack(alignment: .center, spacing: VCSpace.space2) {
                Text(row.label)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Palette.text)
                Spacer()
                StatusPill(text: row.outcomeLabel, kind: pillKind(for: row.approvalOutcome ?? row.decision))
            }
            HStack(spacing: 6) {
                Text(row.sourceLabel)
                Text("·")
                Text(row.scopeLabel)
                Text("·")
                Text(row.originLabel)
            }
            .font(.caption)
            .foregroundStyle(Palette.secondary)

            HStack(spacing: VCSpace.space2) {
                Text(row.recordLabel)
                Text("·")
                Text(row.ts.isEmpty ? "时点待核对" : row.ts)
                if row.tainted {
                    StatusPill(text: "含外部内容", kind: .waiting)
                }
            }
            .font(.caption2)
            .foregroundStyle(Palette.faint)

            if let status = row.sourceStatusLabel {
                Text("来源状态：\(status)").font(.caption2).foregroundStyle(Palette.muted)
            }
            if row.decisionMetadataMissing == true {
                Text("来源与时点未完整记录，请人工核对。").font(.caption2).foregroundStyle(Palette.waitText)
            }
        }
        .vcCard(padding: VCSpace.space3 + 2)
    }

    private func pillKind(for outcome: String) -> StatusPill.Kind {
        switch outcome {
        case "approved", "allowed": return .done
        case "denied", "rejected": return .failed
        case "timeout", "expired", "pending", "interrupted": return .waiting
        default: return .unknown
        }
    }

    @MainActor
    private func refresh() async {
        guard canWrite, let credential = session.credential else { return }
        let expected = identity
        let attempt = UUID()
        request = attempt
        loading = true
        error = ""
        defer { if request == attempt { loading = false } }
        do {
            let value = try await MobileAPI(entry: entry).ownerAccess(credential)
            guard request == attempt, identity == expected, !Task.isCancelled else { return }
            snapshot = value
            source = expected
        } catch {
            guard request == attempt, identity == expected, !Task.isCancelled else { return }
            snapshot = nil
            source = ""
            self.error = "权限与审批记录暂时读不到，请下拉刷新核对。"
        }
    }
}
