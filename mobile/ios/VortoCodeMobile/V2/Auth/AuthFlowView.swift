import MobileCore
import SwiftUI

/// ADR-036 统一极简登录页：
/// - 主路径唯一清晰：「登录 VortoOne 账号」（统一 OAuth2 + PKCE，所有者与团队成员共用，登录后自动发现全部工作空间）
/// - 次路径：「扫码或输入邀请码加入」（支持团队邀请码自动引导登录入队，或桌面端一次性配对码直连）
/// - 底部低调逃生口：「连接到自建服务器 ›」（供内网 / Tailscale / 纯自托管用户使用邮箱密码或一次性码直连）
struct AuthFlowView: View {
    @ObservedObject var store: WorkspaceStore

    @State private var showSelfHostSheet: Bool = false
    @State private var showInviteScanner: Bool = false
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        ZStack {
            SkyHorizonBackdrop()

            VStack(spacing: 0) {
                Spacer(minLength: 48)

                // Hero: Authentic Floating Voxel Slime + Official Pixel Wordmark
                VStack(spacing: 18) {
                    ZStack {
                        // Subtle warm ground glow beneath the floating coral slime
                        Ellipse()
                            .fill(Palette.slimeCoral.opacity(scheme == .dark ? 0.16 : 0.14))
                            .frame(width: 72, height: 14)
                            .blur(radius: 8)
                            .offset(y: 40)

                        SlimeAvatar(
                            mood: store.isSigningIn ? .thinking : .idle,
                            color: .sky,
                            size: 86,
                            framed: false,
                            showPresence: false
                        )
                    }

                    VStack(spacing: 10) {
                        VortoOneWordmark(height: 26)

                        Text("与你的团队和 AI 助理，随时保持同步")
                            .font(.system(size: 15))
                            .foregroundStyle(Palette.inkMuted)
                            .multilineTextAlignment(.center)
                    }
                }
                .padding(.bottom, 40)

                // Unified Calm Action Stack
                VStack(spacing: 12) {
                    if let pendingCode = store.pendingInviteCode, !pendingCode.isEmpty {
                        HStack(spacing: 8) {
                            Image(systemName: "ticket.fill")
                                .font(.system(size: 13))
                                .foregroundStyle(Palette.accent)
                            Text("已识别邀请码，登录 VortoOne 账号后将自动加入团队")
                                .font(.system(size: 13))
                                .foregroundStyle(Palette.ink)
                                .fixedSize(horizontal: false, vertical: true)
                            Spacer(minLength: 0)
                            Button {
                                store.pendingInviteCode = nil
                            } label: {
                                Image(systemName: "xmark.circle.fill")
                                    .font(.system(size: 14))
                                    .foregroundStyle(Palette.inkMuted)
                            }
                            .buttonStyle(.plain)
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 10)
                        .background(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .fill(Palette.accentSoft)
                        )
                    }

                    Button {
                        store.authError = nil
                        Task { _ = await store.signInWithPlatformOAuth() }
                    } label: {
                        HStack(spacing: 8) {
                            if store.isSigningIn {
                                ProgressView().tint(Palette.bg)
                            } else {
                                Image(systemName: "person.badge.key.fill")
                                    .font(.system(size: 15, weight: .semibold))
                            }
                            Text(store.pendingInviteCode == nil ? "登录 VortoOne 账号" : "登录并加入团队")
                                .font(.system(size: 16, weight: .semibold))
                        }
                        .frame(maxWidth: .infinity)
                        .frame(height: 52)
                        .background(
                            RoundedRectangle(cornerRadius: 15, style: .continuous)
                                .fill(Palette.ink)
                        )
                        .foregroundStyle(Palette.bg)
                    }
                    .buttonStyle(.plain)
                    .disabled(store.isSigningIn)
                    .accessibilityIdentifier("auth.platformOAuthButton")

                    Button {
                        store.authError = nil
                        showInviteScanner = true
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "qrcode.viewfinder")
                                .font(.system(size: 15, weight: .medium))
                            Text("扫码或输入邀请码加入")
                                .font(.system(size: 15, weight: .medium))
                        }
                        .frame(maxWidth: .infinity)
                        .frame(height: 48)
                        .background(
                            RoundedRectangle(cornerRadius: 15, style: .continuous)
                                .fill(Palette.surface)
                                .overlay(
                                    RoundedRectangle(cornerRadius: 15, style: .continuous)
                                        .strokeBorder(Palette.line, lineWidth: 1)
                                )
                        )
                        .foregroundStyle(Palette.ink)
                    }
                    .buttonStyle(.plain)
                    .disabled(store.isSigningIn)
                    .accessibilityIdentifier("auth.scanInviteButton")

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
                }
                .frame(maxWidth: 348)
                .padding(.horizontal, 28)

                Spacer(minLength: 64)

                // Whisper-Quiet Self-Host Escape Hatch
                VStack(spacing: 8) {
                    Button {
                        store.authError = nil
                        showSelfHostSheet = true
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "server.rack")
                                .font(.system(size: 12, weight: .medium))
                            Text("连接到自建服务器")
                                .font(.system(size: 13, weight: .medium))
                            Image(systemName: "chevron.right")
                                .font(.system(size: 10, weight: .semibold))
                        }
                        .foregroundStyle(Palette.inkMuted)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 8)
                    }
                    .accessibilityIdentifier("auth.selfHostButton")

                    Text("数据留在你的工作空间，平台仅提供登录与路由")
                        .font(.system(size: 11))
                        .foregroundStyle(Palette.inkMuted.opacity(0.75))
                }
                .padding(.bottom, 22)
            }
        }
        .sheet(isPresented: $showSelfHostSheet) {
            SelfHostConnectSheet(store: store)
        }
        .sheet(isPresented: $showInviteScanner) {
            InviteScanSheet(store: store)
        }
    }
}

// MARK: - Advanced Self-Hosted Server Sheet

struct SelfHostConnectSheet: View {
    @ObservedObject var store: WorkspaceStore
    @Environment(\.dismiss) private var dismiss

    @State private var serverOrigin: String
    @State private var email: String
    @State private var password: String = ""
    @State private var useOneTimeCode: Bool = false
    @State private var oneTimeCode: String = ""

    init(store: WorkspaceStore, initialEmail: String = "") {
        self.store = store
        self._serverOrigin = State(initialValue: store.workspaces.first?.origin ?? "https://")
        self._email = State(initialValue: initialEmail)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("https://home.example.com", text: $serverOrigin)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .accessibilityIdentifier("selfhost.originField")
                } header: {
                    Text("空间服务器地址")
                } footer: {
                    Text("适用于自托管常驻主机、Tailscale 专用网络地址或局域网开发测试服务。")
                }

                Section {
                    Picker("登录方式", selection: $useOneTimeCode) {
                        Text("邮箱密码").tag(false)
                        Text("桌面一次性登录码").tag(true)
                    }
                    .pickerStyle(.segmented)

                    if !useOneTimeCode {
                        TextField("邮箱", text: $email)
                            .keyboardType(.emailAddress)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            .accessibilityIdentifier("selfhost.emailField")
                        SecureField("密码", text: $password)
                            .accessibilityIdentifier("selfhost.passwordField")
                    } else {
                        TextField("粘贴桌面端生成的一次性登录码", text: $oneTimeCode)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            .accessibilityIdentifier("selfhost.tokenField")
                    }
                } header: {
                    Text("账号凭据")
                }

                if let err = store.authError, !err.isEmpty {
                    Section {
                        Text(err)
                            .font(.footnote)
                            .foregroundStyle(Palette.dangerText)
                    }
                }

                Section {
                    Button {
                        Task {
                            let ok: Bool
                            if useOneTimeCode {
                                ok = await store.signInWithOneTimeToken(origin: serverOrigin, token: oneTimeCode)
                            } else {
                                ok = await store.signInWithEmail(origin: serverOrigin, email: email, password: password)
                            }
                            if ok { dismiss() }
                        }
                    } label: {
                        HStack {
                            Spacer()
                            if store.isSigningIn {
                                ProgressView()
                            } else {
                                Text("连接并进入空间")
                                    .fontWeight(.semibold)
                            }
                            Spacer()
                        }
                    }
                    .disabled(store.isSigningIn || !canSubmit)
                    .accessibilityIdentifier("selfhost.connectButton")
                }
            }
            .navigationTitle("连接到自建服务器")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
            }
        }
    }

    private var canSubmit: Bool {
        let originOk = serverOrigin.trimmingCharacters(in: .whitespacesAndNewlines).count > 8
        if useOneTimeCode {
            return originOk && !oneTimeCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
        return originOk && email.contains("@") && !password.isEmpty
    }
}

// MARK: - Invite QR / Link Scanner Sheet

struct InviteScanSheet: View {
    @ObservedObject var store: WorkspaceStore
    @Environment(\.dismiss) private var dismiss

    @State private var manualLink: String = ""
    @State private var errorMessage: String?

    var body: some View {
        NavigationStack {
            VStack(spacing: 16) {
                QRScannerView(
                    onFound: { payload in
                        handlePayload(payload)
                    },
                    onUnavailable: { _ in }
                )
                .frame(height: 250)
                .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
                .padding(.horizontal, 16)
                .padding(.top, 8)

                VStack(alignment: .leading, spacing: 10) {
                    Text("或粘贴团队邀请码（inv_...）、邀请链接或登录二维码")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(Palette.inkMuted)

                    TextField("inv_... / 邀请链接 / JSON", text: $manualLink)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .padding(12)
                        .background(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .fill(Palette.surface)
                                .overlay(
                                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                                        .strokeBorder(Palette.line, lineWidth: 1)
                                )
                        )

                    if let err = errorMessage ?? store.authError {
                        Text(err)
                            .font(.footnote)
                            .foregroundStyle(Palette.dangerText)
                    }

                    Button {
                        handlePayload(manualLink)
                    } label: {
                        Text("确认加入空间")
                            .font(.system(size: 15, weight: .semibold))
                            .frame(maxWidth: .infinity)
                            .frame(height: 46)
                            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Palette.ink))
                            .foregroundStyle(Palette.bg)
                    }
                    .disabled(manualLink.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || store.isSigningIn)
                }
                .padding(.horizontal, 16)

                Spacer()
            }
            .background(Palette.bg.ignoresSafeArea())
            .navigationTitle("扫码加入空间")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
            }
        }
    }

    private func handlePayload(_ raw: String) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        errorMessage = nil

        // 1. Thin Platform 统一邀请码（inv_... / https://.../join/inv_... / vortocode-mobile-auth://join?code=inv_...）
        if store.extractPlatformInviteCode(from: trimmed) != nil {
            dismiss()
            Task {
                _ = await store.redeemPlatformInviteCode(trimmed)
            }
            return
        }

        // 2. JSON payload: {"origin":"https://...","assertion":"..."} or {"origin":"...","token":"..."}
        if let data = trimmed.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let origin = obj["origin"] as? String {
            if let assertion = obj["assertion"] as? String {
                Task {
                    if await store.signInWithPlatformAssertion(origin: origin, assertion: assertion) {
                        dismiss()
                    }
                }
                return
            }
            if let token = obj["token"] as? String {
                Task {
                    if await store.signInWithOneTimeToken(origin: origin, token: token) {
                        dismiss()
                    }
                }
                return
            }
        }
        errorMessage = "未识别的二维码内容，请扫描或粘贴团队邀请码（inv_...）或桌面端登录二维码。"
    }
}
