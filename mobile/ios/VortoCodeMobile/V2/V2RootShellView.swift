import MobileCore
import SwiftUI

/// ADR-036 全员统一的 3-Tab 原生壳（消息 · 动态 · 我的），兼容 iOS 27 Liquid Glass 悬浮底栏。
struct V2RootShellView: View {
    @ObservedObject var store: WorkspaceStore

    var body: some View {
        TabView(selection: $store.selectedTab) {
            MessagesTabView(store: store)
                .tabItem {
                    Label(MobileV2Tab.messages.title, systemImage: MobileV2Tab.messages.iconName)
                }
                .badge(store.totalUnreadMessages > 0 ? store.totalUnreadMessages : 0)
                .tag(MobileV2Tab.messages)

            ActivityTabView(store: store)
                .tabItem {
                    Label(MobileV2Tab.activity.title, systemImage: MobileV2Tab.activity.iconName)
                }
                .badge(store.activityBadgeCount > 0 ? store.activityBadgeCount : 0)
                .tag(MobileV2Tab.activity)

            MeTabView(store: store)
                .tabItem {
                    Label(MobileV2Tab.me.title, systemImage: MobileV2Tab.me.iconName)
                }
                .tag(MobileV2Tab.me)
        }
        .tint(Palette.accent)
        .overlay(alignment: .top) {
            if let err = store.bannerError, !err.isEmpty {
                HStack(spacing: 8) {
                    Image(systemName: "wifi.exclamationmark")
                        .font(.system(size: 13, weight: .semibold))
                    Text(err)
                        .font(.system(size: 13, weight: .medium))
                        .lineLimit(2)
                    Spacer(minLength: 4)
                    Button {
                        store.bannerError = nil
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 11, weight: .bold))
                    }
                }
                .foregroundStyle(.white)
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .background(
                    Capsule(style: .continuous)
                        .fill(Palette.dangerText.opacity(0.94))
                )
                .shadow(color: .black.opacity(0.14), radius: 10, y: 4)
                .padding(.horizontal, 16)
                .padding(.top, 8)
                .transition(.move(edge: .top).combined(with: .opacity))
            }
        }
        .animation(.spring(response: 0.3, dampingFraction: 0.85), value: store.bannerError)
        .sheet(item: $store.activeDocumentRequest) { req in
            DeliverableReaderView(store: store, request: req)
        }
    }
}
