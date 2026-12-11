import MobileCore
import PhotosUI
import SwiftUI
import UniformTypeIdentifiers

/// ADR-036 统一实时对话页（支持语音口述、照片/文件上传、交付物原生预览、离线队列与同步体素史莱姆）。
struct ConversationDetailView: View {
    @ObservedObject var store: WorkspaceStore
    let conversation: ConversationItem
    var threadId: String? = nil
    var rootMessage: V2Message? = nil
    var focusMessageId: String? = nil

    @State private var draft: String = ""
    @State private var replyTarget: V2Message?
    @State private var activeThreadRoot: V2Message?
    @State private var showChannelInfo: Bool = false
    @State private var rejectTargetApproval: V2Approval?
    @State private var rejectReason: String = ""

    // Voice Dictation & Attachments (Block 2)
    @StateObject private var speech = SpeechInputController()
    @State private var showPhotoPicker: Bool = false
    @State private var showFileImporter: Bool = false
    @State private var pickedPhotoItem: PhotosPickerItem?
    @State private var pendingAttachments: [V2AttachmentRef] = []
    @State private var isUploadingAttachment: Bool = false

    @FocusState private var composerFocused: Bool

    private var messageKey: String {
        if let tid = threadId, !tid.isEmpty {
            return "\(conversation.id)#\(tid)"
        }
        return conversation.id
    }

    private var messages: [V2Message] {
        store.messagesByChannel[messageKey] ?? []
    }

    private var hasFocusedMessage: Bool {
        guard let focusMessageId else { return false }
        return messages.contains { $0.id == focusMessageId }
    }

    private var channelApprovals: [V2Approval] {
        guard threadId == nil else { return [] }
        return store.approvals.filter { $0.channelId == conversation.id && $0.isPending }
    }

    private var activeMentionCandidates: [MentionCandidate] {
        guard let active = MentionParser.activeQuery(in: draft) else { return [] }
        return MentionParser.candidates(
            query: active.query,
            members: store.conversations.members,
            agents: store.conversations.agents,
            excludingUserId: store.myUserId
        )
    }

    private var liveSubtitle: String {
        if let tid = threadId, !tid.isEmpty {
            return "线程回复 · \(conversation.title)"
        }
        if let tool = store.toolHintByChannel[conversation.id], !tool.isEmpty {
            return tool
        }
        if let typing = store.typingHintByChannel[conversation.id], !typing.isEmpty {
            return typing
        }
        if conversation.isBusy {
            return conversation.busyDetail ?? "正在思考…"
        }
        if !conversation.subtitle.isEmpty {
            return conversation.subtitle
        }
        switch conversation.kind {
        case .channel: return conversation.isPrivateChannel ? "私有频道" : "公开频道"
        case .personDM: return "团队成员私聊"
        case .privateAssistant: return "私人助理 · 仅你可见"
        case .agentDM: return store.isPersonalWorkspace ? "AI 专员" : "团队共享 AI 专员"
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            if store.isOfflineMode {
                OfflineStatusPill(
                    isOffline: true,
                    lastSyncedAt: store.lastSyncedAt,
                    pendingCount: store.pendingOutbox.count,
                    onRetry: {
                        Task {
                            await store.refreshAll()
                            await store.flushPendingOutbox()
                        }
                    }
                )
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
            }

            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 10) {
                        if let root = rootMessage {
                            threadRootBanner(root)
                                .id(root.id)
                        }

                        if let tid = threadId, !tid.isEmpty, conversation.kind == .channel {
                            GoalPanelView(store: store, threadId: tid)
                        }

                        if messages.isEmpty && !store.loadingChannelIds.contains(messageKey) {
                            emptyConversationView
                        }

                        ForEach(Array(messages.enumerated()), id: \.element.id) { index, msg in
                            let prev = index > 0 ? messages[index - 1] : nil
                            let grouped = isGroupedWithPrevious(msg, previous: prev)
                            MessageRowView(
                                store: store,
                                conversation: conversation,
                                message: msg,
                                isGrouped: grouped,
                                inThread: threadId != nil,
                                onReply: {
                                    replyTarget = msg
                                    composerFocused = true
                                },
                                onOpenThread: {
                                    activeThreadRoot = msg
                                },
                                onOpenAttachment: { att in
                                    store.activeDocumentRequest = V2DocumentRequest(
                                        kind: .artifact,
                                        id: att.id,
                                        titleHint: att.name
                                    )
                                },
                                onOpenProxySource: proxySource(for: msg).map { source in
                                    { withAnimation { proxy.scrollTo(source, anchor: .center) } }
                                },
                                onToggleReaction: { emoji in
                                    Task {
                                        await store.toggleReaction(
                                            channelId: conversation.id,
                                            messageId: msg.id,
                                            reaction: emoji,
                                            threadId: threadId ?? ""
                                        )
                                    }
                                }
                            )
                            .background(msg.id == focusMessageId ? Palette.accent.opacity(0.08) : .clear)
                            .id(msg.id)
                        }

                        // Inline pending approvals for this conversation
                        ForEach(channelApprovals) { approval in
                            let ag = store.agent(for: approval.agentId)
                            InlineApprovalCard(
                                approval: approval,
                                agentName: ag?.name ?? "专员",
                                agentAppearance: ag?.appearance,
                                isPrivateAssistant: ag?.isPrivateAssistant ?? false,
                                isDeciding: store.decidingApprovalIds.contains(approval.id),
                                onApprove: {
                                    Task { await store.decideApproval(approval, approve: true) }
                                },
                                onReject: {
                                    rejectTargetApproval = approval
                                    rejectReason = ""
                                }
                            )
                            .id("approval-\(approval.id)")
                        }

                        if let statusLine = store.toolHintByChannel[conversation.id] ?? store.typingHintByChannel[conversation.id] {
                            HStack(spacing: 8) {
                                ProgressView().controlSize(.mini)
                                Text(statusLine)
                                    .font(.system(size: 13))
                                    .foregroundStyle(Palette.inkMuted)
                            }
                            .padding(.horizontal, 16)
                            .padding(.vertical, 6)
                            .id("typing-indicator")
                        }

                        Color.clear.frame(height: 6).id("bottom-anchor")
                    }
                    .padding(.vertical, 12)
                }
                .scrollDismissesKeyboard(.interactively)
                .background(Palette.bg)
                .onChange(of: messages.count) { _, _ in
                    guard focusMessageId == nil else { return }
                    withAnimation(.easeOut(duration: 0.2)) {
                        proxy.scrollTo("bottom-anchor", anchor: .bottom)
                    }
                }
                .onAppear {
                    if focusMessageId == nil { proxy.scrollTo("bottom-anchor", anchor: .bottom) }
                }
                .onChange(of: hasFocusedMessage, initial: true) { _, visible in
                    if visible, let focusMessageId { proxy.scrollTo(focusMessageId, anchor: .center) }
                }
            }

            composerArea
        }
        .background(Palette.bg.ignoresSafeArea())
        .navigationBarTitleDisplayMode(.inline)
        .toolbarBackground(.visible, for: .navigationBar)
        .toolbar(.hidden, for: .tabBar)
        .toolbar {
            ToolbarItem(placement: .principal) {
                VStack(spacing: 1) {
                    Text(threadId != nil ? "线程" : (conversation.kind == .channel ? "# \(conversation.title)" : conversation.title))
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                        .lineLimit(1)
                    Text(liveSubtitle)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(
                            store.toolHintByChannel[conversation.id] != nil || store.typingHintByChannel[conversation.id] != nil
                                ? Palette.accent
                                : Palette.inkMuted
                        )
                        .lineLimit(1)
                }
            }

            if threadId == nil {
                ToolbarItem(placement: .topBarTrailing) {
                    HStack(spacing: 8) {
                        if conversation.kind == .privateAssistant,
                           store.isOwner,
                           (!store.readyHarnesses.isEmpty || store.mainHarness != "vortocode")
                        {
                            Menu {
                                Button {
                                    Task { await store.switchMainHarness(to: "vortocode") }
                                } label: {
                                    Label(
                                        "VortoOne 原生",
                                        systemImage: store.mainHarness == "vortocode" ? "checkmark" : "sparkles"
                                    )
                                }
                                ForEach(store.readyHarnesses) { harness in
                                    Button {
                                        Task { await store.switchMainHarness(to: harness.id) }
                                    } label: {
                                        Label(
                                            harness.name,
                                            systemImage: store.mainHarness == harness.id ? "checkmark" : "terminal"
                                        )
                                    }
                                }
                                if let sess = store.activeMainHarnessSession, sess.active {
                                    Divider()
                                    Button(role: .destructive) {
                                        Task { await store.resetMainHarnessSession(harnessId: store.mainHarness) }
                                    } label: {
                                        Label(
                                            "重置持久会话（已连续 \(sess.turns) 轮）",
                                            systemImage: "arrow.counterclockwise"
                                        )
                                    }
                                }
                            } label: {
                                HStack(spacing: 4) {
                                    let activeTurns = store.activeMainHarnessSession?.active == true
                                        ? (store.activeMainHarnessSession?.turns ?? 0)
                                        : 0
                                    Text(
                                        activeTurns > 0
                                            ? "\(V2HarnessItem.shortName(for: store.mainHarness)) · \(activeTurns)"
                                            : V2HarnessItem.shortName(for: store.mainHarness)
                                    )
                                        .font(.system(size: 12, weight: .semibold))
                                        .lineLimit(1)
                                    Image(systemName: "chevron.down")
                                        .font(.system(size: 9, weight: .semibold))
                                }
                                .foregroundStyle(store.mainHarness == "vortocode" ? Palette.ink : Palette.accent)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 4)
                                .background(
                                    Capsule().fill(
                                        store.mainHarness == "vortocode"
                                            ? Palette.sidebar
                                            : Palette.accent.opacity(0.14)
                                    )
                                )
                            }
                            .disabled(store.isSwitchingMainHarness)
                        }

                        Button {
                            showChannelInfo = true
                        } label: {
                            Image(systemName: "info.circle")
                                .font(.system(size: 16))
                        }
                    }
                }
            }
        }
        .task(id: "\(messageKey)#\(focusMessageId ?? "")") {
            await store.loadMessages(channelId: conversation.id, threadId: threadId ?? "", focusMessageId: focusMessageId)
        }
        .onDisappear {
            speech.stop()
        }
        .photosPicker(isPresented: $showPhotoPicker, selection: $pickedPhotoItem, matching: .images)
        .onChange(of: pickedPhotoItem) { _, newItem in
            guard let newItem else { return }
            pickedPhotoItem = nil
            Task { await handlePickedPhoto(newItem) }
        }
        .fileImporter(
            isPresented: $showFileImporter,
            allowedContentTypes: [.pdf, .plainText, .commaSeparatedText, .json, .image, .data],
            allowsMultipleSelection: false
        ) { result in
            Task { await handleImportedFile(result) }
        }
        .navigationDestination(item: $activeThreadRoot) { root in
            ConversationDetailView(
                store: store,
                conversation: conversation,
                threadId: root.threadId ?? root.id,
                rootMessage: root
            )
        }
        .sheet(isPresented: $showChannelInfo) {
            ConversationInfoSheet(store: store, conversation: conversation)
        }
        .sheet(item: $rejectTargetApproval) { item in
            ApprovalRejectReasonSheet(
                title: item.title,
                reason: $rejectReason,
                onConfirm: {
                    let chosen = item
                    let text = rejectReason.trimmingCharacters(in: .whitespacesAndNewlines)
                    rejectTargetApproval = nil
                    Task { await store.decideApproval(chosen, approve: false, reason: text.isEmpty ? nil : text) }
                }
            )
        }
    }

    // MARK: - Composer, Attachments & Voice Dictation

    private var composerArea: some View {
        VStack(spacing: 0) {
            // @Mention Autocomplete Tray
            if !activeMentionCandidates.isEmpty {
                Divider()
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(activeMentionCandidates.prefix(8)) { candidate in
                            let ag = candidate.isAgent ? store.conversations.agents.first { "agent:\($0.id)" == candidate.id } : nil
                            Button {
                                draft = MentionParser.insert(candidate, into: draft)
                                Haptics.light()
                            } label: {
                                HStack(spacing: 6) {
                                    if candidate.isAgent {
                                        AgentAvatarBadge(
                                            name: candidate.name,
                                            isPrivateAssistant: ag?.isPrivateAssistant ?? false,
                                            appearance: ag?.appearance,
                                            size: 22
                                        )
                                    } else {
                                        PersonAvatar(name: candidate.name, size: 22)
                                    }
                                    VStack(alignment: .leading, spacing: 0) {
                                        Text(candidate.name)
                                            .font(.system(size: 12, weight: .semibold))
                                            .foregroundStyle(Palette.ink)
                                        Text("@\(candidate.handle)")
                                            .font(.system(size: 10))
                                            .foregroundStyle(Palette.inkMuted)
                                    }
                                }
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(
                                    Capsule(style: .continuous)
                                        .fill(Palette.surface)
                                        .overlay(Capsule().strokeBorder(Palette.line, lineWidth: 1))
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                }
                .background(Palette.bg)
            }

            // Active Speech Recognition Banner
            if speech.isRecording || speech.errorMessage != nil {
                Divider()
                HStack(spacing: 8) {
                    if speech.isRecording {
                        Circle()
                            .fill(Palette.dangerText)
                            .frame(width: 8, height: 8)
                        Text("正在本地听写，说完点击停止即可发送…")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(Palette.ink)
                    } else if let err = speech.errorMessage {
                        Image(systemName: "mic.slash")
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.warnText)
                        Text(err)
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)
                            .lineLimit(1)
                    }
                    Spacer()
                    if speech.isRecording {
                        Button("完成") {
                            speech.stop()
                        }
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Palette.accent)
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 7)
                .background(Palette.sidebar)
            }

            // Pending Uploaded Attachments Strip
            if !pendingAttachments.isEmpty || isUploadingAttachment {
                Divider()
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        if isUploadingAttachment {
                            HStack(spacing: 6) {
                                ProgressView().controlSize(.mini)
                                Text("上传附件中…")
                                    .font(.system(size: 12))
                                    .foregroundStyle(Palette.inkMuted)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(Capsule().fill(Palette.surfaceMuted))
                        }
                        ForEach(pendingAttachments) { att in
                            HStack(spacing: 6) {
                                Image(systemName: att.isImage ? "photo" : "doc.fill")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(Palette.accent)
                                Text(att.name)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(Palette.ink)
                                    .lineLimit(1)
                                Button {
                                    pendingAttachments.removeAll { $0.id == att.id }
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.system(size: 13))
                                        .foregroundStyle(Palette.inkMuted)
                                }
                                .buttonStyle(.plain)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(Palette.surface)
                                    .overlay(Capsule().strokeBorder(Palette.border, lineWidth: 1))
                            )
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 7)
                }
                .background(Palette.bg)
            }

            // Active Reply Preview
            if let reply = replyTarget {
                Divider()
                HStack(spacing: 8) {
                    Rectangle()
                        .fill(Palette.accent)
                        .frame(width: 3, height: 28)
                        .clipShape(Capsule())
                    VStack(alignment: .leading, spacing: 1) {
                        Text("回复 \(authorDisplayName(for: reply))")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(Palette.accent)
                        Text(reply.body)
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)
                            .lineLimit(1)
                    }
                    Spacer()
                    Button {
                        replyTarget = nil
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundStyle(Palette.inkMuted)
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 7)
                .background(Palette.surfaceMuted.opacity(0.6))
            }

            Divider()

            HStack(alignment: .bottom, spacing: 8) {
                // Attachment & @Mention Actions Menu
                Menu {
                    if store.isOwner {
                        Button {
                            showPhotoPicker = true
                        } label: {
                            Label("发送照片", systemImage: "photo.on.rectangle")
                        }
                        Button {
                            showFileImporter = true
                        } label: {
                            Label("选择文件（PDF / 文档）", systemImage: "doc.badge.plus")
                        }
                    }
                    if conversation.kind == .channel {
                        Button {
                            insertAtMention()
                        } label: {
                            Label("提及同事或 AI (@)", systemImage: "at")
                        }
                    }
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(Palette.inkMuted)
                        .frame(width: 34, height: 34)
                        .background(Circle().fill(Palette.surfaceMuted))
                }
                .accessibilityIdentifier("chat.attachButton")

                TextField(composerPlaceholder, text: $draft, axis: .vertical)
                    .lineLimit(1...5)
                    .font(.system(size: 15))
                    .focused($composerFocused)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 9)
                    .background(
                        RoundedRectangle(cornerRadius: 20, style: .continuous)
                            .fill(Palette.surface)
                            .overlay(
                                RoundedRectangle(cornerRadius: 20, style: .continuous)
                                    .strokeBorder(Palette.line, lineWidth: 1)
                            )
                    )
                    .accessibilityIdentifier("chat.composerField")

                // On-device Voice Dictation Button
                Button {
                    Haptics.light()
                    speech.toggle(currentText: draft) { updated in
                        draft = updated
                    }
                } label: {
                    Image(systemName: speech.isRecording ? "stop.fill" : "mic.fill")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(speech.isRecording ? .white : Palette.inkMuted)
                        .frame(width: 34, height: 34)
                        .background(
                            Circle().fill(speech.isRecording ? Palette.dangerText : Palette.surfaceMuted)
                        )
                }
                .buttonStyle(.plain)
                .accessibilityIdentifier("chat.voiceButton")

                let canSend = (!draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !pendingAttachments.isEmpty) && !isUploadingAttachment
                Button {
                    sendCurrentDraft()
                } label: {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 15, weight: .bold))
                        .foregroundStyle(.white)
                        .frame(width: 34, height: 34)
                        .background(
                            Circle().fill(canSend ? Palette.accent : Palette.inkMuted.opacity(0.3))
                        )
                }
                .disabled(!canSend)
                .accessibilityIdentifier("chat.sendButton")
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(Palette.bg)
        }
    }

    private func insertAtMention() {
        if draft.isEmpty || draft.last?.isWhitespace == true {
            draft += "@"
        } else {
            draft += " @"
        }
        composerFocused = true
    }

    private func handlePickedPhoto(_ item: PhotosPickerItem) async {
        isUploadingAttachment = true
        defer { isUploadingAttachment = false }
        guard let rawData = try? await item.loadTransferable(type: Data.self), !rawData.isEmpty else {
            return
        }
        // Normalize to JPEG so PNG/HEIC from Photos uploads smoothly under 8 MB
        let uploadData: Data
        let filename: String
        let mime: String
        if let uiImage = UIImage(data: rawData), let jpeg = uiImage.jpegData(compressionQuality: 0.82) {
            uploadData = jpeg
            filename = "photo-\(Int(Date().timeIntervalSince1970)).jpg"
            mime = "image/jpeg"
        } else {
            uploadData = rawData
            filename = "photo-\(Int(Date().timeIntervalSince1970)).png"
            mime = "image/png"
        }
        if let uploaded = await store.uploadAttachment(
            filename: filename,
            mimeType: mime,
            data: uploadData,
            channelId: conversation.id
        ) {
            pendingAttachments.append(uploaded)
            Haptics.success()
        }
    }

    private func handleImportedFile(_ result: Result<[URL], Error>) async {
        guard case .success(let urls) = result, let url = urls.first else { return }
        isUploadingAttachment = true
        defer { isUploadingAttachment = false }

        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        guard let data = try? Data(contentsOf: url), !data.isEmpty else {
            store.bannerError = "无法读取所选文件"
            return
        }
        let filename = url.lastPathComponent.isEmpty ? "file.bin" : url.lastPathComponent
        let mime = UTType(filenameExtension: url.pathExtension)?.preferredMIMEType ?? "application/octet-stream"
        if let uploaded = await store.uploadAttachment(
            filename: filename,
            mimeType: mime,
            data: data,
            channelId: conversation.id
        ) {
            pendingAttachments.append(uploaded)
            Haptics.success()
        }
    }

    private var composerPlaceholder: String {
        if threadId != nil { return "在线程中回复…" }
        switch conversation.kind {
        case .channel: return "在 #\(conversation.title) 发消息，可语音或 @ 呼叫…"
        case .personDM: return "给 \(conversation.title) 发消息…"
        case .privateAssistant, .agentDM: return "给 \(conversation.title) 发消息、语音或发文件…"
        }
    }

    private func sendCurrentDraft() {
        speech.stop()
        let text = draft
        let reply = replyTarget?.id
        let atts = pendingAttachments
        draft = ""
        replyTarget = nil
        pendingAttachments = []
        Task {
            await store.sendMessage(
                channelId: conversation.id,
                body: text,
                replyTo: reply,
                threadId: threadId,
                attachments: atts
            )
        }
    }

    private func isGroupedWithPrevious(_ current: V2Message, previous: V2Message?) -> Bool {
        guard let previous else { return false }
        guard current.author == previous.author else { return false }
        guard let d1 = previous.parsedDate, let d2 = current.parsedDate else { return false }
        return abs(d2.timeIntervalSince(d1)) < 300
    }

    private func authorDisplayName(for msg: V2Message) -> String {
        if let proxy = msg.personalProxy {
            let name = proxy.onBehalfOfName ?? store.memberName(for: proxy.onBehalfOfUserId)
            return "\(name) 的个人助理 · 代理回复"
        }
        if msg.isAgent {
            return store.agent(for: msg.author.id)?.name ?? conversation.title
        }
        return store.memberName(for: msg.author.id)
    }

    private func proxySource(for msg: V2Message) -> String? {
        guard let source = msg.personalProxy?.sourceMessageId,
              source == rootMessage?.id || messages.contains(where: { $0.id == source })
        else { return nil }
        return source
    }

    private func threadRootBanner(_ root: V2Message) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text(authorDisplayName(for: root))
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(Palette.ink)
                if let dt = root.parsedDate {
                    Text(CompactDateFormat.short(dt))
                        .font(.system(size: 11))
                        .foregroundStyle(Palette.inkMuted)
                }
            }
            Text(root.body)
                .font(.system(size: 14))
                .foregroundStyle(Palette.ink)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Palette.surfaceMuted)
        )
        .padding(.horizontal, 16)
    }

    private var emptyConversationView: some View {
        VStack(spacing: 10) {
            switch conversation.kind {
            case .privateAssistant:
                SlimeAvatar(mood: .idle, appearance: conversation.appearance, size: 54, framed: true)
            case .agentDM:
                AgentAvatarBadge(name: conversation.title, appearance: conversation.appearance, size: 54)
            case .personDM:
                PersonAvatar(name: conversation.title, online: true, size: 54)
            case .channel:
                ChannelIconBadge(isPrivate: conversation.isPrivateChannel, size: 54)
            }
            Text(conversation.kind == .channel ? "欢迎来到 #\(conversation.title)" : conversation.title)
                .font(.system(size: 17, weight: .semibold))
                .foregroundStyle(Palette.ink)
            Text(conversation.subtitle.isEmpty ? "发一条消息、语音或文件开始协作吧" : conversation.subtitle)
                .font(.system(size: 14))
                .foregroundStyle(Palette.inkMuted)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 32)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 48)
    }
}

// MARK: - Single Message Row

private struct MessageRowView: View {
    @ObservedObject var store: WorkspaceStore
    let conversation: ConversationItem
    let message: V2Message
    let isGrouped: Bool
    let inThread: Bool
    let onReply: () -> Void
    let onOpenThread: () -> Void
    let onOpenAttachment: (V2AttachmentRef) -> Void
    let onOpenProxySource: (() -> Void)?
    let onToggleReaction: (String) -> Void

    @Environment(\.colorScheme) private var scheme

    private var isMine: Bool {
        !message.isAgent && message.author.id == store.myUserId
    }

    private var isOutboxQueued: Bool {
        if case .bool(true) = message.meta?["outbox"] { return true }
        return false
    }

    private var authorAgent: V2Agent? {
        message.isAgent ? store.agent(for: message.author.id) : nil
    }

    private var authorName: String {
        if let proxy = message.personalProxy {
            let name = proxy.onBehalfOfName ?? store.memberName(for: proxy.onBehalfOfUserId)
            return "\(name) 的个人助理"
        }
        if message.isAgent {
            return authorAgent?.name ?? conversation.title
        }
        return store.memberName(for: message.author.id)
    }

    var body: some View {
        let parsed = V2MessageAttachmentParser.parse(message.body)
        if isMine && conversation.kind != .channel {
            ownRightAlignedRow(cleanBody: parsed.cleanBody, attachments: parsed.attachments)
        } else {
            leftAlignedImRow(cleanBody: parsed.cleanBody, attachments: parsed.attachments)
        }
    }

    private func ownRightAlignedRow(cleanBody: String, attachments: [V2AttachmentRef]) -> some View {
        VStack(alignment: .trailing, spacing: 5) {
            if let preview = message.replyPreviewText, !preview.isEmpty {
                Text("回复：\(preview)")
                    .font(.system(size: 11))
                    .foregroundStyle(Palette.inkMuted)
                    .lineLimit(1)
                    .padding(.horizontal, 10)
            }

            if !cleanBody.isEmpty {
                Text(cleanBody)
                    .font(.system(size: 15))
                    .foregroundStyle(Palette.ink)
                    .textSelection(.enabled)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .background(
                        RoundedRectangle(cornerRadius: 18, style: .continuous)
                            .fill(scheme == .dark ? Color(red: 0.14, green: 0.27, blue: 0.45) : Color(red: 0.89, green: 0.94, blue: 1.0))
                    )
                    .contextMenu { messageContextMenu }
            }

            if !attachments.isEmpty {
                attachmentsStack(attachments, alignment: .trailing)
            }

            reactionsRow(alignment: .trailing)

            HStack(spacing: 4) {
                if isOutboxQueued {
                    Label("离线待发送", systemImage: "clock.arrow.circlepath")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(Palette.warnText)
                } else if let dt = message.parsedDate {
                    Text(CompactDateFormat.short(dt))
                        .font(.system(size: 10))
                        .foregroundStyle(Palette.inkMuted.opacity(0.8))
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
        .padding(.leading, 56)
        .padding(.trailing, 16)
    }

    private func leftAlignedImRow(cleanBody: String, attachments: [V2AttachmentRef]) -> some View {
        HStack(alignment: .top, spacing: 10) {
            if !isGrouped {
                if message.isAgent {
                    AgentAvatarBadge(
                        name: authorName,
                        isPrivateAssistant: authorAgent?.isPrivateAssistant ?? (conversation.kind == .privateAssistant && message.author.id == conversation.peerId),
                        appearance: authorAgent?.appearance ?? conversation.appearance,
                        size: 34
                    )
                } else {
                    PersonAvatar(name: authorName, online: false, size: 34)
                }
            } else {
                Color.clear.frame(width: 34)
            }

            VStack(alignment: .leading, spacing: 5) {
                if !isGrouped {
                    HStack(spacing: 6) {
                        Text(authorName)
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(isMine ? Palette.accent : Palette.ink)
                        if message.personalProxy != nil {
                            SectionTagPill(text: "代理回复", tint: Palette.accent)
                        } else if message.isAgent {
                            let tag = authorAgent?.isPrivateAssistant == true ? "私人助理" : (authorAgent?.role.isEmpty == false ? authorAgent!.role : "AI")
                            SectionTagPill(text: tag, tint: Palette.accent)
                        }
                        if isOutboxQueued {
                            SectionTagPill(text: "待发送", tint: Palette.warnText)
                        } else if let dt = message.parsedDate {
                            Text(CompactDateFormat.short(dt))
                                .font(.system(size: 11))
                                .foregroundStyle(Palette.inkMuted)
                        }
                    }
                }

                if let preview = message.replyPreviewText, !preview.isEmpty {
                    HStack(spacing: 6) {
                        Rectangle()
                            .fill(Palette.accent.opacity(0.5))
                            .frame(width: 2.5, height: 16)
                            .clipShape(Capsule())
                        Text(preview)
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)
                            .lineLimit(1)
                    }
                }

                if !cleanBody.isEmpty {
                    Group {
                        if message.isAgent {
                            MarkdownMessageView(text: cleanBody)
                        } else {
                            Text(cleanBody)
                                .font(.system(size: 15))
                                .foregroundStyle(Palette.ink)
                                .textSelection(.enabled)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .contextMenu { messageContextMenu }
                }

                if let onOpenProxySource {
                    Button("查看来源", action: onOpenProxySource)
                        .font(.system(size: 12, weight: .semibold))
                        .buttonStyle(.plain)
                        .foregroundStyle(Palette.accent)
                }

                if !attachments.isEmpty {
                    attachmentsStack(attachments, alignment: .leading)
                }

                if let card = message.discussionCard {
                    DiscussionCardView(store: store, channelId: message.channelId, card: card)
                }

                if let goalCard = message.goalCard {
                    GoalCardView(store: store, card: goalCard)
                }

                reactionsRow(alignment: .leading)

                if !inThread && conversation.kind == .channel && message.threadReplyCount > 0 {
                    Button(action: onOpenThread) {
                        HStack(spacing: 5) {
                            Image(systemName: "bubble.left.and.bubble.right")
                                .font(.system(size: 11, weight: .semibold))
                            Text("\(message.threadReplyCount) 条线程回复")
                                .font(.system(size: 12, weight: .semibold))
                            Image(systemName: "chevron.right")
                                .font(.system(size: 10, weight: .bold))
                        }
                        .foregroundStyle(Palette.accent)
                        .padding(.top, 2)
                    }
                    .buttonStyle(.plain)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.horizontal, 16)
    }

    private func attachmentsStack(_ items: [V2AttachmentRef], alignment: HorizontalAlignment) -> some View {
        VStack(alignment: alignment, spacing: 6) {
            ForEach(items) { att in
                Button {
                    onOpenAttachment(att)
                } label: {
                    HStack(spacing: 9) {
                        Image(systemName: att.isImage ? "photo.fill" : "doc.text.fill")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(Palette.accent)
                            .frame(width: 30, height: 30)
                            .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Palette.accentSoft))
                        VStack(alignment: .leading, spacing: 1) {
                            Text(att.name)
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(Palette.ink)
                                .lineLimit(1)
                            Text("点击在手机直接预览")
                                .font(.system(size: 11))
                                .foregroundStyle(Palette.inkMuted)
                        }
                        Image(systemName: "chevron.right")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(Palette.inkMuted.opacity(0.6))
                    }
                    .padding(.horizontal, 11)
                    .padding(.vertical, 8)
                    .background(
                        RoundedRectangle(cornerRadius: 13, style: .continuous)
                            .fill(Palette.surface)
                            .overlay(
                                RoundedRectangle(cornerRadius: 13, style: .continuous)
                                    .strokeBorder(Palette.border, lineWidth: 1)
                            )
                    )
                }
                .buttonStyle(.plain)
            }
        }
    }

    @ViewBuilder
    private func reactionsRow(alignment: HorizontalAlignment) -> some View {
        if let reactions = message.reactions, !reactions.isEmpty {
            HStack(spacing: 6) {
                if alignment == .trailing { Spacer() }
                ForEach(reactions) { r in
                    let mine = r.reacted(by: store.myUserId)
                    Button {
                        onToggleReaction(r.reaction)
                    } label: {
                        HStack(spacing: 3) {
                            Text(r.reaction)
                                .font(.system(size: 12))
                            Text("\(r.count)")
                                .font(.system(size: 11, weight: .semibold).monospacedDigit())
                                .foregroundStyle(mine ? Palette.accent : Palette.inkMuted)
                        }
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(
                            Capsule(style: .continuous)
                                .fill(mine ? Palette.accentSoft : Palette.surfaceMuted)
                                .overlay(
                                    Capsule().strokeBorder(mine ? Palette.accent.opacity(0.4) : Color.clear, lineWidth: 1)
                                )
                        )
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.top, 2)
        }
    }

    @ViewBuilder
    private var messageContextMenu: some View {
        Section("快捷回应") {
            ForEach(["👍", "🎉", "👀", "❤️"], id: \.self) { emoji in
                Button("回应 \(emoji)") { onToggleReaction(emoji) }
            }
        }
        Button {
            onReply()
        } label: {
            Label("引用回复", systemImage: "arrowshape.turn.up.left")
        }
        if !inThread && conversation.kind == .channel {
            Button {
                onOpenThread()
            } label: {
                Label("在线程中回复", systemImage: "bubble.left.and.bubble.right")
            }
        }
        if conversation.kind == .channel {
            let handoffTargets = store.conversations.agents.filter {
                !$0.isPrivateAssistant && $0.id != message.author.id && !$0.handle.isEmpty
            }
            if !handoffTargets.isEmpty {
                Menu {
                    ForEach(handoffTargets) { target in
                        Button {
                            let body = "@\(target.handle) 请对上面 \(authorName) 的内容进行独立交叉审查，指出潜在问题与改进建议。"
                            Task {
                                await store.sendMessage(
                                    channelId: conversation.id,
                                    body: body,
                                    replyTo: message.id,
                                    threadId: message.threadId
                                )
                            }
                        } label: {
                            Label("\(target.name) (@\(target.handle))", systemImage: "arrow.triangle.branch")
                        }
                    }
                } label: {
                    Label("转交专员审查", systemImage: "arrow.triangle.2.circlepath")
                }
            }
        }
        Button {
            UIPasteboard.general.string = message.body
            Haptics.light()
        } label: {
            Label("复制文字", systemImage: "doc.on.doc")
        }
    }
}

// MARK: - Inline Hardware-Signed Approval Card

struct InlineApprovalCard: View {
    let approval: V2Approval
    let agentName: String
    var agentAppearance: V2AgentAppearance? = nil
    var isPrivateAssistant: Bool = false
    let isDeciding: Bool
    let onApprove: () -> Void
    let onReject: () -> Void

    @State private var showParams: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                AgentAvatarBadge(
                    name: agentName,
                    isPrivateAssistant: isPrivateAssistant,
                    appearance: agentAppearance,
                    size: 28
                )
                VStack(alignment: .leading, spacing: 1) {
                    Text(approval.title.isEmpty ? approval.tool : approval.title)
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                    Text("\(agentName) · \(approval.tool)")
                        .font(.system(size: 11))
                        .foregroundStyle(Palette.inkMuted)
                }
                Spacer()
                Text(approval.requiresComputerOnly ? "需电脑批准" : "等你拍板")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Palette.warnText)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(Palette.warnBg))
            }

            if !approval.detail.isEmpty {
                Text(approval.detail)
                    .font(.system(size: 13))
                    .foregroundStyle(Palette.ink)
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(Palette.surfaceMuted)
                    )
            }

            if !approval.formattedParams.isEmpty {
                DisclosureGroup("查看完整参数", isExpanded: $showParams) {
                    Text(approval.formattedParams)
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(Palette.inkMuted)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.top, 4)
                }
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(Palette.inkMuted)
            }

            if approval.requiresComputerOnly {
                Text("该操作涉及高风险或本机权限，请在电脑端 VortoOne 确认。")
                    .font(.system(size: 12))
                    .foregroundStyle(Palette.inkMuted)
            } else {
                HStack(spacing: 10) {
                    Button(action: onReject) {
                        Text("不执行")
                            .font(.system(size: 14, weight: .semibold))
                            .frame(maxWidth: .infinity)
                            .frame(height: 40)
                            .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Palette.dangerBg))
                            .foregroundStyle(Palette.dangerText)
                    }
                    .disabled(isDeciding)

                    Button(action: onApprove) {
                        HStack(spacing: 5) {
                            if isDeciding {
                                ProgressView().tint(Palette.bg).controlSize(.small)
                            } else {
                                Image(systemName: "faceid")
                                    .font(.system(size: 14, weight: .semibold))
                            }
                            Text("批准这一次")
                                .font(.system(size: 14, weight: .semibold))
                        }
                        .frame(maxWidth: .infinity)
                        .frame(height: 40)
                        .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Palette.ink))
                        .foregroundStyle(Palette.bg)
                    }
                    .disabled(isDeciding)
                }
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Palette.surface)
                .overlay(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .strokeBorder(Palette.warnText.opacity(0.35), lineWidth: 1)
                )
        )
        .padding(.horizontal, 16)
    }
}

// MARK: - Reject Reason Sheet

struct ApprovalRejectReasonSheet: View {
    let title: String
    @Binding var reason: String
    let onConfirm: () -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section("告诉助理为什么不执行「\(title)」") {
                    TextField("可选，写一句简短理由（如：先不要发版）", text: $reason, axis: .vertical)
                        .lineLimit(2...4)
                }
                Section {
                    Button(role: .destructive) {
                        onConfirm()
                    } label: {
                        HStack {
                            Spacer()
                            Text("确认不执行").fontWeight(.semibold)
                            Spacer()
                        }
                    }
                }
            }
            .navigationTitle("拒绝操作")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
            }
        }
        .presentationDetents([.medium])
    }
}

// MARK: - Conversation Info Sheet

private struct ConversationInfoSheet: View {
    @ObservedObject var store: WorkspaceStore
    let conversation: ConversationItem
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                Section("基本信息") {
                    LabeledContent("名称", value: conversation.kind == .channel ? "# \(conversation.title)" : conversation.title)
                    if !conversation.subtitle.isEmpty {
                        LabeledContent("说明", value: conversation.subtitle)
                    }
                }
                if conversation.kind == .channel {
                    Section("通知设置") {
                        Button {
                            Task {
                                await store.toggleMute(channelId: conversation.id, currentlyMuted: conversation.muted)
                                dismiss()
                            }
                        } label: {
                            Label(
                                conversation.muted ? "取消频道静音" : "将此频道静音",
                                systemImage: conversation.muted ? "bell.fill" : "bell.slash.fill"
                            )
                        }
                    }
                }
            }
            .navigationTitle("会话详情")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                }
            }
        }
        .presentationDetents([.medium])
    }
}
