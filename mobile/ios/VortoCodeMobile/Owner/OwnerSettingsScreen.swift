import SwiftUI
import UIKit
import MobileCore

/// 所有者「我的 / 设置」页：形象卡片、安全芯片与推送状态、二级连接诊断与账号管理。
struct OwnerSettingsScreen: View {
    let entry: AssistantEntry
    let session: AssistantSession
    let owner: OwnerSession
    let assistantName: String
    let statusLine: AssistantStatusLine
    let slimeMood: SlimeMood

    @State private var confirmLogout = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: VCSpace.space4) {
                    heroProfileCard

                    securityStatusCard

                    diagnosticsLinkCard

                    accountCard

                    if !session.pendingLogouts.isEmpty {
                        PendingLogoutView(session: session)
                    }

                    Text("VortoOne iOS · \(AppVersionInfo.shortVersion)\n会话与芯片钥匙存于本机钥匙串，推送正文端到端加密。")
                        .font(.caption)
                        .foregroundStyle(Palette.faint)
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: .infinity)
                        .padding(.top, VCSpace.space2)
                }
                .padding(VCSpace.space4)
            }
            .background(Palette.bg)
            .navigationTitle(VCCopy.Nav.me)
            .navigationBarTitleDisplayMode(.large)
            .refreshable {
                await session.refreshAndWait(entry)
                if let c = session.credential { await owner.refresh(entry, c) }
            }
            .confirmationDialog("退出这台手机的账号？", isPresented: $confirmLogout, titleVisibility: .visible) {
                Button("确认退出", role: .destructive) {
                    VCHaptics.warning()
                    session.logout(entry)
                }
            } message: {
                Text("会清除本机安全会话并请求服务端撤销；电脑登录与其他手机不受影响。")
            }
        }
    }

    private var heroProfileCard: some View {
        VStack(alignment: .leading, spacing: VCSpace.space3) {
            HStack(spacing: VCSpace.space3 + 2) {
                SlimeAvatar(mood: slimeMood, size: 56)
                VStack(alignment: .leading, spacing: 4) {
                    Text(assistantName)
                        .font(.title3.weight(.bold))
                        .foregroundStyle(Palette.text)
                    Text(statusLine.text)
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(Palette.tone(statusLine.tone))
                }
                Spacer()
                StatusPill(
                    text: session.contact.isProblem ? "离线" : "在线",
                    kind: session.contact.isProblem ? .failed : .done
                )
            }

            Divider().overlay(Palette.divider)

            HStack(spacing: VCSpace.space2) {
                Image(systemName: session.contact.isProblem ? "wifi.exclamationmark" : "desktopcomputer")
                    .font(.caption)
                    .foregroundStyle(session.contact.isProblem ? Palette.dangerText : Palette.muted)
                Text(session.contact.text())
                    .font(.caption)
                    .foregroundStyle(session.contact.isProblem ? Palette.dangerText : Palette.muted)
                Spacer()
            }
            .accessibilityIdentifier("native-contact")

            Text(entry.displayAddress)
                .font(.caption.monospaced())
                .foregroundStyle(Palette.faint)
                .textSelection(.enabled)
        }
        .vcCard(padding: VCSpace.space5)
    }

    private var securityStatusCard: some View {
        VStack(alignment: .leading, spacing: VCSpace.space3) {
            Text("安全与推送")
                .font(.footnote.weight(.semibold))
                .foregroundStyle(Palette.muted)

            statusRow(
                symbol: "cpu",
                title: "安全芯片签名",
                value: owner.canWrite ? "已就绪" : (owner.approvalCode != nil ? "等待电脑批准" : "只读"),
                kind: owner.canWrite ? .done : (owner.approvalCode != nil ? .waiting : .unknown)
            )
            Divider().overlay(Palette.divider)
            statusRow(
                symbol: "bell.badge.fill",
                title: "端到端加密推送",
                value: PushRegistry.shared.token != nil ? "已登记" : "等待系统令牌",
                kind: PushRegistry.shared.token != nil ? .done : .info
            )

            if let code = owner.approvalCode {
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("待电脑批准核对码")
                            .font(.caption)
                            .foregroundStyle(Palette.waitText)
                        Text(code)
                            .font(.system(.title3, design: .monospaced, weight: .bold))
                            .foregroundStyle(Palette.text)
                    }
                    Spacer()
                    Button("复制") {
                        UIPasteboard.general.string = code
                        VCHaptics.tap()
                    }
                    .buttonStyle(VCSecondaryButtonStyle())
                }
                .padding(VCSpace.space3)
                .background(Palette.waitBg, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
            }

            Text("性格、长期记忆与定时任务请在电脑端 VortoOne 编辑；手机端专注于随时续聊与审批拍板。")
                .font(.caption)
                .foregroundStyle(Palette.muted)
                .lineSpacing(3)
        }
        .vcCard()
    }

    private var diagnosticsLinkCard: some View {
        NavigationLink {
            SourceDiagnosticsView(entry: entry, session: session, assistantName: assistantName)
        } label: {
            HStack(spacing: VCSpace.space3) {
                Image(systemName: "checkmark.shield")
                    .font(.body.weight(.semibold))
                    .foregroundStyle(Palette.accent)
                    .frame(width: 32, height: 32)
                    .background(Palette.accentSoft, in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                VStack(alignment: .leading, spacing: 2) {
                    Text("连接与来源核对")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Palette.text)
                    Text(session.reading.allCurrent ? "各来源最近读取有效" : "查看助手资料与主聊天核对状态")
                        .font(.caption)
                        .foregroundStyle(Palette.muted)
                }
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Palette.faint)
            }
            .vcCard()
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("native-open-diagnostics")
    }

    private var accountCard: some View {
        VStack(alignment: .leading, spacing: VCSpace.space3) {
            Text("会话与账号")
                .font(.footnote.weight(.semibold))
                .foregroundStyle(Palette.muted)

            if let until = session.credential?.expiresAt {
                HStack {
                    Text("本机会话有效期")
                        .font(.subheadline)
                        .foregroundStyle(Palette.secondary)
                    Spacer()
                    Text(CompactDateFormat.noticeTime(Date(timeIntervalSince1970: Double(until))))
                        .font(.footnote)
                        .foregroundStyle(Palette.muted)
                }
                Divider().overlay(Palette.divider)
            }

            Button("退出手机账号", role: .destructive) {
                confirmLogout = true
            }
            .buttonStyle(VCSecondaryButtonStyle(danger: true, fullWidth: true))
            .disabled(session.busy)
            .accessibilityIdentifier("native-logout")
        }
        .vcCard()
    }

    private func statusRow(symbol: String, title: String, value: String, kind: StatusPill.Kind) -> some View {
        HStack(spacing: VCSpace.space2 + 2) {
            Image(systemName: symbol)
                .font(.subheadline)
                .foregroundStyle(Palette.accent)
                .frame(width: 22)
            Text(title)
                .font(.subheadline)
                .foregroundStyle(Palette.text)
            Spacer()
            StatusPill(text: value, kind: kind)
        }
    }
}

// MARK: - 连接与来源核对（二级诊断页，保留所有核对语义与 UI 测试标识）

struct SourceDiagnosticsView: View {
    let entry: AssistantEntry
    let session: AssistantSession
    let assistantName: String

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: VCSpace.space4) {
                VStack(alignment: .leading, spacing: VCSpace.space2) {
                    Text("助理")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Palette.muted)
                    HStack {
                        Text("当前名字").font(.subheadline).foregroundStyle(Palette.secondary)
                        Spacer()
                        Text(session.reading.profile.data?.name ?? assistantName)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Palette.text)
                    }
                }
                .vcCard()

                VStack(alignment: .leading, spacing: VCSpace.space3) {
                    Text("来源核对")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Palette.muted)

                    ReadingStatus(session: session)
                    Divider().overlay(Palette.divider)
                    SourceStatus(title: "助手资料", source: session.reading.profile)
                    Divider().overlay(Palette.divider)
                    SourceStatus(title: "主聊天", source: session.reading.mainChat)

                    Button("重新核对来源") {
                        VCHaptics.tap()
                        session.refresh(entry)
                    }
                    .buttonStyle(VCSecondaryButtonStyle(fullWidth: true))
                    .disabled(session.busy)
                    .accessibilityIdentifier("native-retry-sources")
                }
                .vcCard()
            }
            .padding(VCSpace.space4)
        }
        .background(Palette.bg)
        .navigationTitle("连接与来源核对")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await session.refreshAndWait(entry) }
    }
}

struct ReadingStatus: View {
    let session: AssistantSession

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if session.busy {
                HStack(spacing: VCSpace.space2) {
                    ProgressView().controlSize(.small)
                    Text(session.phase.label).font(.subheadline)
                }
            } else if session.reading.instanceId != nil {
                if session.reading.allCurrent {
                    Label("各来源最近读取有效", systemImage: "checkmark.shield.fill")
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(Palette.doneText)
                } else {
                    Label("部分来源待核对，旧内容标为历史", systemImage: "clock.badge.exclamationmark")
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(Palette.waitText)
                }
            } else {
                Text("尚未取得助手记录").font(.subheadline).foregroundStyle(Palette.muted)
            }
            if !session.note.isEmpty {
                Text(session.note)
                    .font(.footnote)
                    .foregroundStyle(Palette.waitText)
            }
        }
        .accessibilityIdentifier("native-freshness")
    }
}

struct SourceStatus<Value: Codable & Sendable>: View {
    let title: String
    let source: ReadSource<Value>

    private var state: String {
        switch source.freshness {
        case .current: return "最近读取有效"
        case .historical: return "历史内容，等待重新核对"
        case .unavailable: return "来源待核对"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Label("\(title)：\(state)",
                  systemImage: source.freshness == .current ? "checkmark.shield" : "clock.badge.exclamationmark")
                .font(.footnote.weight(.medium))
                .foregroundStyle(source.freshness == .current ? Palette.secondary : Palette.waitText)
            if let checked = source.checkedDate {
                Text("上次核对：\(checked.formatted(date: .abbreviated, time: .standard))")
                    .font(.caption2)
                    .foregroundStyle(Palette.faint)
            }
        }
    }
}
