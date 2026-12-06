import SwiftUI
import MobileCore

/// 成员手机主外壳（ADR-033 第 4 步）：清爽的两栏原生 Tab（收件箱 + 我的）。
struct MemberShellView: View {
    @Bindable var member: MemberSession
    @State private var selectedTab: MemberTab = .inbox

    var body: some View {
        TabView(selection: $selectedTab) {
            MemberInboxScreen(member: member)
                .tabItem {
                    Label(VCCopy.Nav.inbox, systemImage: "tray.full.fill")
                }
                .badge(member.unreadCount)
                .tag(MemberTab.inbox)

            MemberSettingsScreen(member: member)
                .tabItem {
                    Label(VCCopy.Nav.me, systemImage: "person.crop.circle")
                }
                .tag(MemberTab.me)
        }
        .tint(Palette.accent)
        .task {
            await member.loadAll()
        }
    }
}

// MARK: - 成员收件箱

struct MemberInboxScreen: View {
    @Bindable var member: MemberSession
    @State private var onlyUnread = false
    @State private var selectedNotice: MemberNotice?

    private var shownItems: [MemberNotice] {
        onlyUnread ? member.inbox.items.filter(\.isUnread) : member.inbox.items
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                HStack(spacing: VCSpace.space2) {
                    filterChip("全部 (\(member.inbox.items.count))", active: !onlyUnread) { onlyUnread = false }
                    filterChip("未读 (\(member.unreadCount))", active: onlyUnread) { onlyUnread = true }
                    Spacer()
                }
                .padding(.horizontal, VCSpace.space4)
                .padding(.vertical, VCSpace.space2)

                ScrollView {
                    LazyVStack(alignment: .leading, spacing: VCSpace.space3) {
                        if !member.note.isEmpty {
                            HStack(spacing: VCSpace.space2) {
                                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(Palette.waitText)
                                Text(member.note).font(.footnote).foregroundStyle(Palette.waitText)
                            }
                            .padding(VCSpace.space3)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Palette.waitBg, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
                        }

                        if member.inbox.approvalsOnDesktop {
                            HStack(alignment: .top, spacing: VCSpace.space2 + 2) {
                                Image(systemName: "desktopcomputer")
                                    .font(.subheadline)
                                    .foregroundStyle(Palette.accent)
                                    .padding(.top, 1)
                                Text(VCCopy.Member.desktopApprovalNote)
                                    .font(.caption)
                                    .foregroundStyle(Palette.secondary)
                                    .lineSpacing(2)
                            }
                            .padding(VCSpace.space3)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Palette.sidebar, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
                            .overlay(RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous).strokeBorder(Palette.border))
                        }

                        if shownItems.isEmpty && !member.loading {
                            emptyInboxView
                        } else {
                            ForEach(shownItems) { notice in
                                noticeRow(notice)
                            }
                        }
                    }
                    .padding(VCSpace.space4)
                }
                .refreshable { await member.refreshInbox() }
            }
            .background(Palette.bg)
            .navigationTitle(VCCopy.Nav.inbox)
            .navigationBarTitleDisplayMode(.large)
            .toolbar {
                ToolbarItemGroup(placement: .topBarTrailing) {
                    if member.unreadCount > 0 {
                        Button(VCCopy.Member.markAllRead) {
                            Task { await member.markAllRead() }
                        }
                        .font(.footnote.weight(.semibold))
                    }
                    Button {
                        VCHaptics.tap()
                        Task { await member.refreshInbox() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .accessibilityLabel("刷新收件箱")
                }
            }
            .sheet(item: $selectedNotice) { notice in
                MemberNoticeDetailSheet(notice: notice)
            }
        }
    }

    private func filterChip(_ title: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button {
            VCHaptics.tap()
            action()
        } label: {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(active ? Palette.onInk : Palette.secondary)
                .padding(.horizontal, 12)
                .padding(.vertical, 7)
                .background(active ? Palette.ink : Palette.fill, in: Capsule())
        }
        .buttonStyle(.plain)
    }

    private func noticeRow(_ notice: MemberNotice) -> some View {
        Button {
            VCHaptics.tap()
            selectedNotice = notice
            if notice.isUnread {
                Task { await member.markRead([notice.id]) }
            }
        } label: {
            HStack(alignment: .top, spacing: VCSpace.space3) {
                ZStack(alignment: .topTrailing) {
                    Image(systemName: iconName(for: notice.kind))
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(notice.isUnread ? Palette.accent : Palette.muted)
                        .frame(width: 34, height: 34)
                        .background(notice.isUnread ? Palette.accentSoft : Palette.fill,
                                    in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                    if notice.isUnread {
                        Circle()
                            .fill(Palette.accent)
                            .frame(width: 9, height: 9)
                            .overlay(Circle().stroke(Palette.surface, lineWidth: 1.5))
                            .offset(x: 2, y: -2)
                    }
                }

                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(notice.displayTitle)
                            .font(.subheadline.weight(notice.isUnread ? .semibold : .medium))
                            .foregroundStyle(Palette.text)
                            .lineLimit(1)
                        Spacer(minLength: VCSpace.space2)
                        if let date = notice.parsedDate {
                            Text(CompactDateFormat.noticeTime(date))
                                .font(.caption2)
                                .foregroundStyle(Palette.faint)
                                .fixedSize()
                        }
                    }

                    Text(notice.displayBody)
                        .font(.subheadline)
                        .foregroundStyle(notice.isUnread ? Palette.secondary : Palette.muted)
                        .lineLimit(3)
                        .multilineTextAlignment(.leading)

                    if notice.isUnread {
                        HStack {
                            Spacer()
                            Button("标为已读") {
                                Task { await member.markRead([notice.id]) }
                            }
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(Palette.accent)
                            .buttonStyle(.plain)
                        }
                        .padding(.top, 2)
                    }
                }
            }
            .vcCard(padding: VCSpace.space3 + 2)
        }
        .buttonStyle(.plain)
    }

    private var emptyInboxView: some View {
        VStack(spacing: VCSpace.space4) {
            SlimeAvatar(mood: .idle, size: 60)
            VStack(spacing: 6) {
                Text(onlyUnread ? "没有未读消息" : VCCopy.Member.inboxEmpty)
                    .font(.headline)
                    .foregroundStyle(Palette.text)
                Text("你的任务结果、频道 @提醒和私信会实时同步到这里，并附带端到端加密锁屏推送。")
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

    private func iconName(for kind: String) -> String {
        switch kind {
        case "mention": return "at"
        case "dm": return "bubble.left.fill"
        case "approval": return "checkmark.shield.fill"
        default: return "sparkles"
        }
    }
}

private struct MemberNoticeDetailSheet: View {
    let notice: MemberNotice
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: VCSpace.space4) {
                    VStack(alignment: .leading, spacing: VCSpace.space2) {
                        Text(notice.displayTitle)
                            .font(.title3.weight(.bold))
                            .foregroundStyle(Palette.text)
                        if let date = notice.parsedDate {
                            Text(date.formatted(date: .abbreviated, time: .shortened))
                                .font(.caption)
                                .foregroundStyle(Palette.faint)
                        }
                    }

                    MarkdownMessageView(text: notice.displayBody)
                        .vcCard()

                    HStack(alignment: .top, spacing: VCSpace.space2 + 2) {
                        Image(systemName: "desktopcomputer")
                            .foregroundStyle(Palette.accent)
                            .padding(.top, 1)
                        Text("成员手机模式当前用于及时接收加密推送、查看收件箱和标记已读。如需回复对话、派活或批准操作，请在电脑端 VortoOne 处理。")
                            .font(.footnote)
                            .foregroundStyle(Palette.muted)
                            .lineSpacing(3)
                    }
                    .vcCard()
                }
                .padding(VCSpace.space5)
            }
            .background(Palette.bg)
            .navigationTitle("通知详情")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) { Button("完成") { dismiss() } }
            }
        }
    }
}

// MARK: - 成员设置与设备列表

struct MemberSettingsScreen: View {
    @Bindable var member: MemberSession
    @State private var confirmLogout = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: VCSpace.space4) {
                    if let cred = member.credential {
                        VStack(alignment: .leading, spacing: VCSpace.space3) {
                            HStack(spacing: VCSpace.space3) {
                                SlimeAvatar(mood: .idle, size: 52)
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(cred.deviceName)
                                        .font(.headline)
                                        .foregroundStyle(Palette.text)
                                    Text("成员模式 · 只读收件箱与加密推送")
                                        .font(.caption)
                                        .foregroundStyle(Palette.muted)
                                }
                                Spacer()
                                StatusPill(text: "已配对", kind: .done)
                            }
                            Divider().overlay(Palette.divider)
                            Text(cred.origin)
                                .font(.caption.monospaced())
                                .foregroundStyle(Palette.faint)
                            HStack {
                                Text("端到端加密推送")
                                    .font(.subheadline)
                                    .foregroundStyle(Palette.secondary)
                                Spacer()
                                StatusPill(text: member.pushRegistered ? "已登记" : "待登记",
                                           kind: member.pushRegistered ? .done : .info)
                            }
                        }
                        .vcCard(padding: VCSpace.space5)
                    }

                    VStack(alignment: .leading, spacing: VCSpace.space3) {
                        Text("我登记的手机（\(member.devices.count)）")
                            .font(.footnote.weight(.semibold))
                            .foregroundStyle(Palette.muted)
                        if member.devices.isEmpty {
                            Text("暂未拉取到设备列表，下拉刷新重试。")
                                .font(.footnote)
                                .foregroundStyle(Palette.muted)
                        } else {
                            ForEach(Array(member.devices.enumerated()), id: \.element.id) { index, device in
                                if index > 0 { Divider().overlay(Palette.divider) }
                                HStack {
                                    VStack(alignment: .leading, spacing: 2) {
                                        HStack(spacing: 6) {
                                            Text(device.name)
                                                .font(.subheadline.weight(.medium))
                                                .foregroundStyle(Palette.text)
                                            if device.isThisDevice {
                                                StatusPill(text: "本机", kind: .info)
                                            }
                                        }
                                        Text("登记于 \(CompactDateFormat.dateOnly(Date(timeIntervalSince1970: Double(device.createdAt))))")
                                            .font(.caption2)
                                            .foregroundStyle(Palette.faint)
                                    }
                                    Spacer()
                                    if device.push {
                                        Image(systemName: "bell.fill")
                                            .font(.caption)
                                            .foregroundStyle(Palette.doneText)
                                    }
                                }
                            }
                        }
                    }
                    .vcCard()

                    VStack(alignment: .leading, spacing: VCSpace.space2) {
                        Button("退出成员模式", role: .destructive) {
                            confirmLogout = true
                        }
                        .buttonStyle(VCSecondaryButtonStyle(danger: true, fullWidth: true))
                        .accessibilityIdentifier("member-logout")

                        Text("退出会立即撤销这台手机的成员凭据并停止推送；随时可在电脑端重新扫码配对。")
                            .font(.caption)
                            .foregroundStyle(Palette.muted)
                            .padding(.horizontal, VCSpace.space1)
                    }

                    Text("VortoOne iOS · \(AppVersionInfo.shortVersion)")
                        .font(.caption)
                        .foregroundStyle(Palette.faint)
                        .frame(maxWidth: .infinity, alignment: .center)
                }
                .padding(VCSpace.space4)
            }
            .background(Palette.bg)
            .navigationTitle(VCCopy.Nav.me)
            .navigationBarTitleDisplayMode(.large)
            .refreshable { await member.refreshDevices() }
            .confirmationDialog("退出这台手机？", isPresented: $confirmLogout, titleVisibility: .visible) {
                Button("退出并撤销设备", role: .destructive) {
                    VCHaptics.warning()
                    Task { await member.logout() }
                }
            } message: {
                Text("这台手机将停止接收成员通知推送。")
            }
        }
    }
}
