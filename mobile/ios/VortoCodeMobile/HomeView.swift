import SwiftUI
import MobileCore

/// 根路由：在「所有者工作空间」「成员收件箱（ADR-033）」与「欢迎页」之间切换。
/// 单设备同时只激活一种身份，避免两套会话/推送令牌串用。
struct HomeView: View {
    @AppStorage("vortoone.mobile.entry-origin") private var savedOrigin = ""
    @State private var route: SheetRoute?
    @State private var session = AssistantSession()
    @State private var member = MemberSession()
    @Environment(\.scenePhase) private var scenePhase

    private var entry: AssistantEntry? { try? EntryPolicy.parse(savedOrigin) }

    var body: some View {
        Group {
            if let entry, session.credential != nil {
                OwnerShellView(entry: entry, session: session)
            } else if member.credential != nil {
                MemberShellView(member: member)
            } else {
                WelcomeView(
                    entry: entry,
                    session: session,
                    member: member,
                    openConnection: {
                        session.stop()
                        route = .connection
                    },
                    openMemberPairing: {
                        route = .memberPairing
                    }
                )
            }
        }
        .tint(Palette.accent)
        .task(id: savedOrigin) {
            if let entry {
                session.restore(entry)
            } else {
                session.stop()
                session.credential = nil
                session.reading = MobileReadState()
            }
            if session.credential == nil {
                member.restore()
            }
        }
        .onChange(of: session.credential != nil) { _, ownerSignedIn in
            // 切换到所有者登录时清理成员会话（ADR-033：一台手机只保留一个身份）
            if ownerSignedIn && member.credential != nil {
                member.clearLocal()
            }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active {
                if let entry, session.credential != nil {
                    session.refresh(entry)
                } else if member.credential != nil {
                    Task { await member.refreshInbox() }
                }
            }
            if phase == .background {
                session.suspendReads()
            }
        }
        .sheet(item: $route) { active in
            switch active {
            case .connection:
                ConnectionSheet(savedOrigin: $savedOrigin)
            case .memberPairing:
                MemberPairingSheet(member: member) {
                    // 成员配对成功后若之前存过所有者登录，清理本地所有者会话
                    if let entry, session.credential != nil {
                        session.logout(entry)
                    }
                }
            }
        }
    }
}

private enum SheetRoute: String, Identifiable {
    case connection
    case memberPairing
    var id: String { rawValue }
}

#Preview { HomeView() }
