import MobileCore
import SwiftUI

/// ADR-036 一屏式极简登录（对齐 Desktop 0.3.x AuthPage）：
/// 彻底告别旧版「服务器 URL + 所有者/成员双大卡片」，以邮箱一步登录为主，底部保留「连接到自建服务器」高级逃生口。
struct AuthFlowView: View {
    @ObservedObject var store: WorkspaceStore

    private enum Step {
        case email
        case password
    }

    @State private var step: Step = .email
    @State private var email: String = ""
    @State private var password: String = ""
    @State private var showSelfHostSheet: Bool = false
    @State private var showInviteScanner: Bool = false
    @State private var platformNotice: String?

    @FocusState private var focusedField: Field?
    private enum Field { case email, password }

    var body: some View {
        ZStack {
            SkyHorizonBackdrop()

            VStack(spacing: 0) {
                Spacer(minLength: 36)

                // Brand & Calm Headline
                VStack(spacing: 14) {
                    SlimeAvatar(mood: store.isSigningIn ? .thinking : .idle, size: 64, framed: true)
                        .shadow(color: Color.black.opacity(0.06), radius: 14, y: 6)

                    VStack(spacing: 6) {
                        Text("VortoOne")
                            .font(.system(size: 28, weight: .bold, design: .rounded))
                            .foregroundStyle(Palette.ink)
                            .tracking(-0.4)

                        Text(step == .email ? "与你的团队和 AI 助理，随时保持同步" : "输入密码以进入你的工作空间")
                            .font(.system(size: 15))
                            .foregroundStyle(Palette.inkMuted)
                            .multilineTextAlignment(.center)
                    }
                }
                .padding(.bottom, 32)

                // Single Calm Column Form
                VStack(spacing: 14) {
                    if step == .email {
                        emailStepContent
                    } else {
                        passwordStepContent
                    }

                    if let notice = platformNotice {
                        HStack(alignment: .top, spacing: 8) {
                            Image(systemName: "info.circle.fill")
                                .font(.system(size: 13))
                                .foregroundStyle(Palette.accent)
                                .padding(.top, 2)
                            Text(notice)
                                .font(.system(size: 13))
                                .foregroundStyle(Palette.inkMuted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .fill(Palette.accentSoft)
                        )
                    }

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
                .frame(maxWidth: 360)
                .padding(.horizontal, 28)

                Spacer(minLength: 48)

                // Whisper-Quiet Self-Host / Advanced Escape Hatch
                VStack(spacing: 8) {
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
            SelfHostConnectSheet(store: store, initialEmail: email)
        }
        .sheet(isPresented: $showInviteScanner) {
            InviteScanSheet(store: store)
        }
    }

    // MARK: - Step 1: Email & Quick Entry

    private var emailStepContent: some View {
        VStack(spacing: 12) {
            TextField("输入你的工作邮箱", text: $email)
                .keyboardType(.emailAddress)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .textContentType(.emailAddress)
                .submitLabel(.continue)
                .focused($focusedField, equals: .email)
                .onSubmit { proceedFromEmail() }
                .font(.system(size: 16))
                .padding(.horizontal, 16)
                .frame(height: 50)
                .background(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .fill(Palette.surface)
                        .overlay(
                            RoundedRectangle(cornerRadius: 14, style: .continuous)
                                .strokeBorder(Palette.line, lineWidth: 1)
                        )
                )
                .accessibilityIdentifier("auth.emailField")

            Button {
                proceedFromEmail()
            } label: {
                HStack(spacing: 8) {
                    if store.isSigningIn {
                        ProgressView().tint(Palette.bg)
                    }
                    Text("继续")
                        .font(.system(size: 16, weight: .semibold))
                }
                .frame(maxWidth: .infinity)
                .frame(height: 50)
                .background(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .fill(canContinueEmail ? Palette.ink : Palette.ink.opacity(0.28))
                )
                .foregroundStyle(Palette.bg)
            }
            .disabled(!canContinueEmail || store.isSigningIn)
            .accessibilityIdentifier("auth.continueButton")

            HStack(spacing: 12) {
                Rectangle().fill(Palette.line).frame(height: 0.5)
                Text("或")
                    .font(.system(size: 12))
                    .foregroundStyle(Palette.inkMuted)
                Rectangle().fill(Palette.line).frame(height: 0.5)
            }
            .padding(.vertical, 6)

            HStack(spacing: 10) {
                Button {
                    platformNotice = nil
                    Task { _ = await store.signInWithPlatformOAuth() }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "person.badge.key.fill")
                            .font(.system(size: 14, weight: .semibold))
                        Text("VortoOne 账号")
                            .font(.system(size: 14, weight: .medium))
                    }
                    .frame(maxWidth: .infinity)
                    .frame(height: 44)
                    .background(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .fill(Palette.surface)
                            .overlay(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .strokeBorder(Palette.line, lineWidth: 1)
                            )
                    )
                    .foregroundStyle(Palette.ink)
                }
                .disabled(store.isSigningIn)
                .accessibilityIdentifier("auth.platformOAuthButton")

                Button {
                    store.authError = nil
                    showInviteScanner = true
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "qrcode.viewfinder")
                            .font(.system(size: 15, weight: .medium))
                        Text("扫码加入")
                            .font(.system(size: 14, weight: .medium))
                    }
                    .frame(maxWidth: .infinity)
                    .frame(height: 44)
                    .background(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .fill(Palette.surface)
                            .overlay(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .strokeBorder(Palette.line, lineWidth: 1)
                            )
                    )
                    .foregroundStyle(Palette.ink)
                }
                .accessibilityIdentifier("auth.scanInviteButton")
            }
        }
    }

    // MARK: - Step 2: Password

    private var passwordStepContent: some View {
        VStack(spacing: 12) {
            HStack {
                Text(email.trimmingCharacters(in: .whitespacesAndNewlines))
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(Palette.ink)
                    .lineLimit(1)
                Spacer()
                Button("更改") {
                    withAnimation(.easeInOut(duration: 0.2)) {
                        step = .email
                        password = ""
                        store.authError = nil
                    }
                }
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(Palette.accent)
            }
            .padding(.horizontal, 14)
            .frame(height: 42)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Palette.surfaceMuted)
            )

            SecureField("输入密码", text: $password)
                .textContentType(.password)
                .submitLabel(.go)
                .focused($focusedField, equals: .password)
                .onSubmit { submitPrimarySignIn() }
                .font(.system(size: 16))
                .padding(.horizontal, 16)
                .frame(height: 50)
                .background(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .fill(Palette.surface)
                        .overlay(
                            RoundedRectangle(cornerRadius: 14, style: .continuous)
                                .strokeBorder(Palette.line, lineWidth: 1)
                        )
                )
                .accessibilityIdentifier("auth.passwordField")

            Button {
                submitPrimarySignIn()
            } label: {
                HStack(spacing: 8) {
                    if store.isSigningIn {
                        ProgressView().tint(Palette.bg)
                    }
                    Text("登录并进入空间")
                        .font(.system(size: 16, weight: .semibold))
                }
                .frame(maxWidth: .infinity)
                .frame(height: 50)
                .background(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .fill(!password.isEmpty ? Palette.ink : Palette.ink.opacity(0.28))
                )
                .foregroundStyle(Palette.bg)
            }
            .disabled(password.isEmpty || store.isSigningIn)
            .accessibilityIdentifier("auth.signInSubmitButton")
        }
    }

    private var canContinueEmail: Bool {
        let trimmed = email.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.contains("@") && trimmed.contains(".") && trimmed.count >= 5
    }

    private func proceedFromEmail() {
        guard canContinueEmail else { return }
        store.authError = nil
        platformNotice = nil
        withAnimation(.easeInOut(duration: 0.2)) {
            step = .password
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
            focusedField = .password
        }
    }

    private func submitPrimarySignIn() {
        guard !password.isEmpty else { return }
        let targetOrigin = store.workspaces.first?.origin ?? WorkspaceVault.platformOrigin
        Task {
            let ok = await store.signInWithEmail(origin: targetOrigin, email: email, password: password)
            if !ok, targetOrigin == WorkspaceVault.platformOrigin {
                platformNotice = "如果你的空间部署在自建服务器或内网地址，请点击底部「连接到自建服务器」填写空间地址。"
            }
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
            Task {
                if await store.redeemPlatformInviteCode(trimmed) {
                    dismiss()
                }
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
