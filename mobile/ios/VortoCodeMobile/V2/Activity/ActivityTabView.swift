import MobileCore
import SwiftUI

/// Tab 2：动态与审批中心（对齐 Desktop HomePage：等你处理 / 全部动态，点击任意条目直达会话）。
struct ActivityTabView: View {
    @ObservedObject var store: WorkspaceStore

    @State private var rejectTarget: V2Approval?
    @State private var rejectReason: String = ""

    private var pendingApprovals: [V2Approval] {
        store.approvals.filter(\.isPending)
    }

    private var displayedNotifications: [V2Notification] {
        switch store.activityFilter {
        case .waiting:
            return store.notifications.filter(\.waiting)
        case .all:
            return store.notifications
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Picker("动态筛选", selection: $store.activityFilter) {
                        ForEach(ActivityFilter.allCases) { f in
                            Text(f.title).tag(f)
                        }
                    }
                    .pickerStyle(.segmented)
                    .padding(.horizontal, 16)
                    .padding(.top, 4)

                    if store.activityFilter == .waiting {
                        // Hardware-signed Approvals
                        if !pendingApprovals.isEmpty {
                            VStack(alignment: .leading, spacing: 10) {
                                HStack {
                                    Text("待你批准")
                                        .font(.system(size: 13, weight: .semibold))
                                        .foregroundStyle(Palette.inkMuted)
                                    SectionTagPill(text: "\(pendingApprovals.count)", tint: Palette.warnText)
                                    Spacer()
                                }
                                .padding(.horizontal, 16)

                                ForEach(pendingApprovals) { approval in
                                    InlineApprovalCard(
                                        approval: approval,
                                        agentName: store.agent(for: approval.agentId)?.name ?? "专员",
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

                        if !displayedNotifications.isEmpty {
                            notificationsSection(title: "需要关注", items: displayedNotifications)
                        }

                        if pendingApprovals.isEmpty && displayedNotifications.isEmpty {
                            allClearEmptyState
                        }
                    } else {
                        if displayedNotifications.isEmpty && pendingApprovals.isEmpty {
                            allClearEmptyState
                        } else {
                            notificationsSection(title: "最近动态", items: displayedNotifications)
                        }
                    }
                }
                .padding(.bottom, 24)
            }
            .background(Palette.bg.ignoresSafeArea())
            .refreshable {
                await store.refreshAll()
            }
            .navigationTitle("动态")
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

    private func notificationsSection(title: String, items: [V2Notification]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(Palette.inkMuted)
                .padding(.horizontal, 16)
                .padding(.top, 4)

            VStack(spacing: 0) {
                ForEach(Array(items.enumerated()), id: \.element.id) { idx, notice in
                    Button {
                        openNotificationTarget(notice)
                    } label: {
                        NotificationRow(notice: notice)
                    }
                    .buttonStyle(.plain)

                    if idx < items.count - 1 {
                        Divider().padding(.leading, 64)
                    }
                }
            }
            .background(Palette.bg)
        }
    }

    private func openNotificationTarget(_ notice: V2Notification) {
        Task {
            await store.markNotificationRead(notice)
            if let cid = notice.targetChannelId, let target = store.conversationItem(for: cid) {
                store.selectedTab = .messages
                store.navigationPath = NavigationPath()
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) {
                    store.navigationPath.append(target)
                }
            }
        }
    }

    private var allClearEmptyState: some View {
        VStack(spacing: 12) {
            Image(systemName: "checkmark.seal.fill")
                .font(.system(size: 36))
                .foregroundStyle(Palette.okText.opacity(0.85))
            Text(store.activityFilter == .waiting ? "一切就绪，没有等你处理的事" : "暂时没有新的工作动态")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(Palette.ink)
            Text("频道里的 @提及、私信提醒与 AI 审批请求都会实时汇集到这里。")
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
                    .frame(width: 38, height: 38)
                    .overlay(
                        Image(systemName: iconInfo.name)
                            .font(.system(size: 16, weight: .semibold))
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
                        .font(.system(size: 15, weight: notice.isUnread ? .semibold : .medium))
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
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .contentShape(Rectangle())
    }
}
