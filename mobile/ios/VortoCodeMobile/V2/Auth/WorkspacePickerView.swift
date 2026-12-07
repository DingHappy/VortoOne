import MobileCore
import SwiftUI

/// ADR-036 瘦登录平台「工作空间选择器」：
/// 用户通过 account.vortotech.com 登录后，在此发现自己拥有或加入的所有 Home（含在线状态、角色与未读），
/// 点按任意空间自动向平台申请 60 秒一次性 Scoped Assertion 并直连该 Home。
struct WorkspacePickerView: View {
    @ObservedObject var store: WorkspaceStore

    @State private var showInviteSheet: Bool = false
    @State private var showSelfHostSheet: Bool = false
    @State private var showSignOutConfirm: Bool = false

    var body: some View {
        ZStack {
            SkyHorizonBackdrop()

            VStack(spacing: 0) {
                headerBar
                    .padding(.horizontal, 24)
                    .padding(.top, 20)
                    .padding(.bottom, 16)

                ScrollView {
                    VStack(spacing: 14) {
                        if let err = store.authError, !err.isEmpty {
                            HStack(alignment: .top, spacing: 8) {
                                Image(systemName: "exclamationmark.triangle.fill")
                                    .font(.system(size: 13))
                                    .foregroundStyle(Palette.dangerText)
                                    .padding(.top, 2)
                                Text(err)
                                    .font(.system(size: 13))
                                    .foregroundStyle(Palette.dangerText)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            .padding(12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .fill(Palette.dangerBg)
                            )
                        }

                        if store.isLoadingPlatformWorkspaces && store.platformWorkspaces.isEmpty {
                            VStack(spacing: 12) {
                                ProgressView()
                                Text("正在发现你的工作空间…")
                                    .font(.system(size: 14))
                                    .foregroundStyle(Palette.inkMuted)
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 52)
                        } else if store.platformWorkspaces.isEmpty {
                            emptyDirectoryCard
                        } else {
                            VStack(spacing: 10) {
                                ForEach(store.platformWorkspaces) { item in
                                    workspaceCard(item)
                                }
                            }
                        }

                        // Secondary Actions
                        HStack(spacing: 10) {
                            Button {
                                store.authError = nil
                                showInviteSheet = true
                            } label: {
                                HStack(spacing: 6) {
                                    Image(systemName: "qrcode.viewfinder")
                                        .font(.system(size: 14, weight: .semibold))
                                    Text("邀请码 / 扫码加入")
                                        .font(.system(size: 14, weight: .semibold))
                                }
                                .frame(maxWidth: .infinity)
                                .frame(height: 46)
                                .background(
                                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                                        .fill(Palette.surface)
                                        .overlay(
                                            RoundedRectangle(cornerRadius: 14, style: .continuous)
                                                .strokeBorder(Palette.line, lineWidth: 1)
                                        )
                                )
                                .foregroundStyle(Palette.ink)
                            }
                            .buttonStyle(.plain)
                            .accessibilityIdentifier("picker.joinInviteButton")

                            Button {
                                Task { await store.loadPlatformWorkspaces() }
                            } label: {
                                HStack(spacing: 5) {
                                    Image(systemName: "arrow.clockwise")
                                        .font(.system(size: 13, weight: .semibold))
                                    Text("刷新")
                                        .font(.system(size: 14, weight: .medium))
                                }
                                .frame(width: 84, height: 46)
                                .background(
                                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                                        .fill(Palette.surface)
                                        .overlay(
                                            RoundedRectangle(cornerRadius: 14, style: .continuous)
                                                .strokeBorder(Palette.line, lineWidth: 1)
                                        )
                                )
                                .foregroundStyle(Palette.inkMuted)
                            }
                            .buttonStyle(.plain)
                            .disabled(store.isLoadingPlatformWorkspaces)
                        }
                        .padding(.top, 4)
                    }
                    .padding(.horizontal, 20)
                    .padding(.bottom, 28)
                }
                .refreshable {
                    await store.loadPlatformWorkspaces()
                }

                // Bottom Escape Hatch & Account Footer
                VStack(spacing: 10) {
                    Button {
                        store.authError = nil
                        showSelfHostSheet = true
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "server.rack")
                                .font(.system(size: 12, weight: .medium))
                            Text("连接到自建服务器")
                                .font(.system(size: 13, weight: .medium))
                            Image(systemName: "chevron.right")
                                .font(.system(size: 10, weight: .semibold))
                        }
                        .foregroundStyle(Palette.inkMuted)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 6)
                    }

                    Text("数据留在各工作空间主机，平台仅提供身份与路由")
                        .font(.system(size: 11))
                        .foregroundStyle(Palette.inkMuted.opacity(0.75))
                }
                .padding(.bottom, 20)
            }
        }
        .task {
            if store.platformWorkspaces.isEmpty {
                await store.loadPlatformWorkspaces()
            }
        }
        .sheet(isPresented: $showInviteSheet) {
            InviteScanSheet(store: store)
        }
        .sheet(isPresented: $showSelfHostSheet) {
            SelfHostConnectSheet(store: store, initialEmail: store.platformEmail ?? "")
        }
        .confirmationDialog("退出 VortoOne 平台账号？", isPresented: $showSignOutConfirm, titleVisibility: .visible) {
            Button("退出平台账号", role: .destructive) {
                Task { await store.signOutPlatformAccount() }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("将清除本机的平台登录凭证，并返回登录页。")
        }
    }

    // MARK: - Header

    private var headerBar: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 5) {
                Text("选择工作空间")
                    .font(.system(size: 26, weight: .bold, design: .rounded))
                    .foregroundStyle(Palette.ink)
                    .tracking(-0.3)

                if let email = store.platformEmail, !email.isEmpty {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(Palette.okText)
                            .frame(width: 7, height: 7)
                        Text(email)
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(Palette.inkMuted)
                            .lineLimit(1)
                    }
                } else {
                    Text("轻点任意空间即可直连协作")
                        .font(.system(size: 14))
                        .foregroundStyle(Palette.inkMuted)
                }
            }

            Spacer()

            Button {
                showSignOutConfirm = true
            } label: {
                Text("退出")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(Palette.inkMuted)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 7)
                    .background(
                        Capsule(style: .continuous)
                            .fill(Palette.surface.opacity(0.85))
                            .overlay(
                                Capsule(style: .continuous)
                                    .strokeBorder(Palette.line, lineWidth: 0.75)
                            )
                    )
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("picker.signOutPlatformButton")
        }
    }

    // MARK: - Workspace Row Card

    private func workspaceCard(_ item: PlatformWorkspaceItem) -> some View {
        let isConnecting = store.connectingHomeId == item.homeId
        let isOnline = item.online ?? true
        let cleanHost = item.endpoint
            .replacingOccurrences(of: "https://", with: "")
            .replacingOccurrences(of: "http://", with: "")

        return Button {
            Task { _ = await store.connectPlatformWorkspace(item) }
        } label: {
            HStack(spacing: 14) {
                ZStack(alignment: .bottomTrailing) {
                    WorkspaceMonogramBadge(name: item.name, size: 46)
                    Circle()
                        .fill(isOnline ? Palette.okText : Palette.inkMuted.opacity(0.45))
                        .frame(width: 11, height: 11)
                        .overlay(Circle().strokeBorder(Palette.surface, lineWidth: 2))
                        .offset(x: 2, y: 2)
                }

                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Text(item.name)
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(Palette.ink)
                            .lineLimit(1)

                        SectionTagPill(
                            text: item.role.displayTitle,
                            tint: item.role == .owner ? Palette.accent : Palette.okText
                        )
                    }

                    HStack(spacing: 6) {
                        Text(isOnline ? "在线" : "离线")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(isOnline ? Palette.okText : Palette.inkMuted)
                        Text("·")
                            .foregroundStyle(Palette.inkMuted.opacity(0.6))
                        Text(cleanHost)
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)
                            .lineLimit(1)
                    }
                }

                Spacer(minLength: 6)

                if isConnecting {
                    ProgressView()
                        .tint(Palette.accent)
                } else {
                    if let unread = item.unreadCount, unread > 0 {
                        UnreadCountPill(count: unread)
                    }
                    Image(systemName: "chevron.right")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Palette.inkMuted.opacity(0.55))
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 14)
            .background(
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(Palette.surface)
                    .overlay(
                        RoundedRectangle(cornerRadius: 18, style: .continuous)
                            .strokeBorder(Palette.line, lineWidth: 1)
                    )
                    .shadow(color: Color.black.opacity(0.035), radius: 10, y: 4)
            )
        }
        .buttonStyle(.plain)
        .disabled(store.connectingHomeId != nil)
        .accessibilityIdentifier("picker.workspace.\(item.homeId)")
    }

    // MARK: - Empty Directory State

    private var emptyDirectoryCard: some View {
        VStack(spacing: 14) {
            SlimeAvatar(mood: .idle, color: .sky, size: 64, framed: false, showPresence: false)
            VStack(spacing: 6) {
                Text("还没有绑定的工作空间")
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(Palette.ink)
                Text("在电脑端 VortoOne 设置中绑定此账号，或输入团队发给你的邀请码即可立刻加入。")
                    .font(.system(size: 14))
                    .foregroundStyle(Palette.inkMuted)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 32)
        .frame(maxWidth: .infinity)
        .background(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .fill(Palette.surface)
                .overlay(
                    RoundedRectangle(cornerRadius: 20, style: .continuous)
                        .strokeBorder(Palette.line, lineWidth: 1)
                )
        )
    }
}
