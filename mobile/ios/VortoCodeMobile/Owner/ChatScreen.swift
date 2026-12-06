import SwiftUI
import UIKit
import MobileCore

/// 现代 iOS 主助理对话页：活体 Slime 顶栏、灵动待处理条、Markdown + 代码块消息流、时间分组、底部队列卡与胶囊输入框。
struct ChatScreen: View {
    let entry: AssistantEntry
    let session: AssistantSession
    @Bindable var owner: OwnerSession
    let assistantName: String
    let statusLine: AssistantStatusLine
    let slimeMood: SlimeMood
    let waiting: [WaitingItem]
    let waitingUncertain: Bool
    @Binding var scrollToCardId: String?
    let openApprovals: () -> Void
    let openMe: () -> Void

    @Environment(\.scenePhase) private var scenePhase
    @FocusState private var typing: Bool
    @State private var showSearch = false
    @State private var showQueueDrawer = false
    @State private var isNearBottom = true

    private var waitingForCard: Bool { !(owner.turn?.pendingCards.isEmpty ?? true) }
    private var willQueue: Bool { owner.turnInProgress || !owner.queue.items.isEmpty }

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
                VStack(spacing: 0) {
                    if !waiting.isEmpty || waitingUncertain {
                        WaitingIslandPill(
                            count: waiting.count,
                            uncertain: waitingUncertain,
                            headline: waiting.isEmpty ? "部分审批来源待核对" : (waiting.first?.title ?? VCCopy.Nav.waiting)
                        ) {
                            if let first = waiting.first, first.kind == .card {
                                withAnimation(.snappy) { proxy.scrollTo(first.id, anchor: .center) }
                            } else {
                                openApprovals()
                            }
                        }
                        .padding(.horizontal, VCSpace.space4)
                        .padding(.top, VCSpace.space2)
                        .padding(.bottom, VCSpace.space1)
                        .transition(.move(edge: .top).combined(with: .opacity))
                    }

                    ZStack(alignment: .bottomTrailing) {
                        ScrollView {
                            LazyVStack(alignment: .leading, spacing: VCSpace.space4) {
                                if !owner.canWrite {
                                    readOnlyBanner
                                } else if !owner.chatRegistered {
                                    emptyCard(
                                        symbol: "desktopcomputer",
                                        title: "主聊天尚未初始化",
                                        detail: "先在电脑端 VortoOne 打开一次主助理对话，这里就会同步显示。"
                                    )
                                } else if owner.chat.isEmpty && owner.turn == nil {
                                    welcomeChatEmpty
                                }

                                ForEach(Array(owner.chat.enumerated()), id: \.offset) { index, item in
                                    VStack(alignment: .leading, spacing: VCSpace.space2) {
                                        if shouldShowDayHeader(at: index) {
                                            dayDivider(for: item.parsedDate)
                                        }
                                        messageRow(item)
                                    }
                                }

                                if let turn = owner.turn, !turn.isFinished {
                                    liveTurnView(turn)
                                }

                                Color.clear
                                    .frame(height: 6)
                                    .id("chat-bottom")
                                    .onAppear { isNearBottom = true }
                                    .onDisappear { isNearBottom = false }
                            }
                            .padding(.horizontal, VCSpace.space4)
                            .padding(.top, VCSpace.space3)
                            .padding(.bottom, VCSpace.space2)
                        }
                        .scrollDismissesKeyboard(.interactively)
                        .onTapGesture { typing = false }
                        .refreshable {
                            if let credential = session.credential {
                                await owner.refreshChat(entry, credential)
                                await owner.refresh(entry, credential)
                            }
                        }
                        .onChange(of: owner.chat.count) { _, _ in
                            withAnimation(.snappy) { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                        }
                        .onChange(of: owner.turn?.cards.count) { _, _ in
                            withAnimation(.snappy) { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                        }
                        .onChange(of: owner.turn?.steps?.count) { _, _ in
                            withAnimation(.snappy) { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                        }
                        .onChange(of: scrollToCardId) { _, target in
                            guard let target else { return }
                            withAnimation(.snappy) { proxy.scrollTo(target, anchor: .center) }
                            scrollToCardId = nil
                        }

                        if !isNearBottom && !owner.chat.isEmpty {
                            Button {
                                VCHaptics.tap()
                                withAnimation(.snappy) { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                            } label: {
                                Image(systemName: "arrow.down")
                                    .font(.subheadline.weight(.semibold))
                                    .foregroundStyle(Palette.text)
                                    .frame(width: 38, height: 38)
                                    .background(Palette.surfaceElevated, in: Circle())
                                    .overlay(Circle().strokeBorder(Palette.borderStrong, lineWidth: 1))
                                    .shadow(color: Color.black.opacity(0.10), radius: 8, y: 3)
                            }
                            .padding(.trailing, VCSpace.space4)
                            .padding(.bottom, VCSpace.space3)
                            .accessibilityLabel("滚动到最新消息")
                        }
                    }

                    bottomDock
                }
                .background(Palette.bg)
                .navigationBarTitleDisplayMode(.inline)
                .toolbarBackground(Palette.bg, for: .navigationBar)
                .toolbar { toolbarContent }
            }
        }
        .sheet(isPresented: $showSearch) {
            NavigationStack { ChatSearchSheet(owner: owner) }
        }
        .onChange(of: scenePhase) { _, phase in
            guard let credential = session.credential else { return }
            if phase == .active {
                Task { await owner.refreshChat(entry, credential) }
            } else if phase == .background {
                owner.stopFollowing()
            }
        }
    }

    // MARK: - 顶部栏

    @ToolbarContentBuilder
    private var toolbarContent: some ToolbarContent {
        ToolbarItem(placement: .topBarLeading) {
            Button {
                VCHaptics.tap()
                openMe()
            } label: {
                SlimeAvatar(mood: slimeMood, size: 30)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("打开我的与连接状态")
        }

        ToolbarItem(placement: .principal) {
            Button {
                VCHaptics.tap()
                openMe()
            } label: {
                VStack(spacing: 1) {
                    Text(assistantName)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Palette.text)
                        .lineLimit(1)
                    Text(statusLine.text)
                        .font(.caption2.weight(.medium))
                        .foregroundStyle(Palette.tone(statusLine.tone))
                        .lineLimit(1)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("\(assistantName)，\(statusLine.text)")
            .accessibilityIdentifier("native-assistant-header")
        }

        ToolbarItemGroup(placement: .topBarTrailing) {
            Button {
                VCHaptics.tap()
                showSearch = true
            } label: {
                Image(systemName: "magnifyingglass")
                    .font(.body.weight(.medium))
                    .foregroundStyle(Palette.text)
            }
            .accessibilityLabel(VCCopy.Nav.search)
            .accessibilityIdentifier("native-chat-search")

            Button {
                VCHaptics.tap()
                session.refresh(entry)
                Task {
                    if let c = session.credential {
                        await owner.refresh(entry, c)
                        await owner.refreshChat(entry, c)
                    }
                }
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.body.weight(.medium))
                    .foregroundStyle(Palette.text)
            }
            .disabled(session.busy)
            .accessibilityLabel("刷新")
            .accessibilityIdentifier("native-chat-refresh")
        }
    }

    // MARK: - 只读 / 待核对码 / 空态

    @ViewBuilder
    private var readOnlyBanner: some View {
        if let code = owner.approvalCode {
            VStack(alignment: .leading, spacing: VCSpace.space3) {
                HStack(spacing: VCSpace.space2) {
                    Image(systemName: "key.viewfinder")
                        .foregroundStyle(Palette.waitText)
                    Text("新手机需在电脑端确认")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Palette.text)
                }
                Text("在电脑端打开 VortoOne「设置 → 通知 → 手机钥匙」，核对下方验证码并点批准。")
                    .font(.footnote)
                    .foregroundStyle(Palette.muted)
                    .lineSpacing(3)

                HStack {
                    Text(code)
                        .font(.system(.title2, design: .monospaced, weight: .bold))
                        .tracking(2)
                        .foregroundStyle(Palette.text)
                        .textSelection(.enabled)
                    Spacer()
                    Button {
                        UIPasteboard.general.string = code
                        VCHaptics.tap()
                    } label: {
                        Label("复制", systemImage: "doc.on.doc")
                            .font(.caption.weight(.semibold))
                    }
                    .buttonStyle(VCSecondaryButtonStyle())
                }
                .padding(VCSpace.space3)
                .background(Palette.sidebar, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))

                Button("我已批准，刷新状态") {
                    VCHaptics.tap()
                    if let c = session.credential { Task { await owner.load(entry, c) } }
                }
                .buttonStyle(VCPrimaryButtonStyle(fullWidth: true))
            }
            .vcCard()
        } else {
            emptyCard(
                symbol: "eye",
                title: "当前为只读模式",
                detail: owner.readOnlyReason
            )
        }
    }

    private var welcomeChatEmpty: some View {
        VStack(spacing: VCSpace.space4) {
            SlimeAvatar(mood: .idle, size: 64)
            VStack(spacing: VCSpace.space1 + 2) {
                Text("你好，我是\(assistantName)")
                    .font(.title3.weight(.bold))
                    .foregroundStyle(Palette.text)
                Text("这里与你的电脑和 IM 共用同一段主对话。可以直接交代事情、查进度，或用 Face ID 审批动作。")
                    .font(.subheadline)
                    .foregroundStyle(Palette.muted)
                    .multilineTextAlignment(.center)
                    .lineSpacing(3)
            }
            VStack(spacing: VCSpace.space2) {
                quickPrompt("帮我梳理一下今天最重要的三件事")
                quickPrompt("最近有没有卡住或等我决定的事项？")
            }
        }
        .padding(.vertical, VCSpace.space8)
        .padding(.horizontal, VCSpace.space4)
        .frame(maxWidth: .infinity)
    }

    private func quickPrompt(_ text: String) -> some View {
        Button {
            VCHaptics.tap()
            owner.draft = text
            typing = true
        } label: {
            HStack {
                Text(text)
                    .font(.subheadline)
                    .foregroundStyle(Palette.text)
                    .multilineTextAlignment(.leading)
                Spacer()
                Image(systemName: "arrow.up.right")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Palette.muted)
            }
            .padding(.horizontal, VCSpace.space4)
            .padding(.vertical, VCSpace.space3)
            .background(Palette.surface, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous).strokeBorder(Palette.border))
        }
        .buttonStyle(.plain)
    }

    private func emptyCard(symbol: String, title: String, detail: String) -> some View {
        HStack(alignment: .top, spacing: VCSpace.space3) {
            Image(systemName: symbol)
                .font(.title3)
                .foregroundStyle(Palette.accent)
                .frame(width: 28)
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.subheadline.weight(.semibold)).foregroundStyle(Palette.text)
                Text(detail).font(.footnote).foregroundStyle(Palette.muted).lineSpacing(3)
            }
        }
        .vcCard()
    }

    // MARK: - 消息流（时间分组 + 气泡 + Markdown）

    private func shouldShowDayHeader(at index: Int) -> Bool {
        guard let current = owner.chat[index].parsedDate else { return false }
        guard index > 0 else { return true }
        for prev in stride(from: index - 1, through: 0, by: -1) {
            if let earlier = owner.chat[prev].parsedDate {
                return !Calendar.current.isDate(current, inSameDayAs: earlier)
            }
        }
        return true
    }

    private func dayDivider(for date: Date?) -> some View {
        guard let date else { return AnyView(EmptyView()) }
        return AnyView(
            Text(CompactDateFormat.dayLabel(date))
                .font(.caption2.weight(.semibold))
                .foregroundStyle(Palette.muted)
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(Palette.fill, in: Capsule())
                .frame(maxWidth: .infinity)
                .padding(.vertical, VCSpace.space1)
        )
    }

    @ViewBuilder
    private func messageRow(_ item: ChatItem) -> some View {
        if item.isMine {
            HStack {
                Spacer(minLength: 48)
                VStack(alignment: .trailing, spacing: 4) {
                    Text(item.text)
                        .font(.body)
                        .foregroundStyle(Palette.text)
                        .textSelection(.enabled)
                        .lineSpacing(2)
                        .padding(.horizontal, VCSpace.space4)
                        .padding(.vertical, 10)
                        .background(
                            Palette.accentSoft,
                            in: UnevenRoundedRectangle(
                                cornerRadii: .init(topLeading: VCRadius.bubble, bottomLeading: VCRadius.bubble,
                                                   bottomTrailing: 6, topTrailing: VCRadius.bubble),
                                style: .continuous
                            )
                        )
                        .contextMenu {
                            Button {
                                UIPasteboard.general.string = item.text
                                VCHaptics.tap()
                            } label: {
                                Label("复制消息", systemImage: "doc.on.doc")
                            }
                        }

                    HStack(spacing: 6) {
                        if let label = item.sourceLabel {
                            Text("来自\(label)")
                        }
                        if let date = item.parsedDate {
                            Text(CompactDateFormat.messageTime(date))
                        }
                    }
                    .font(.caption2)
                    .foregroundStyle(Palette.faint)
                }
            }
        } else {
            VStack(alignment: .leading, spacing: VCSpace.space1 + 2) {
                MarkdownMessageView(text: item.text)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contextMenu {
                        Button {
                            UIPasteboard.general.string = item.text
                            VCHaptics.tap()
                        } label: {
                            Label("复制全文", systemImage: "doc.on.doc")
                        }
                    }

                HStack(spacing: 6) {
                    if let label = item.sourceLabel {
                        Text("来自\(label)")
                    }
                    if let date = item.parsedDate {
                        Text(CompactDateFormat.messageTime(date))
                    }
                }
                .font(.caption2)
                .foregroundStyle(Palette.faint)
            }
            .padding(.vertical, 2)
        }
    }

    // MARK: - 进行中回合

    @ViewBuilder
    private func liveTurnView(_ turn: ChatTurn) -> some View {
        VStack(alignment: .leading, spacing: VCSpace.space3) {
            if let steps = turn.steps, !steps.isEmpty {
                StepsTimelineCard(steps: steps)
            }
            if let partial = turn.partial, !partial.isEmpty {
                StreamingMarkdownView(text: partial)
            } else if turn.pendingCards.isEmpty {
                HStack(spacing: VCSpace.space2) {
                    ProgressView().controlSize(.small).tint(Palette.accent)
                    Text("\(assistantName)正在思考…")
                        .font(.subheadline)
                        .foregroundStyle(Palette.muted)
                }
                .padding(.vertical, VCSpace.space1)
            }

            ForEach(turn.pendingCards) { card in
                ChatApprovalCardView(
                    entry: entry,
                    session: session,
                    owner: owner,
                    card: card
                )
                .id("card:" + card.id)
            }
        }
    }

    // MARK: - 底部队列条 + 胶囊输入框

    private var bottomDock: some View {
        VStack(alignment: .leading, spacing: VCSpace.space2) {
            if !owner.queue.waitingItems.isEmpty {
                queuedDeck
            }

            if !owner.note.isEmpty {
                HStack(spacing: VCSpace.space2) {
                    Image(systemName: "info.circle.fill").font(.caption).foregroundStyle(Palette.waitText)
                    Text(owner.note)
                        .font(.caption)
                        .foregroundStyle(Palette.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, VCSpace.space3)
                .padding(.vertical, 6)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Palette.waitBg.opacity(0.75), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            }

            if owner.chatNeedsReview {
                Button("已核对对话记录，准备发送新请求") {
                    VCHaptics.tap()
                    owner.prepareReviewedRequest()
                }
                .buttonStyle(VCSecondaryButtonStyle(fullWidth: true))
                .disabled(!owner.canWrite)
                .accessibilityIdentifier("native-reviewed-new-request")
            }

            if ChatQueue.textTooLong(owner.draft) {
                Text("每条消息最多 \(ChatQueue.maxTextLength) 字，请缩短或分段发送。")
                    .font(.caption)
                    .foregroundStyle(Palette.dangerText)
                    .padding(.horizontal, VCSpace.space2)
            } else if willQueue {
                Text(waitingForCard
                     ? "有待确认卡片；现在发出的消息会先排队，确认后继续。"
                     : "当前回合进行中；新消息会排在队列里（最多 \(ChatQueue.limit) 条）。")
                    .font(.caption)
                    .foregroundStyle(waitingForCard ? Palette.waitText : Palette.muted)
                    .padding(.horizontal, VCSpace.space2)
            }

            HStack(alignment: .bottom, spacing: VCSpace.space2) {
                TextField("给\(assistantName)发消息…", text: $owner.draft, axis: .vertical)
                    .lineLimit(1...5)
                    .font(.body)
                    .foregroundStyle(Palette.text)
                    .focused($typing)
                    .disabled(!owner.canWrite || !owner.chatStorageReady)
                    .padding(.leading, VCSpace.space4)
                    .padding(.vertical, 11)

                Button {
                    send()
                } label: {
                    Image(systemName: willQueue ? "text.append" : "arrow.up")
                        .font(.subheadline.weight(.bold))
                        .frame(width: 34, height: 34)
                        .foregroundStyle(canSend ? Palette.onInk : Palette.muted)
                        .background(canSend ? Palette.ink : Palette.fill, in: Circle())
                }
                .frame(width: 44, height: 44)
                .disabled(!canSend)
                .accessibilityLabel(willQueue ? "排队发送" : "发送")
                .accessibilityIdentifier("native-send")
            }
            .padding(.trailing, 3)
            .background(Palette.surface, in: RoundedRectangle(cornerRadius: VCRadius.input, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: VCRadius.input, style: .continuous)
                    .strokeBorder(typing ? Palette.accent.opacity(0.6) : Palette.borderStrong, lineWidth: typing ? 1.5 : 1)
            )
            .shadow(color: Color.black.opacity(0.05), radius: 10, y: 3)
        }
        .padding(.horizontal, VCSpace.space3)
        .padding(.top, VCSpace.space2)
        .padding(.bottom, VCSpace.space2)
        .background(
            Palette.bg
                .overlay(alignment: .top) { Divider().overlay(Palette.divider) }
        )
    }

    private var queuedDeck: some View {
        VStack(alignment: .leading, spacing: VCSpace.space2) {
            Button {
                withAnimation(.snappy) { showQueueDrawer.toggle() }
            } label: {
                HStack(spacing: VCSpace.space2) {
                    Image(systemName: "clock.arrow.circlepath")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(owner.queue.held != nil ? Palette.waitText : Palette.accent)
                    Text(owner.queue.held != nil
                         ? "排队已暂停（\(owner.queue.waitingItems.count) 条）"
                         : "排队中（\(owner.queue.waitingItems.count) 条）")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Palette.text)
                    Spacer()
                    Image(systemName: showQueueDrawer ? "chevron.down" : "chevron.up")
                        .font(.caption2)
                        .foregroundStyle(Palette.muted)
                }
                .padding(.horizontal, VCSpace.space3)
                .padding(.vertical, 8)
                .background(Palette.sidebar, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous).strokeBorder(Palette.border))
            }
            .buttonStyle(.plain)

            if showQueueDrawer || owner.queue.held != nil {
                VStack(spacing: VCSpace.space2) {
                    ForEach(Array(owner.queue.waitingItems.enumerated()), id: \.element.id) { idx, item in
                        HStack(alignment: .center, spacing: VCSpace.space2) {
                            Text(item.text)
                                .font(.footnote)
                                .foregroundStyle(Palette.secondary)
                                .lineLimit(2)
                                .frame(maxWidth: .infinity, alignment: .leading)
                            if idx == 0 && owner.queue.held != nil && !owner.turnInProgress {
                                Button("发出") {
                                    VCHaptics.tap()
                                    if let c = session.credential { Task { await owner.sendQueuedNow(entry, c) } }
                                }
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(Palette.accent)
                                .disabled(!owner.canWrite || owner.sending || owner.chatNeedsReview || session.credential == nil)
                                .accessibilityIdentifier("native-queue-send")
                            }
                            Button {
                                VCHaptics.tap()
                                owner.removeQueued(item.id)
                            } label: {
                                Image(systemName: "xmark.circle.fill")
                                    .foregroundStyle(Palette.faint)
                            }
                            .buttonStyle(.plain)
                            .disabled(idx == 0 && owner.sending)
                            .accessibilityLabel("删除排队的消息")
                        }
                        .padding(.horizontal, VCSpace.space3)
                        .padding(.vertical, 8)
                        .background(Palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(Palette.border))
                    }
                }
            }
        }
    }

    private var canSend: Bool {
        guard owner.canWrite, owner.chatStorageReady, !owner.sending,
              !owner.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
        guard !ChatQueue.textTooLong(owner.draft) else { return false }
        if willQueue { return !owner.queue.isFull }
        return !owner.working && !owner.chatNeedsReview
    }

    private func send() {
        guard let credential = session.credential else { return }
        VCHaptics.tap()
        typing = false
        Task { await owner.send(entry, credential) }
    }
}

// MARK: - 共享对话确认卡（对话页与审批页共用）

struct ChatApprovalCardView: View {
    let entry: AssistantEntry
    let session: AssistantSession
    @Bindable var owner: OwnerSession
    let card: ChatCard
    var jumpToChat: (() -> Void)? = nil

    private var locked: Bool {
        owner.working || owner.chatApproval.blocksDecisions || !owner.canWrite || session.credential == nil
    }

    var body: some View {
        ApprovalCardFrame(
            title: "主助理请求确认",
            subtitle: [
                card.categoryLabel,
                card.needsFaceID ? VCCopy.ApprovalRisk.high : VCCopy.ApprovalRisk.normal,
                VCCopy.ApprovalScope.once,
            ].joined(separator: " · "),
            statusText: VCCopy.Status.waiting,
            tainted: card.tainted == true ? "本回合读过外部内容，请仔细核对动作内容是否符合你的本意。" : nil,
            bodyText: card.text
        ) {
            VStack(alignment: .leading, spacing: VCSpace.space2) {
                Text("10 分钟未处理将自动按不同意结束；处理前新发送的消息会排队。")
                    .font(.caption)
                    .foregroundStyle(Palette.muted)

                if owner.chatApproval.active?.cardId == card.id {
                    Text(owner.chatApproval.message)
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(Palette.secondary)
                        .accessibilityIdentifier("native-chat-approval-status")
                    if owner.chatApproval.canCheck || owner.chatApproval.phase == .checking {
                        Button("核对审批状态") { checkDecision() }
                            .buttonStyle(VCSecondaryButtonStyle(fullWidth: true))
                            .disabled(owner.working || !owner.chatApproval.canCheck || !owner.canWrite || session.credential == nil)
                            .accessibilityIdentifier("native-chat-approval-check")
                    }
                }
            }
        } actions: {
            VStack(alignment: .leading, spacing: VCSpace.space2) {
                HStack(spacing: VCSpace.space2 + 2) {
                    Button("不同意") {
                        VCHaptics.warning()
                        decide(approve: false)
                    }
                    .buttonStyle(VCSecondaryButtonStyle(danger: true, fullWidth: true))
                    .disabled(locked)

                    Button {
                        VCHaptics.confirm()
                        decide(approve: true)
                    } label: {
                        HStack(spacing: 6) {
                            if card.needsFaceID { Image(systemName: "faceid") }
                            Text(card.needsFaceID ? "Face ID 同意" : "同意")
                        }
                    }
                    .buttonStyle(VCPrimaryButtonStyle(fullWidth: true))
                    .disabled(locked)
                }

                if card.canAllowTurn {
                    Button {
                        VCHaptics.confirm()
                        decide(approve: true, scope: "turn")
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "faceid")
                            Text("本轮同类允许（最多 \(card.scopeLimits?.maxActions ?? 0) 次）")
                        }
                    }
                    .buttonStyle(VCSecondaryButtonStyle(fullWidth: true))
                    .disabled(locked)

                    Text("仅覆盖本次回合的「\(card.categoryLabel)」类操作，最长 \(((card.scopeLimits?.ttlSeconds ?? 0) + 59) / 60) 分钟，回合结束或读入外部内容立即失效。")
                        .font(.caption2)
                        .foregroundStyle(Palette.muted)
                }

                if let jumpToChat {
                    Button {
                        VCHaptics.tap()
                        jumpToChat()
                    } label: {
                        Label("回到对话查看上下文", systemImage: "bubble.left")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(Palette.accent)
                    }
                    .buttonStyle(.plain)
                    .padding(.top, 2)
                }
            }
        }
    }

    private func decide(approve: Bool, scope: String = "once") {
        guard let credential = session.credential else { return }
        Task {
            await owner.decideCard(entry, credential, card, approve: approve, scope: scope, sessionCurrent: {
                session.credential?.token == credential.token && session.credential?.instanceId == credential.instanceId
            })
        }
    }

    private func checkDecision() {
        guard let credential = session.credential else { return }
        Task {
            await owner.checkCardDecision(entry, credential, sessionCurrent: {
                session.credential?.token == credential.token && session.credential?.instanceId == credential.instanceId
            })
        }
    }
}

// MARK: - 执行步骤折叠条 & 流式文本

struct StepsTimelineCard: View {
    let steps: [ChatStep]
    @State private var expanded = false

    private var currentStep: ChatStep? {
        steps.last(where: \.isRunning) ?? steps.last
    }

    var body: some View {
        VStack(alignment: .leading, spacing: VCSpace.space2) {
            Button {
                withAnimation(.snappy) { expanded.toggle() }
            } label: {
                HStack(spacing: VCSpace.space2) {
                    if let current = currentStep, current.isRunning {
                        ProgressView().controlSize(.mini).tint(Palette.accent)
                    } else {
                        Image(systemName: "sparkles").font(.caption).foregroundStyle(Palette.accent)
                    }
                    Text("执行过程 · \(steps.count) 步")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Palette.secondary)
                        .fixedSize()
                    if !expanded, let current = currentStep {
                        Text(current.summary)
                            .font(.caption)
                            .foregroundStyle(Palette.muted)
                            .lineLimit(1)
                            .truncationMode(.tail)
                    }
                    Spacer(minLength: 4)
                    Image(systemName: "chevron.right")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(Palette.faint)
                        .rotationEffect(.degrees(expanded ? 90 : 0))
                }
                .padding(.horizontal, VCSpace.space3)
                .padding(.vertical, 9)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("执行过程，\(steps.count) 步，\(expanded ? "收起" : "展开")")
            .accessibilityIdentifier("native-turn-steps")

            if expanded {
                Divider().overlay(Palette.divider).padding(.horizontal, VCSpace.space3)
                VStack(alignment: .leading, spacing: VCSpace.space2) {
                    ForEach(steps) { step in
                        HStack(alignment: .firstTextBaseline, spacing: VCSpace.space2) {
                            stepIcon(step).frame(width: 14)
                            Text(step.summary)
                                .font(.caption)
                                .foregroundStyle(Palette.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                            Spacer(minLength: VCSpace.space2)
                            Text(step.statusLabel)
                                .font(.caption2)
                                .foregroundStyle(Palette.faint)
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
                .padding(.horizontal, VCSpace.space3)
                .padding(.bottom, VCSpace.space3)
            }
        }
        .background(Palette.sidebar, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous).strokeBorder(Palette.border))
    }

    @ViewBuilder
    private func stepIcon(_ step: ChatStep) -> some View {
        switch step.status {
        case "running": ProgressView().controlSize(.mini)
        case "succeeded": Image(systemName: "checkmark.circle.fill").font(.caption2).foregroundStyle(Palette.doneText)
        case "failed", "blocked", "timed_out": Image(systemName: "xmark.circle.fill").font(.caption2).foregroundStyle(Palette.dangerText)
        default: Image(systemName: "circle").font(.caption2).foregroundStyle(Palette.faint)
        }
    }
}

struct StreamingMarkdownView: View {
    let text: String
    @State private var shown = 0
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        MarkdownMessageView(text: String(text.prefix(shown)))
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityLabel(text)
            .accessibilityIdentifier("native-streaming-reply")
            .task(id: text) {
                let target = text.count
                if reduceMotion || shown > target {
                    shown = target
                    return
                }
                let frames = 24
                let stride = max(1, (target - shown + frames - 1) / frames)
                while shown < target && !Task.isCancelled {
                    shown = min(target, shown + stride)
                    try? await Task.sleep(for: .milliseconds(22))
                }
            }
    }
}

// MARK: - 聊天搜索弹窗

struct ChatSearchSheet: View {
    let owner: OwnerSession
    @State private var query = ""
    @Environment(\.dismiss) private var dismiss

    private var matches: [ChatItem] {
        let terms = query.split(whereSeparator: \.isWhitespace).map(String.init)
        guard !terms.isEmpty else { return [] }
        return owner.chat.filter { item in
            terms.allSatisfy { item.text.localizedStandardContains($0) }
        }
    }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: VCSpace.space3) {
                Text("仅在本机已载入的 \(owner.chat.count) 条主对话中搜索，不发送查询到服务器。")
                    .font(.caption)
                    .foregroundStyle(Palette.muted)
                    .padding(.horizontal, VCSpace.space1)

                if !query.isEmpty && matches.isEmpty {
                    VStack(spacing: VCSpace.space2) {
                        Image(systemName: "magnifyingglass").font(.title2).foregroundStyle(Palette.faint)
                        Text("没有找到包含「\(query)」的消息")
                            .font(.subheadline)
                            .foregroundStyle(Palette.muted)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, VCSpace.space8)
                }

                ForEach(Array(matches.enumerated()), id: \.offset) { _, item in
                    VStack(alignment: .leading, spacing: VCSpace.space1) {
                        HStack {
                            Text(item.isMine ? "你" + (item.sourceLabel.map { " · \($0)" } ?? "") : "助理")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(item.isMine ? Palette.accent : Palette.muted)
                            Spacer()
                            if let d = item.parsedDate {
                                Text(d.formatted(date: .abbreviated, time: .shortened))
                                    .font(.caption2)
                                    .foregroundStyle(Palette.faint)
                            }
                        }
                        Text(item.text)
                            .font(.subheadline)
                            .foregroundStyle(Palette.text)
                            .lineLimit(6)
                            .textSelection(.enabled)
                    }
                    .vcCard(padding: VCSpace.space3)
                }
            }
            .padding(VCSpace.space4)
        }
        .background(Palette.bg)
        .navigationTitle(VCCopy.Nav.search)
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always), prompt: "搜索主对话内容")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) { Button("完成") { dismiss() } }
        }
    }
}
