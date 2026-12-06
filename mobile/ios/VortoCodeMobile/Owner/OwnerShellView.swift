import SwiftUI
import MobileCore

/// 所有者工作空间主外壳：清爽的三栏原生 Tab（对话 · 审批 · 我的），彻底替代旧版空抽屉和五段助理详情弹窗。
struct OwnerShellView: View {
    let entry: AssistantEntry
    let session: AssistantSession
    @State private var owner = OwnerSession()
    @State private var selectedTab: OwnerTab = .chat
    @State private var scrollToCardId: String?
    @Environment(\.scenePhase) private var scenePhase

    private var assistantName: String {
        session.reading.profile.data?.name ?? session.credential?.name ?? "VortoOne 助理"
    }

    private var waiting: [WaitingItem] {
        WaitingItem.collect(cards: owner.turn?.pendingCards ?? [], staff: owner.staffActions)
    }

    private var waitingUncertain: Bool {
        owner.canWrite && (!owner.staffActionsError.isEmpty || !owner.staffActionsComplete)
    }

    private var statusLine: AssistantStatusLine {
        .make(
            contactProblem: session.contact.isProblem,
            canWrite: owner.canWrite,
            turnRunning: !(owner.turn?.isFinished ?? true),
            waiting: waiting.count,
            waitingUncertain: waitingUncertain
        )
    }

    private var slimeMood: SlimeMood {
        .resolve(
            contactProblem: session.contact.isProblem,
            canWrite: owner.canWrite,
            turnRunning: !(owner.turn?.isFinished ?? true),
            hasPartial: !(owner.turn?.partial?.isEmpty ?? true),
            waitingCount: waiting.count
        )
    }

    var body: some View {
        TabView(selection: $selectedTab) {
            ChatScreen(
                entry: entry,
                session: session,
                owner: owner,
                assistantName: assistantName,
                statusLine: statusLine,
                slimeMood: slimeMood,
                waiting: waiting,
                waitingUncertain: waitingUncertain,
                scrollToCardId: $scrollToCardId,
                openApprovals: { selectedTab = .approvals },
                openMe: { selectedTab = .me }
            )
            .tabItem {
                Label(VCCopy.Nav.chat, systemImage: "bubble.left.and.bubble.right.fill")
            }
            .tag(OwnerTab.chat)

            ApprovalsScreen(
                entry: entry,
                session: session,
                owner: owner,
                waitingUncertain: waitingUncertain,
                openChatCard: { cardId in
                    scrollToCardId = cardId
                    selectedTab = .chat
                }
            )
            .tabItem {
                Label(VCCopy.Nav.approvals, systemImage: "checkmark.shield.fill")
            }
            .badge(waiting.count)
            .tag(OwnerTab.approvals)

            OwnerSettingsScreen(
                entry: entry,
                session: session,
                owner: owner,
                assistantName: assistantName,
                statusLine: statusLine,
                slimeMood: slimeMood
            )
            .tabItem {
                Label(VCCopy.Nav.me, systemImage: "person.crop.circle")
            }
            .tag(OwnerTab.me)
        }
        .tint(Palette.accent)
        .task(id: session.credential.map { OwnerChatVault.key(entry, $0) }) {
            owner.resetTimeline(entry, session.credential)
            owner.sessionExpired = { [session, entry] in session.refresh(entry) }
            if let credential = session.credential {
                await owner.load(entry, credential)
            }
        }
        .task(id: "\(session.credential?.token ?? ""):\(scenePhase == .active):\(owner.canWrite)") {
            guard scenePhase == .active, owner.canWrite, let credential = session.credential else { return }
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(30)) } catch { return }
                await owner.refresh(entry, credential)
            }
        }
    }
}
