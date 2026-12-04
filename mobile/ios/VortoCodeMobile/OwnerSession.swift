import SwiftUI
import UIKit
import UserNotifications
import MobileCore

/// APNs 设备令牌由系统异步交给 AppDelegate；这里只转交，不持久化。
@MainActor @Observable
final class PushRegistry {
    static let shared = PushRegistry()
    var token: String?
    var failed = false
}

final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }
    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        let hex = deviceToken.map { String(format: "%02x", $0) }.joined()
        Task { @MainActor in PushRegistry.shared.token = hex }
    }
    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        Task { @MainActor in PushRegistry.shared.failed = true }
    }
    // 前台收到也照常展示（正文已由通知扩展解密）
    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification) async
        -> UNNotificationPresentationOptions { [.banner, .sound, .list] }
}

/// 主人终端的写入：等你决定、随手记、我替你做了什么。与只读会话分开，写入失败不清除登录。
@MainActor @Observable
final class OwnerSession {
    var bootstrap: NativeBootstrap?
    var decisions: [PendingDecision] = []
    var dispatches: [DispatchProposal] = []
    var changes: [OwnerChange] = []
    var timeline: ActivityTimeline?
    var timelineError = ""
    /// 任务小组与旁聊（ADR-017 M3）；读不到时保留上次的，另有提示
    var teams: [TeamSummary] = []
    var sideChats: [SideChatSummary] = []
    var conversationsError = ""
    var staffActions: [StaffActionCard] = []
    var staffActionsError = ""
    var staffActionsComplete = false
    var staffApproval = StaffApprovalState()
    private var staffRequest = UUID()
    private var staffApprovalWork: UUID?
    private var timelineRequest = UUID()
    private var timelineEpoch = UUID()
    var chatApproval = ChatApprovalState()
    private var chatApprovalWork: UUID?

    func resetTimeline(_ entry: AssistantEntry, _ credential: NativeCredential?) {
        polling?.cancel()
        chatApproval.reset()
        if chatApprovalWork != nil { working = false; chatApprovalWork = nil }
        bootstrap = nil
        turn = nil
        chat = []
        chatRegistered = true
        note = ""
        outbox = OwnerChatOutbox()
        chatVaultScope = credential.map { OwnerChatVault.key(entry, $0) }
        chatVaultKey = nil
        sending = false
        timelineEpoch = UUID()
        timelineRequest = UUID()
        timeline = nil
        timelineError = ""
        teams = []
        sideChats = []
        conversationsError = ""
        staffActions = []; staffActionsError = ""; staffActionsComplete = false
        staffRequest = UUID(); staffApproval.reset()
        if staffApprovalWork != nil { working = false; staffApprovalWork = nil }
    }
    var note = ""
    var working = false
    var draft: String {
        get { outbox.draft }
        set {
            guard chatStorageReady, newValue != outbox.draft else { return }
            outbox.draft = newValue
            _ = saveChat(outbox)
        }
    }
    private var pushedToken: String?
    private let signer = DeviceSigner()

    // —— 对话（ADR-012）：App 是主要聊天的又一个入口 ——
    var chat: [ChatItem] = []
    var chatRegistered = true
    var turn: ChatTurn?
    var sending = false
    /// 打开时输入框只记下来（随手记），不让助理去做
    var captureOnly: Bool {
        get { outbox.captureOnly }
        set {
            var changed = outbox
            changed.captureOnly = newValue
            _ = saveChat(changed)
        }
    }
    var chatNeedsReview: Bool { !sending && queue.reviewRequestId != nil }
    /// 回合进行中写下的消息，这一轮结束后再发（ADR-017 M2）
    var queue: ChatQueue { outbox.queue }
    private var outbox = OwnerChatOutbox()
    private var chatVaultScope: String?
    private var chatVaultKey: String?
    var chatStorageReady: Bool { chatVaultKey != nil }
    private var polling: Task<Void, Never>?
    private static let pollRetryNote = "暂时无法读取本轮进度，正在重试。"

    private static func newRequestId() -> String { UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased() }

    private func loadChatStorage(_ entry: AssistantEntry, _ credential: NativeCredential) {
        let key = OwnerChatVault.key(entry, credential)
        guard chatVaultScope == key, chatVaultKey != key else { return }
        do {
            var saved = try OwnerChatVault.load(key)
            saved.queue.restoreAfterLaunch()
            outbox = saved
            chatVaultKey = key
            if let held = saved.queue.held { note = held }
        } catch { say(error) }
    }

    @discardableResult
    private func saveChat(_ changed: OwnerChatOutbox) -> Bool {
        do {
            guard let chatVaultKey else { throw MobileError.secureStorage }
            try OwnerChatVault.save(changed, for: chatVaultKey)
            outbox = changed
            return true
        } catch {
            say(error)
            return false
        }
    }

    func removeQueued(_ id: String) {
        var changed = outbox
        changed.queue.remove(id)
        _ = saveChat(changed)
    }

    func prepareReviewedRequest() {
        guard let reviewed = queue.reviewRequestId else { return }
        var changed = outbox
        if changed.queue.renewAfterReview(reviewed, requestId: Self.newRequestId()), saveChat(changed) {
            note = queue.held ?? ""
        }
    }

    var canWrite: Bool { bootstrap?.canWrite ?? false }
    /// 这台手机的钥匙在等 Desktop 批准时的核对码
    var approvalCode: String?
    /// 不能写入时告诉你为什么
    var readOnlyReason: String {
        if let approvalCode { return "这台手机在等你在 Desktop 上确认（核对码 \(approvalCode)）。对上核对码批准后，回到这里下拉刷新。" }
        return "这台助理还没开启手机写入，这里只显示说明。"
    }

    private func api(_ entry: AssistantEntry) -> MobileAPI { MobileAPI(entry: entry) }

    /// 写入这边发现登录已失效（如网关重启后会话没恢复）：交给只读会话去核对并回到登录页，
    /// 不在各页停着显示「登录或设备授权已失效」
    var sessionExpired: (() -> Void)?

    private func say(_ error: Error) {
        if error as? MobileError == .unauthorized { sessionExpired?(); return }
        if let error = error as? LocalizedError, let text = error.errorDescription { note = text }
        else { note = "这次操作没有完成，请重试。" }
    }

    /// 读 bootstrap；没开写入时试着绑定钥匙（服务端没开会回 403，就停在只读）。
    func load(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard chatVaultScope == OwnerChatVault.key(entry, credential) else { return }
        loadChatStorage(entry, credential)
        let epoch = timelineEpoch
        do {
            var boot = try await api(entry).bootstrap(credential)
            if !boot.canWrite {
                do {
                    let binding = try await api(entry).bindKeys(credential, deviceKey: try DeviceKeys.publicKey(.device),
                                                                approvalKey: try DeviceKeys.publicKey(.approval))
                    approvalCode = binding.waitingApproval ? binding.code : nil
                    boot = try await api(entry).bootstrap(credential)
                } catch OwnerWriteError.writesDisabled {
                    // 服务端还没开启手机写入：保持只读，不提示错误
                }
            }
            guard epoch == timelineEpoch, !Task.isCancelled else { return }
            bootstrap = boot
            if boot.canWrite {
                await refresh(entry, credential)
                guard epoch == timelineEpoch, !Task.isCancelled else { return }
                await loadChat(entry, credential)
                guard epoch == timelineEpoch, !Task.isCancelled else { return }
                follow(entry, credential, immediately: true)
                await registerPush(entry, credential)
            }
        } catch { say(error) }
    }

    func refresh(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        // 还不能写（比如钥匙刚在 Desktop 上批准）：下拉刷新时重新走一遍绑定
        guard canWrite else { await load(entry, credential); return }
        do {
            async let pending = api(entry).decisions(credential)
            async let done = api(entry).changes(credential)
            async let orders = api(entry).dispatches(credential)
            decisions = try await pending
            changes = Array(try await done.reversed())
            dispatches = try await orders
        } catch { say(error) }
        await refreshTimeline(entry, credential)
        await refreshConversations(entry, credential)
        await refreshStaffActions(entry, credential)
    }

    func refreshStaffActions(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard canWrite, !Task.isCancelled else { return }
        let epoch = timelineEpoch, request = UUID(); staffRequest = request
        do {
            var cards: [StaffActionCard] = [], after: String?, seen = Set<String>(), cursors = Set<String>(), complete = true
            for _ in 0..<64 {
                let page = try await api(entry).staffActions(credential, after: after)
                try Task.checkCancellation()
                guard epoch == timelineEpoch, staffRequest == request else { return }
                for card in page.cards {
                    guard seen.insert(card.id).inserted else { throw MobileError.invalidResponse }
                    cards.append(card)
                }
                complete = complete && page.sourceComplete
                guard let next = page.next else { after = nil; break }
                guard cursors.insert(next).inserted else { throw MobileError.invalidResponse }
                after = next
            }
            guard epoch == timelineEpoch, staffRequest == request else { return }
            staffActions = cards; staffActionsComplete = complete && after == nil; staffActionsError = ""
        } catch {
            guard epoch == timelineEpoch, staffRequest == request, !Task.isCancelled else { return }
            staffActionsError = "专员审批暂时无法核对，保留上次内容；请刷新后再决定。"
            staffActionsComplete = false
            if error as? MobileError == .unauthorized { sessionExpired?() }
        }
    }

    func decideStaffAction(_ entry: AssistantEntry, _ credential: NativeCredential, _ card: StaffActionCard,
                          approve: Bool, reason: String = "", sessionCurrent: @escaping @MainActor @Sendable () -> Bool) async {
        guard sessionCurrent(), canWrite, let device = bootstrap?.device.id, !working, staffActionsError.isEmpty,
              staffActions.contains(card), let attempt = staffApproval.begin(card: card, approve: approve, reason: reason) else { return }
        let epoch = timelineEpoch, work = UUID(); staffApprovalWork = work; working = true
        defer { if staffApprovalWork == work { staffApprovalWork = nil; working = false } }
        do {
            let fresh = try await api(entry).staffAction(credential, taskId: card.taskId)
            guard sessionCurrent(), epoch == timelineEpoch, staffApproval.isCurrent(attempt) else { return }
            guard fresh == card else { throw OwnerWriteError.rejected("专员卡片已变化，请刷新后重新核对") }
            let receipt = try await api(entry).staffDecide(credential, signer: signer, deviceId: device,
                card: card, approve: approve, reason: attempt.reason, beforeSend: { [weak self] in
                    guard let current = self else { throw CancellationError() }
                    try await MainActor.run {
                        guard sessionCurrent(), epoch == current.timelineEpoch, !Task.isCancelled,
                              current.canWrite, current.bootstrap?.device.id == device, current.staffActionsError.isEmpty,
                              current.staffActions.contains(where: { $0.identity == card.identity && $0.canDecideOnPhone() }),
                              current.staffApproval.willSend(attempt) else { throw CancellationError() }
                    }
                })
            try Task.checkCancellation()
            guard sessionCurrent(), epoch == timelineEpoch, staffApproval.isCurrent(attempt) else { return }
            guard staffApproval.receive(receipt, for: attempt) else { throw MobileError.invalidResponse }
            note = "已收到这次决定的回执；批准不代表专员已经执行完成。"
            guard let checking = staffApproval.beginCheck() else { return }
            let latest = try await api(entry).staffAction(credential, taskId: card.taskId)
            guard sessionCurrent(), epoch == timelineEpoch else { return }
            staffApproval.checked(latest, for: checking)
            await refreshStaffActions(entry, credential)
        } catch {
            guard sessionCurrent(), epoch == timelineEpoch, staffApproval.failed(attempt) else { return }
            if error is CancellationError {
                if !staffApproval.blocksDecisions { note = "这次专员决定没有提交，请重新核对卡片。" }
            } else { say(error) }
        }
    }

    func checkStaffActionDecision(_ entry: AssistantEntry, _ credential: NativeCredential,
                                 sessionCurrent: @escaping @MainActor @Sendable () -> Bool) async {
        guard sessionCurrent(), canWrite, !working, let attempt = staffApproval.beginCheck() else { return }
        let epoch = timelineEpoch, work = UUID(); staffApprovalWork = work; working = true
        defer { if staffApprovalWork == work { staffApprovalWork = nil; working = false } }
        do {
            let card = try await api(entry).staffAction(credential, taskId: attempt.identity.taskId)
            try Task.checkCancellation()
            guard sessionCurrent(), epoch == timelineEpoch, staffApproval.checked(card, for: attempt) else { return }
            note = "已核对审批状态；旧卡不能重发，执行结果仍需核对。"
            await refreshStaffActions(entry, credential)
        } catch {
            guard sessionCurrent(), epoch == timelineEpoch, staffApproval.failed(attempt) else { return }
            if !(error is CancellationError) { say(error) }
        }
    }

    /// 抽屉里的小组和旁聊。旧服务没有这两个接口（404）时安静地留空。
    func refreshConversations(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard canWrite, !Task.isCancelled else { return }
        let epoch = timelineEpoch
        do {
            async let teamList = api(entry).teams(credential)
            async let chatList = api(entry).sideChats(credential)
            let (loadedTeams, loadedChats) = try await (teamList, chatList)
            guard epoch == timelineEpoch, !Task.isCancelled else { return }
            teams = loadedTeams
            sideChats = loadedChats
            conversationsError = ""
        } catch {
            guard epoch == timelineEpoch, !Task.isCancelled else { return }
            if error as? MobileError == .unauthorized { sessionExpired?(); return }
            conversationsError = "小组和旁聊暂时读不到，列表可能不是最新的。"
        }
    }

    // —— 小组群聊里的操作：在群里说话、验收 / 退回要 Face ID，停止用日常钥匙 ——

    enum TeamAction { case message(String), accept, reject(String), stop }

    /// 做一个小组操作；成功返回 true，失败把原因写进 note。
    func act(on teamId: String, _ action: TeamAction, _ entry: AssistantEntry, _ credential: NativeCredential) async -> Bool {
        guard canWrite, let device = bootstrap?.device.id, !working else { return false }
        working = true; defer { working = false }
        do {
            let client = api(entry)
            switch action {
            case .message(let text):
                _ = try await client.teamMessage(credential, signer: signer, deviceId: device, teamId: teamId, text: String(text.prefix(2000)))
            case .accept:
                _ = try await client.teamDecide(credential, signer: signer, deviceId: device, teamId: teamId, accept: true, note: "")
            case .reject(let note):
                _ = try await client.teamDecide(credential, signer: signer, deviceId: device, teamId: teamId, accept: false,
                                             note: String(note.prefix(2000)))
            case .stop:
                _ = try await client.teamStop(credential, signer: signer, deviceId: device, teamId: teamId)
            }
            note = ""
            await refreshConversations(entry, credential)
            return true
        } catch {
            say(error)
            return false
        }
    }

    func decide(_ entry: AssistantEntry, _ credential: NativeCredential, _ decision: PendingDecision, approve: Bool) async {
        guard let device = bootstrap?.device.id, !working else { return }
        working = true; defer { working = false }
        do {
            let outcome = try await api(entry).decide(credential, signer: signer, deviceId: device,
                                                      decision: decision, approve: approve)
            note = approve ? "已批准：\(outcome.statusText)" : "已拒绝，这条不会发出。"
        } catch { say(error) }
        await refresh(entry, credential)
    }

    func decideDispatch(_ entry: AssistantEntry, _ credential: NativeCredential, _ proposal: DispatchProposal,
                        approve: Bool) async {
        guard let device = bootstrap?.device.id, !working else { return }
        working = true; defer { working = false }
        do {
            let outcome = try await api(entry).dispatch(credential, signer: signer, deviceId: device,
                                                        proposal: proposal, approve: approve)
            note = "「\(proposal.title)」\(outcome.statusText)"
        } catch { say(error) }
        await refresh(entry, credential)
    }

    func capture(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard chatVaultKey == OwnerChatVault.key(entry, credential), let device = bootstrap?.device.id,
              !working, !text.isEmpty, saveChat(outbox) else { return }
        let epoch = timelineEpoch
        working = true; defer { working = false }
        do {
            let outcome = try await api(entry).capture(credential, signer: signer, deviceId: device,
                                                       text: String(text.prefix(500)), requestId: outbox.captureRequestId)
            guard epoch == timelineEpoch else { return }
            var changed = outbox
            if draft.trimmingCharacters(in: .whitespacesAndNewlines) == text { changed.draft = "" }
            changed.captureRequestId = Self.newRequestId()
            if saveChat(changed) { note = "记下了：\(outcome.objective)" }
        } catch { say(error) }
        guard epoch == timelineEpoch else { return }
        await refresh(entry, credential)
    }

    func undo(_ entry: AssistantEntry, _ credential: NativeCredential, _ change: OwnerChange) async {
        guard let device = bootstrap?.device.id, !working else { return }
        working = true; defer { working = false }
        do {
            let outcome = try await api(entry).undo(credential, signer: signer, deviceId: device, change: change)
            note = ([outcome.detail] + outcome.notRecallable).joined(separator: "；")
        } catch { say(error) }
        await refresh(entry, credential)
    }

    /// 新请求和登录切换使旧响应失效；单独的错误提示不把读取失败当成没有动静。
    func refreshTimeline(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard canWrite, !Task.isCancelled else { return }
        let request = UUID()
        timelineRequest = request
        do {
            let value = try await api(entry).timeline(credential)
            guard timelineRequest == request, !Task.isCancelled else { return }
            timeline = value
            timelineError = ""
        } catch {
            guard timelineRequest == request, !Task.isCancelled else { return }
            timelineError = "时间线暂时读不到；已有内容可能过期，请下拉刷新。"
            if error as? MobileError == .unauthorized { sessionExpired?() }
        }
    }

    func actOnTimeline(_ entry: AssistantEntry, _ credential: NativeCredential,
                       _ action: ActivityTimelineItem.Action) async {
        guard canWrite, let device = bootstrap?.device.id, !working else { return }
        working = true; defer { working = false }
        let epoch = timelineEpoch
        do {
            if action.type == "undo" {
                let result = try await api(entry).undoChange(credential, signer: signer, deviceId: device, operationId: action.id)
                guard epoch == timelineEpoch, !Task.isCancelled else { return }
                note = ([result.detail] + result.notRecallable).joined(separator: "；")
            } else if action.type == "resume_goal" {
                try await api(entry).resumeGoalAdvance(credential, signer: signer, deviceId: device, goalId: action.id)
                guard epoch == timelineEpoch, !Task.isCancelled else { return }
                note = "已恢复自动推进，助理会在后续巡检中继续处理。"
            } else { return }
        } catch {
            guard epoch == timelineEpoch, !Task.isCancelled else { return }
            say(error)
        }
        await refresh(entry, credential)
    }

    func loadChat(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard canWrite, chatVaultScope == OwnerChatVault.key(entry, credential) else { return }
        if !chatStorageReady { loadChatStorage(entry, credential) }
        let epoch = timelineEpoch
        do {
            let history = try await api(entry).chatHistory(credential)
            guard epoch == timelineEpoch, !Task.isCancelled else { return }
            chat = history.items
            chatRegistered = history.registered
        } catch {
            guard epoch == timelineEpoch, !Task.isCancelled else { return }
            say(error)
        }
    }

    /// 这一轮还没结束（在跑或有卡等你）：新消息先排队
    var turnInProgress: Bool { !(turn?.isFinished ?? (queue.submittedRid == nil)) }

    /// 发一句话给助理；打开「只记下来」时改为随手记。这一轮没结束就先排队。
    /// 重试复用同一个请求 id，服务端只起一个回合。
    func send(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard chatVaultKey == OwnerChatVault.key(entry, credential), !sending else { return }
        if captureOnly { await capture(entry, credential); await loadChat(entry, credential); return }
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        guard !ChatQueue.textTooLong(text) else {
            note = "这条消息超过 \(ChatQueue.maxTextLength) 字，请缩短或分段发送。"
            return
        }
        let sendNow = !turnInProgress && queue.items.isEmpty
        guard !sendNow || !chatNeedsReview else { return }
        // 第一条也先保留，网关返回回合 ID 后 Desktop 仍可能拒绝。
        var changed = outbox
        guard changed.queue.enqueue(text, requestId: Self.newRequestId()) else {
            note = "最多排 \(ChatQueue.limit) 条，先等这一轮结束。"
            return
        }
        changed.draft = ""
        guard saveChat(changed) else { return }
        note = ""
        if sendNow, let item = queue.items.first {
            await submitQueued(item, entry, credential)
        } else if !turnInProgress {
            await drainQueue(entry, credential)
        }
    }

    /// 主人点「发出」：解除停住，发排在最前的一条。
    func sendQueuedNow(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard !sending, !turnInProgress, !chatNeedsReview, queue.submittedRid == nil,
              let item = queue.items.first else { return }
        await submitQueued(item, entry, credential)
    }

    /// 回合结束（或核对完旧请求）后，按队列的规则决定发不发下一条。
    func drainQueue(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard !sending else { return }
        var changed = outbox
        switch changed.queue.next(after: turn, needsReview: chatNeedsReview) {
        case .none: return
        case .hold(let reason): if saveChat(changed) { note = reason }
        case .send(let item): await submitQueued(item, entry, credential)
        }
    }

    private func submitQueued(_ item: ChatQueue.Item, _ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard chatVaultKey == OwnerChatVault.key(entry, credential), let device = bootstrap?.device.id,
              !sending, !chatNeedsReview, !turnInProgress else { return }
        let epoch = timelineEpoch
        sending = true; defer { if epoch == timelineEpoch { sending = false } }
        do {
            let started = try await api(entry).chatSend(credential, signer: signer, deviceId: device,
                text: item.text, requestId: item.id, beforeSend: { [weak self] in
                    try await MainActor.run {
                        guard let self, epoch == self.timelineEpoch, !Task.isCancelled else { throw CancellationError() }
                        var changed = self.outbox
                        guard changed.queue.beginAttempt(item.id) else { throw CancellationError() }
                        guard self.saveChat(changed) else { throw MobileError.secureStorage }
                    }
                })
            guard epoch == timelineEpoch else { return }
            var changed = outbox
            guard changed.queue.submitted(item.id, turn: started) else { throw MobileError.invalidResponse }
            guard saveChat(changed) else { return }
            if started.state != "busy" {
                chat.append(ChatItem(role: "user", text: item.text, rid: started.rid, source: "app"))
            }
            turn = started
            note = ""
            follow(entry, credential)
        } catch {
            guard epoch == timelineEpoch, !Task.isCancelled else { return }
            var changed = outbox
            changed.queue.hold("排队消息没有继续发送，请按提示核对后再试。")
            _ = saveChat(changed)
            say(error)
        }
    }

    /// 回合没结束就一直看：在跑时每秒一次（回复逐字长出来），有卡等你时每 2 秒一次；
    /// 结束后重读对话（回复已写进主要聊天），再看排队的消息发不发。App 退到后台时停。
    func follow(_ entry: AssistantEntry, _ credential: NativeCredential, immediately: Bool = false) {
        guard chatVaultKey == OwnerChatVault.key(entry, credential) else { return }
        polling?.cancel()
        let initial = turn
        guard let rid = queue.submittedRid ?? initial?.rid,
              queue.submittedRid != nil || initial?.isFinished == false else { return }
        let epoch = timelineEpoch
        polling = Task { [weak self] in
            if let initial, initial.rid == rid, initial.isFinished, self?.queue.submittedRequestId(for: initial) != nil {
                await self?.finishTurn(initial, epoch: epoch, entry, credential)
                return
            }
            var wait = !immediately
            var retryDelay = 0
            while !Task.isCancelled {
                let waitingOnCard = !(self?.turn?.pendingCards.isEmpty ?? true)
                if wait {
                    let normalDelay = waitingOnCard ? 2 : 1
                    try? await Task.sleep(for: .seconds(retryDelay > 0 ? retryDelay : normalDelay))
                }
                wait = true
                guard let self, !Task.isCancelled else { return }
                do {
                    let latest = try await self.api(entry).chatTurn(credential, rid: rid)
                    guard !Task.isCancelled, epoch == self.timelineEpoch,
                          (self.queue.submittedRid ?? self.turn?.rid) == rid else { return }
                    guard latest.rid == rid else { throw MobileError.invalidResponse }
                    if self.note == Self.pollRetryNote { self.note = "" }
                    retryDelay = 0
                    if latest.isFinished {
                        await self.finishTurn(latest, epoch: epoch, entry, credential)
                        return
                    }
                    self.turn = latest
                    self.chatApproval.observe(latest)
                } catch {
                    guard !Task.isCancelled, epoch == self.timelineEpoch,
                          (self.queue.submittedRid ?? self.turn?.rid) == rid else { return }
                    if error as? MobileError == .unauthorized || error as? OwnerWriteError == .writesDisabled {
                        self.say(error)
                        return
                    }
                    if retryDelay == 0 { self.note = Self.pollRetryNote }
                    retryDelay = retryDelay == 0 ? 2 : min(retryDelay * 2, 10)
                }
            }
        }
    }

    func refreshChat(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard canWrite else { return }
        let epoch = timelineEpoch
        await loadChat(entry, credential)
        guard !Task.isCancelled, epoch == timelineEpoch else { return }
        follow(entry, credential, immediately: true)
    }

    private func finishTurn(_ latest: ChatTurn, epoch: UUID, _ entry: AssistantEntry, _ credential: NativeCredential) async {
        // Read the canonical history before replacing the live turn and updating the queue.
        await loadChat(entry, credential)
        guard !Task.isCancelled, epoch == timelineEpoch, (queue.submittedRid ?? turn?.rid) == latest.rid else { return }
        turn = latest
        chatApproval.observe(latest)
        if queue.submittedRid != nil {
            var changed = outbox
            guard changed.queue.settleSubmission(latest, retryId: Self.newRequestId()) != nil else {
                say(MobileError.invalidResponse)
                return
            }
            guard saveChat(changed) else { return }
        }
        if latest.state != "done", !latest.error.isEmpty { note = latest.error }
        await drainQueue(entry, credential)
    }

    func stopFollowing() { polling?.cancel() }

    func decideCard(_ entry: AssistantEntry, _ credential: NativeCredential, _ card: ChatCard, approve: Bool, scope: String = "once",
                    sessionCurrent: @escaping @MainActor @Sendable () -> Bool) async {
        guard sessionCurrent(), canWrite, let device = bootstrap?.device.id, let rid = turn?.rid, !working,
              turn?.pendingCards.contains(card) == true,
              let attempt = chatApproval.begin(rid: rid, card: card, approve: approve, scope: scope) else { return }
        let epoch = timelineEpoch
        let work = UUID(); chatApprovalWork = work
        working = true
        defer { if chatApprovalWork == work { chatApprovalWork = nil; working = false } }
        do {
            let receipt = try await api(entry).chatDecide(credential, signer: signer, deviceId: device, rid: rid,
                card: card, approve: approve, scope: scope, beforeSend: { [weak self] in
                    try await MainActor.run {
                        guard let self, !Task.isCancelled, sessionCurrent(), epoch == self.timelineEpoch,
                              self.canWrite, self.bootstrap?.device.id == device, self.turn?.rid == rid,
                              self.turn?.pendingCards.contains(card) == true,
                              self.chatApproval.willSend(attempt) else { throw CancellationError() }
                    }
                })
            try Task.checkCancellation()
            guard sessionCurrent(), epoch == timelineEpoch, turn?.rid == rid, chatApproval.isCurrent(attempt) else { return }
            guard chatApproval.receive(receipt, for: attempt) else { throw MobileError.invalidResponse }
            let latest = try await api(entry).chatTurn(credential, rid: rid)
            try Task.checkCancellation()
            guard sessionCurrent(), epoch == timelineEpoch, turn?.rid == rid, chatApproval.isCurrent(attempt), latest.rid == rid else { return }
            turn = latest
            chatApproval.observe(latest)
            if latest.outcome == "unknown" { note = latest.error }
            follow(entry, credential)
        } catch {
            guard sessionCurrent(), epoch == timelineEpoch, turn?.rid == rid, chatApproval.failed(attempt) else { return }
            if !(error is CancellationError) { say(error) }
        }
    }

    /// Explicit read only reconciliation; a pending result never automatically resubmits a decision.
    func checkCardDecision(_ entry: AssistantEntry, _ credential: NativeCredential,
                           sessionCurrent: @escaping @MainActor @Sendable () -> Bool) async {
        guard sessionCurrent(), canWrite, !working, let rid = turn?.rid, chatApproval.active?.rid == rid,
              let attempt = chatApproval.beginCheck() else { return }
        let epoch = timelineEpoch
        let work = UUID(); chatApprovalWork = work
        working = true
        defer { if chatApprovalWork == work { chatApprovalWork = nil; working = false } }
        do {
            let latest = try await api(entry).chatTurn(credential, rid: rid)
            try Task.checkCancellation()
            guard sessionCurrent(), epoch == timelineEpoch, turn?.rid == rid, chatApproval.isCurrent(attempt) else { return }
            guard chatApproval.checked(latest, for: attempt) else { throw MobileError.invalidResponse }
            turn = latest
            note = latest.outcome == "unknown" ? latest.error : chatApproval.blocksDecisions ? chatApproval.message
                : latest.pendingCards.isEmpty ? "已核对运行端状态，批准不表示执行完成。" : "运行端仍在等你决定；请核对卡片后手动选择。"
            follow(entry, credential)
        } catch {
            guard sessionCurrent(), epoch == timelineEpoch, turn?.rid == rid, chatApproval.failed(attempt) else { return }
            if !(error is CancellationError) { say(error) }
        }
    }

    /// 申请通知权限并登记推送；每次启动都重新登记（令牌可能变化），失败不影响其它功能。
    func registerPush(_ entry: AssistantEntry, _ credential: NativeCredential) async {
        guard let device = bootstrap?.device.id else { return }
        let granted = (try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])) ?? false
        guard granted else { return }
        UIApplication.shared.registerForRemoteNotifications()
        for _ in 0..<20 where PushRegistry.shared.token == nil && !PushRegistry.shared.failed {
            try? await Task.sleep(for: .milliseconds(250))
        }
        guard let token = PushRegistry.shared.token, token != pushedToken else { return }
        #if DEBUG
        let environment = "sandbox"
        #else
        let environment = "production"
        #endif
        do {
            try await api(entry).registerPush(credential, signer: signer, deviceId: device, apnsToken: token,
                                              pushKey: try DeviceKeys.pushPublicKey(), environment: environment)
            pushedToken = token
        } catch { say(error) }
    }
}
