import SwiftUI
import MobileCore

/// 远端撤销未确认时的重试图卡（对齐 Desktop 0.3.x 风格，保留全部 UI 测试标识）。
struct PendingLogoutView: View {
    let session: AssistantSession

    var body: some View {
        VStack(alignment: .leading, spacing: VCSpace.space3) {
            HStack(spacing: VCSpace.space2) {
                Image(systemName: "lock.rotation")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Palette.waitText)
                Text("远端退出待确认")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Palette.text)
            }
            Text("以下旧会话已从本机清除，但服务端撤销尚未确认，可点击重试。")
                .font(.footnote)
                .foregroundStyle(Palette.muted)
            ForEach(session.pendingLogouts) { item in
                VStack(alignment: .leading, spacing: VCSpace.space2) {
                    Text(item.name)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Palette.text)
                    Text(item.address)
                        .font(.caption.monospaced())
                        .foregroundStyle(Palette.muted)
                    Button("重试撤销远端授权") {
                        VCHaptics.tap()
                        session.retryLogout(item.id)
                    }
                    .buttonStyle(VCSecondaryButtonStyle(fullWidth: true))
                    .disabled(session.busy || session.isRevoking(item.id))
                    .accessibilityIdentifier("retry-native-logout")
                }
                .padding(VCSpace.space3)
                .background(Palette.sunken, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
            }
            Text("待撤销凭据仅暂存在本次运行内存中；关闭 App 后如仍未确认，可在电脑端设备列表撤销。")
                .font(.caption)
                .foregroundStyle(Palette.muted)
        }
        .vcCard()
    }
}
