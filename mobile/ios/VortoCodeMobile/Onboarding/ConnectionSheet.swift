import SwiftUI
import UIKit
import MobileCore

/// 助手入口地址设置（现代化主题卡片，替代原生 Form；保留全部 EntryUITests 标识）。
struct ConnectionSheet: View {
    @Binding var savedOrigin: String
    @Environment(\.dismiss) private var dismiss
    @State private var address = ""
    @State private var error: String?
    @State private var confirmForget = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: VCSpace.space5) {
                    VStack(alignment: .leading, spacing: VCSpace.space3) {
                        HStack(spacing: VCSpace.space2) {
                            Image(systemName: "link.circle.fill")
                                .font(.title3)
                                .foregroundStyle(Palette.accent)
                            Text("常驻助手入口")
                                .font(.headline)
                                .foregroundStyle(Palette.text)
                        }

                        Text("在电脑端 VortoOne 打开「设置 → 通知 → 手机」，复制手机入口地址粘贴到下方。这里只保存地址，不填写密码或管理员令牌。")
                            .font(.subheadline)
                            .foregroundStyle(Palette.muted)
                            .lineSpacing(3)

                        HStack(spacing: VCSpace.space2) {
                            TextField("https://assistant.example.com", text: $address)
                                .textContentType(.URL)
                                .keyboardType(.URL)
                                .textInputAutocapitalization(.never)
                                .autocorrectionDisabled()
                                .font(.body)
                                .foregroundStyle(Palette.text)
                                .accessibilityLabel("助手入口地址")
                                .accessibilityIdentifier("entry-address")
                                .onChange(of: address) { _, _ in error = nil }

                            Button {
                                address = ""
                                error = nil
                            } label: {
                                Image(systemName: "xmark.circle.fill")
                                    .foregroundStyle(Palette.faint)
                                    .frame(width: 44, height: 44)
                            }
                            .buttonStyle(.plain)
                            .disabled(address.isEmpty)
                            .opacity(address.isEmpty ? 0.35 : 1)
                            .accessibilityLabel("清除地址")
                            .accessibilityIdentifier("clear-entry-address")
                        }
                        .padding(.leading, VCSpace.space3)
                        .padding(.trailing, VCSpace.space1)
                        .background(Palette.sunken, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous)
                                .strokeBorder(error == nil ? Palette.border : Palette.dangerText, lineWidth: 1)
                        )

                        if let error {
                            HStack(alignment: .top, spacing: VCSpace.space2) {
                                Image(systemName: "exclamationmark.circle.fill").font(.caption)
                                Text(error).font(.footnote)
                            }
                            .foregroundStyle(Palette.dangerText)
                            .accessibilityIdentifier("entry-error")
                        }

                        HStack(spacing: VCSpace.space2) {
                            Button {
                                if let pasted = UIPasteboard.general.string {
                                    address = pasted.trimmingCharacters(in: .whitespacesAndNewlines)
                                    error = nil
                                    VCHaptics.tap()
                                }
                            } label: {
                                Label("粘贴", systemImage: "doc.on.clipboard")
                            }
                            .buttonStyle(VCSecondaryButtonStyle())

                            Button("保存入口") { save() }
                                .buttonStyle(VCPrimaryButtonStyle(fullWidth: true))
                                .accessibilityIdentifier("save-entry")
                        }
                    }
                    .vcCard()

                    VStack(alignment: .leading, spacing: VCSpace.space3) {
                        Label("安全与会话边界", systemImage: "lock.shield.fill")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Palette.text)
                        infoRow("person.crop.circle", "账号在系统认证窗口完成登录，本机不采集密码。")
                        infoRow("cpu", "命令执行、代码修改与后台定时仍在你的常驻电脑上运行。")
                        infoRow("key.fill", "会话与签名钥匙仅存于本机钥匙串和安全芯片。")
                    }
                    .vcCard()

                    #if DEBUG && targetEnvironment(simulator)
                    HStack(spacing: VCSpace.space2) {
                        Image(systemName: "hammer.fill").foregroundStyle(Palette.muted)
                        Text("开发模拟器允许 HTTP 回环验收；正式构建与真机始终要求 HTTPS。")
                            .font(.caption)
                            .foregroundStyle(Palette.muted)
                    }
                    .padding(.horizontal, VCSpace.space1)
                    #endif

                    if !savedOrigin.isEmpty {
                        VStack(alignment: .leading, spacing: VCSpace.space2) {
                            Button("忘记这台助手", role: .destructive) { confirmForget = true }
                                .buttonStyle(VCSecondaryButtonStyle(danger: true, fullWidth: true))
                                .accessibilityIdentifier("forget-entry")
                            Text("只删除本 App 保存的入口地址，不影响服务端或电脑登录。")
                                .font(.caption)
                                .foregroundStyle(Palette.muted)
                                .padding(.horizontal, VCSpace.space1)
                        }
                    }
                }
                .padding(VCSpace.space5)
            }
            .background(Palette.bg)
            .navigationTitle("连接设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("完成") { dismiss() }
                }
            }
            .onAppear { address = savedOrigin }
            .confirmationDialog("忘记此入口？", isPresented: $confirmForget, titleVisibility: .visible) {
                Button("忘记入口", role: .destructive) {
                    savedOrigin = ""
                    dismiss()
                }
            } message: {
                Text("只清除本机保存的地址，不修改服务器配置。")
            }
        }
    }

    private func infoRow(_ symbol: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: VCSpace.space2 + 2) {
            Image(systemName: symbol)
                .font(.footnote)
                .foregroundStyle(Palette.accent)
                .frame(width: 18)
                .padding(.top, 2)
            Text(text)
                .font(.footnote)
                .foregroundStyle(Palette.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func save() {
        do {
            let entry = try EntryPolicy.parse(address)
            savedOrigin = entry.displayAddress
            VCHaptics.confirm()
            dismiss()
        } catch {
            self.error = error.localizedDescription
            VCHaptics.warning()
        }
    }
}
