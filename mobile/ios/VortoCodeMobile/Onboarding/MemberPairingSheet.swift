import SwiftUI
import UIKit
import MobileCore

/// 成员扫码配对全流程（ADR-033）：扫码或粘贴二维码 → 确认设备名 → 展示核对码并轮询电脑端批准 → 自动进入收件箱。
struct MemberPairingSheet: View {
    @Bindable var member: MemberSession
    let onPaired: () -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var manualMode = false
    @State private var manualText = ""
    @State private var cameraNotice = ""
    @State private var parsedQR: MemberPairingQR?
    @State private var deviceName = UIDevice.current.name
    @State private var localError = ""

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: VCSpace.space5) {
                    if let receipt = member.pairingReceipt {
                        waitingApprovalCard(receipt)
                    } else if let qr = parsedQR {
                        confirmDeviceCard(qr)
                    } else {
                        scanOrPasteSection
                    }
                }
                .padding(VCSpace.space5)
            }
            .background(Palette.bg)
            .navigationTitle("成员扫码连接")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") {
                        Task { await member.cancelPairing() }
                        dismiss()
                    }
                }
            }
            .onChange(of: member.credential != nil) { _, signedIn in
                if signedIn {
                    onPaired()
                    dismiss()
                }
            }
        }
    }

    private var scanOrPasteSection: some View {
        VStack(alignment: .leading, spacing: VCSpace.space4) {
            VStack(alignment: .leading, spacing: VCSpace.space2) {
                Text("扫描电脑上的配对二维码")
                    .font(.title3.weight(.bold))
                    .foregroundStyle(Palette.text)
                Text("在电脑端 VortoOne 打开「设置 → 通知 → 手机 → 添加手机」，对准屏幕上的二维码。")
                    .font(.subheadline)
                    .foregroundStyle(Palette.muted)
                    .lineSpacing(3)
            }

            if !manualMode {
                ZStack {
                    QRScannerView(
                        onFound: { handleRawQR($0) },
                        onUnavailable: { message in
                            cameraNotice = message
                            manualMode = true
                        }
                    )
                    .frame(height: 280)
                    .clipShape(RoundedRectangle(cornerRadius: VCRadius.section, style: .continuous))

                    RoundedRectangle(cornerRadius: VCRadius.card, style: .continuous)
                        .stroke(Color.white.opacity(0.85), style: StrokeStyle(lineWidth: 2.5, dash: [24, 14]))
                        .frame(width: 196, height: 196)
                }
                .overlay(
                    RoundedRectangle(cornerRadius: VCRadius.section, style: .continuous)
                        .strokeBorder(Palette.borderStrong, lineWidth: 1)
                )
            }

            if !cameraNotice.isEmpty {
                HStack(spacing: VCSpace.space2) {
                    Image(systemName: "info.circle.fill").foregroundStyle(Palette.accent)
                    Text(cameraNotice).font(.footnote).foregroundStyle(Palette.secondary)
                }
                .vcCard(padding: VCSpace.space3)
            }

            if manualMode {
                VStack(alignment: .leading, spacing: VCSpace.space3) {
                    Text("配对二维码内容")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Palette.text)
                    TextField(#"{"v":1,"origin":"https://...","member":"...","window":"..."}"#, text: $manualText, axis: .vertical)
                        .lineLimit(3...6)
                        .font(.system(.footnote, design: .monospaced))
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .padding(VCSpace.space3)
                        .background(Palette.sunken, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous).strokeBorder(Palette.border))
                        .accessibilityIdentifier("member-qr-input")

                    HStack(spacing: VCSpace.space2) {
                        Button {
                            if let clip = UIPasteboard.general.string { manualText = clip }
                        } label: {
                            Label("粘贴", systemImage: "doc.on.clipboard")
                        }
                        .buttonStyle(VCSecondaryButtonStyle())

                        Button("解析二维码") {
                            handleRawQR(manualText)
                        }
                        .buttonStyle(VCPrimaryButtonStyle(fullWidth: true))
                        .disabled(manualText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        .accessibilityIdentifier("member-qr-parse")
                    }
                }
                .vcCard()
            }

            if !localError.isEmpty {
                Text(localError)
                    .font(.footnote)
                    .foregroundStyle(Palette.dangerText)
                    .padding(.horizontal, VCSpace.space1)
            }

            Button {
                manualMode.toggle()
                localError = ""
            } label: {
                Label(manualMode ? "切换回相机扫码" : "改用手动粘贴配对码",
                      systemImage: manualMode ? "qrcode.viewfinder" : "keyboard")
                    .font(.subheadline.weight(.medium))
            }
            .buttonStyle(VCSecondaryButtonStyle(fullWidth: true))
        }
    }

    private func confirmDeviceCard(_ qr: MemberPairingQR) -> some View {
        VStack(alignment: .leading, spacing: VCSpace.space4) {
            HStack(spacing: VCSpace.space3) {
                SlimeAvatar(mood: .idle, size: 46)
                VStack(alignment: .leading, spacing: 2) {
                    Text("确认连接这台工作空间")
                        .font(.headline)
                        .foregroundStyle(Palette.text)
                    Text(qr.entry.displayAddress)
                        .font(.footnote)
                        .foregroundStyle(Palette.muted)
                        .lineLimit(1)
                }
            }

            VStack(alignment: .leading, spacing: VCSpace.space2) {
                Text("给这台手机起个名字")
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(Palette.secondary)
                TextField("我的 iPhone", text: $deviceName)
                    .padding(VCSpace.space3)
                    .background(Palette.sunken, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous).strokeBorder(Palette.border))
                Text("该名字会显示在你和管理员的设备列表里。成员手机仅接收加密推送与你的收件箱，不在手机上输入密码。")
                    .font(.caption)
                    .foregroundStyle(Palette.muted)
            }

            if !member.pairingError.isEmpty {
                Text(member.pairingError)
                    .font(.footnote)
                    .foregroundStyle(Palette.dangerText)
            }

            HStack(spacing: VCSpace.space3) {
                Button("重新扫码") {
                    parsedQR = nil
                    member.pairingError = ""
                }
                .buttonStyle(VCSecondaryButtonStyle())

                Button {
                    Task { await member.startPairing(qr: qr, deviceName: deviceName) }
                } label: {
                    if member.pairingBusy {
                        ProgressView().tint(Palette.onInk)
                    } else {
                        Text("发起配对")
                    }
                }
                .buttonStyle(VCPrimaryButtonStyle(fullWidth: true))
                .disabled(member.pairingBusy)
            }
        }
        .vcCard()
    }

    private func waitingApprovalCard(_ receipt: MemberPairingReceipt) -> some View {
        VStack(spacing: VCSpace.space5) {
            SlimeAvatar(mood: .waiting, size: 64)
            VStack(spacing: VCSpace.space2) {
                Text("请在电脑端核对并批准")
                    .font(.title3.weight(.bold))
                    .foregroundStyle(Palette.text)
                Text("确认电脑上显示的设备名与下方核对码完全一致后，点击「批准」。")
                    .font(.subheadline)
                    .foregroundStyle(Palette.muted)
                    .multilineTextAlignment(.center)
            }

            VStack(spacing: VCSpace.space2) {
                Text("核对码")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Palette.muted)
                Text(receipt.code)
                    .font(.system(size: 32, weight: .bold, design: .monospaced))
                    .tracking(2)
                    .foregroundStyle(Palette.text)
                    .textSelection(.enabled)
                Text("设备：\(receipt.name)")
                    .font(.footnote)
                    .foregroundStyle(Palette.secondary)
            }
            .padding(.vertical, VCSpace.space5)
            .frame(maxWidth: .infinity)
            .background(Palette.sidebar, in: RoundedRectangle(cornerRadius: VCRadius.card, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: VCRadius.card, style: .continuous).strokeBorder(Palette.borderStrong))

            if !member.pairingError.isEmpty {
                Text(member.pairingError)
                    .font(.footnote)
                    .foregroundStyle(Palette.dangerText)
                    .multilineTextAlignment(.center)
            } else {
                HStack(spacing: VCSpace.space2) {
                    ProgressView().controlSize(.small)
                    Text("等待电脑端确认…")
                        .font(.footnote)
                        .foregroundStyle(Palette.muted)
                }
            }

            Button("取消配对", role: .destructive) {
                Task {
                    await member.cancelPairing()
                    parsedQR = nil
                }
            }
            .buttonStyle(VCSecondaryButtonStyle(danger: true, fullWidth: true))
        }
        .vcCard(padding: VCSpace.space5)
    }

    private func handleRawQR(_ raw: String) {
        do {
            parsedQR = try MemberPairingQR.parse(raw, allowLoopback: EntryPolicy.allowsLoopback)
            localError = ""
            VCHaptics.confirm()
        } catch {
            localError = (error as? LocalizedError)?.errorDescription ?? MemberAPIError.invalidQR.localizedDescription
            VCHaptics.warning()
        }
    }
}
