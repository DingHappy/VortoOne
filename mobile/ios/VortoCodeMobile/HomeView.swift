import SwiftUI

/// VortoOne iOS 2.0 根入口（ADR-036）：
/// 未登录显示一屏式极简认证页（AuthFlowView），登录后直接进入全员统一的 3-Tab 消息优先工作空间（V2RootShellView）。
struct HomeView: View {
    @StateObject private var store = WorkspaceStore()

    var body: some View {
        Group {
            if store.isSignedIn {
                V2RootShellView(store: store)
            } else {
                AuthFlowView(store: store)
            }
        }
        .preferredColorScheme(store.colorScheme)
    }
}
