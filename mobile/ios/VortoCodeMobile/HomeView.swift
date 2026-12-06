import SwiftUI

/// VortoOne iOS 2.0 根入口（ADR-036）：
/// - 已连接工作空间 -> 3-Tab 消息优先工作空间（V2RootShellView）
/// - 已登录瘦平台但尚未进入空间 -> 工作空间选择器（WorkspacePickerView）
/// - 未登录 -> 一屏式极简认证页（AuthFlowView）
struct HomeView: View {
    @StateObject private var store = WorkspaceStore()

    var body: some View {
        Group {
            if store.isSignedIn {
                V2RootShellView(store: store)
            } else if store.isPlatformSignedIn {
                WorkspacePickerView(store: store)
            } else {
                AuthFlowView(store: store)
            }
        }
        .preferredColorScheme(store.colorScheme)
        .onOpenURL { url in
            Task { await store.handleIncomingURL(url) }
        }
    }
}
