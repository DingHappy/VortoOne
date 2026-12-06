import SwiftUI
import MobileCore

/// 全新欢迎与双身份接入页（对齐 Desktop 0.3.x 视觉与 ADR-033/034 产品定位）。
struct WelcomeView: View {
    let entry: AssistantEntry?
    let session: AssistantSession
    let member: MemberSession
    let openConnection: () -> Void
    let openMemberPairing: () -> Void

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: VCSpace.space5) {
                    heroHeader

                    ownerEntryCard

                    if !session.note.isEmpty {
                        noticeCard(session.note, identifier: "session-note")
                    }
                    if !member.note.isEmpty {
                        noticeCard(member.note, identifier: "member-note")
                    }
                    if !session.pendingLogouts.isEmpty {
                        PendingLogoutView(session: session)
                    }

                    memberEntryCard

                    trustPillars

                    Text("VortoOne iOS · \(AppVersionInfo.shortVersion)")
                        .font(.caption)
                        .foregroundStyle(Palette.faint)
                        .frame(maxWidth: .infinity, alignment: .center)
                        .padding(.top, VCSpace.space2)
                }
                .padding(.horizontal, VCSpace.space5)
                .padding(.bottom, VCSpace.space8)
                .frame(maxWidth: 560)
                .frame(maxWidth: .infinity)
            }
            .background(Palette.bg.ignoresSafeArea())
            .toolbar(.hidden, for: .navigationBar)
        }
    }

    private var heroHeader: some View {
        VStack(alignment: .leading, spacing: VCSpace.space4) {
            HStack(alignment: .top) {
                SlimeAvatar(mood: .idle, size: 58)
                Spacer()
                Button {
                    VCHaptics.tap()
                    openConnection()
                } label: {
                    Image(systemName: "slider.horizontal.3")
                        .font(.body.weight(.medium))
                        .foregroundStyle(Palette.text)
                        .frame(width: 44, height: 44)
                        .background(Palette.surface.opacity(0.92), in: Circle())
                        .overlay(Circle().strokeBorder(Palette.borderStrong, lineWidth: 1))
                }
                .buttonStyle(.plain)
                .disabled(session.busy)
                .accessibilityLabel("连接设置")
                .accessibilityIdentifier("entry-settings")
            }

            VStack(alignment: .leading, spacing: VCSpace.space2) {
                Text("VortoOne")
                    .font(.system(.largeTitle, design: .rounded, weight: .bold))
                    .foregroundStyle(Palette.text)
                Text("随时随地，与你的常驻工作空间同行。")
                    .font(.headline)
                    .foregroundStyle(Palette.secondary)
                Text("在手机上与主助理续聊、用 Face ID 拍板关键操作，或作为团队成员扫码接收加密通知。")
                    .font(.footnote)
                    .foregroundStyle(Palette.muted)
                    .lineSpacing(4)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(VCSpace.space5)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background { PixelSkyBackdrop() }
        .clipShape(RoundedRectangle(cornerRadius: VCRadius.section, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: VCRadius.section, style: .continuous)
                .strokeBorder(Palette.borderStrong, lineWidth: 1)
        )
        .padding(.top, VCSpace.space3)
    }

    private var ownerEntryCard: some View {
        VStack(alignment: .leading, spacing: VCSpace.space4) {
            HStack(spacing: VCSpace.space2) {
                Image(systemName: "desktopcomputer")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Palette.accent)
                    .frame(width: 30, height: 30)
                    .background(Palette.accentSoft, in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                VStack(alignment: .leading, spacing: 2) {
                    Text("我是工作空间所有者")
                        .font(.headline)
                        .foregroundStyle(Palette.text)
                    Text("主助理对话 · 专员审批 · 加密推送")
                        .font(.caption)
                        .foregroundStyle(Palette.muted)
                }
                Spacer()
                if entry != nil {
                    Button("更改") {
                        VCHaptics.tap()
                        openConnection()
                    }
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Palette.accent)
                    .disabled(session.busy)
                }
            }

            if let entry {
                HStack(spacing: VCSpace.space2) {
                    Image(systemName: "lock.fill")
                        .font(.caption2)
                        .foregroundStyle(Palette.doneText)
                    Text(entry.displayAddress)
                        .font(.footnote.monospaced())
                        .foregroundStyle(Palette.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .textSelection(.enabled)
                        .accessibilityIdentifier("saved-entry")
                }
                .padding(.horizontal, VCSpace.space3)
                .padding(.vertical, VCSpace.space2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Palette.sunken, in: RoundedRectangle(cornerRadius: VCRadius.control - 2, style: .continuous))

                Button {
                    VCHaptics.tap()
                    session.login(entry)
                } label: {
                    HStack(spacing: VCSpace.space2) {
                        if session.busy {
                            ProgressView().tint(Palette.onInk)
                        } else {
                            Image(systemName: "person.crop.circle.badge.checkmark")
                        }
                        Text(session.busy ? session.phase.label : "登录并打开助手")
                    }
                }
                .buttonStyle(VCPrimaryButtonStyle(fullWidth: true))
                .disabled(session.busy)
                .accessibilityIdentifier("open-assistant")

                Text("通过系统安全认证窗口登录，新手机首次写入需在电脑端「设置 → 通知」确认核对码。")
                    .font(.caption)
                    .foregroundStyle(Palette.muted)
            } else {
                Text("填入你在电脑端 VortoOne「设置 → 通知 → 手机」里看到的入口地址，即可登录连接。")
                    .font(.subheadline)
                    .foregroundStyle(Palette.muted)
                    .lineSpacing(3)

                Button {
                    VCHaptics.tap()
                    openConnection()
                } label: {
                    Label("连接常驻助手", systemImage: "plus")
                }
                .buttonStyle(VCPrimaryButtonStyle(fullWidth: true))
                .accessibilityIdentifier("connect-assistant")
            }
        }
        .vcCard(padding: VCSpace.space5)
    }

    private var memberEntryCard: some View {
        VStack(alignment: .leading, spacing: VCSpace.space3) {
            HStack(spacing: VCSpace.space2) {
                Image(systemName: "qrcode.viewfinder")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Palette.text)
                    .frame(width: 30, height: 30)
                    .background(Palette.fill, in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                VStack(alignment: .leading, spacing: 2) {
                    Text(VCCopy.Member.entryTitle)
                        .font(.headline)
                        .foregroundStyle(Palette.text)
                    Text("接收你的任务结果、@提醒与私信推送")
                        .font(.caption)
                        .foregroundStyle(Palette.muted)
                }
                Spacer()
            }

            Text("无需在手机输入密码：打开电脑端「设置 → 通知 → 手机 → 添加手机」，扫描屏幕上的二维码即可配对。")
                .font(.footnote)
                .foregroundStyle(Palette.muted)
                .lineSpacing(3)

            Button {
                VCHaptics.tap()
                openMemberPairing()
            } label: {
                Label(VCCopy.Member.scanCta, systemImage: "qrcode.viewfinder")
            }
            .buttonStyle(VCSecondaryButtonStyle(fullWidth: true))
            .accessibilityIdentifier("member-scan-entry")
        }
        .vcCard(padding: VCSpace.space5)
    }

    private var trustPillars: some View {
        HStack(spacing: VCSpace.space2) {
            pillar("cpu", "安全芯片签名")
            pillar("faceid", "Face ID 确认")
            pillar("bell.badge.fill", "端到端加密推送")
        }
    }

    private func pillar(_ symbol: String, _ title: String) -> some View {
        VStack(spacing: 6) {
            Image(systemName: symbol)
                .font(.subheadline)
                .foregroundStyle(Palette.accent)
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(Palette.muted)
                .multilineTextAlignment(.center)
        }
        .padding(.vertical, VCSpace.space3)
        .padding(.horizontal, VCSpace.space2)
        .frame(maxWidth: .infinity)
        .background(Palette.surface, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous).strokeBorder(Palette.border))
    }

    private func noticeCard(_ message: String, identifier: String) -> some View {
        HStack(alignment: .top, spacing: VCSpace.space2) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.subheadline)
                .foregroundStyle(Palette.waitText)
                .padding(.top, 1)
            Text(message)
                .font(.footnote)
                .foregroundStyle(Palette.waitText)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier(identifier)
        }
        .padding(VCSpace.space3)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Palette.waitBg, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
    }
}
