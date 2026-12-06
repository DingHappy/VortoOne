import MobileCore
import SwiftUI

/// 快速发起对话 Sheet：找同事私聊 / 找 AI 专员 / 加入公开频道 / 创建新频道。
struct NewConversationSheet: View {
    @ObservedObject var store: WorkspaceStore
    let onOpen: (ConversationItem) -> Void
    @Environment(\.dismiss) private var dismiss

    @State private var query: String = ""
    @State private var showCreateChannel: Bool = false
    @State private var newChannelName: String = ""
    @State private var newChannelTopic: String = ""
    @State private var newChannelPrivate: Bool = false
    @State private var isCreating: Bool = false

    private var filteredMembers: [V2Member] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return store.conversations.members.filter { m in
            m.userId != store.myUserId && (needle.isEmpty || m.name.lowercased().contains(needle) || m.handle.lowercased().contains(needle))
        }
    }

    private var filteredAgents: [V2Agent] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return store.conversations.agents.filter { a in
            a.canTalk != false && (needle.isEmpty || a.name.lowercased().contains(needle) || a.role.lowercased().contains(needle))
        }
    }

    private var discoverableChannels: [V2Channel] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return store.conversations.channels.filter { ch in
            !ch.isMember && (needle.isEmpty || ch.name.lowercased().contains(needle) || ch.topic.lowercased().contains(needle))
        }
    }

    var body: some View {
        NavigationStack {
            List {
                if showCreateChannel {
                    Section("新建团队频道") {
                        TextField("频道名（如：产品发布）", text: $newChannelName)
                        TextField("频道说明（可选）", text: $newChannelTopic)
                        Toggle("设为私有频道", isOn: $newChannelPrivate)
                        Button {
                            Task {
                                isCreating = true
                                defer { isCreating = false }
                                if let item = await store.createChannel(
                                    name: newChannelName,
                                    topic: newChannelTopic,
                                    visibility: newChannelPrivate ? "private" : "public"
                                ) {
                                    onOpen(item)
                                }
                            }
                        } label: {
                            HStack {
                                Spacer()
                                if isCreating {
                                    ProgressView()
                                } else {
                                    Text("创建并进入频道").fontWeight(.semibold)
                                }
                                Spacer()
                            }
                        }
                        .disabled(newChannelName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isCreating)
                    }
                } else {
                    Section {
                        Button {
                            withAnimation { showCreateChannel = true }
                        } label: {
                            Label("新建团队频道", systemImage: "plus.bubble.fill")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(Palette.accent)
                        }
                    }

                    if !filteredMembers.isEmpty {
                        Section("团队成员（发私信）") {
                            ForEach(filteredMembers) { member in
                                Button {
                                    Task {
                                        if let item = await store.openPersonDM(userId: member.userId) {
                                            onOpen(item)
                                        }
                                    }
                                } label: {
                                    HStack(spacing: 12) {
                                        PersonAvatar(name: member.name, online: true, size: 36)
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(member.name)
                                                .font(.system(size: 15, weight: .semibold))
                                                .foregroundStyle(Palette.ink)
                                            Text("@\(member.handle) · \(member.role.displayTitle)")
                                                .font(.system(size: 12))
                                                .foregroundStyle(Palette.inkMuted)
                                        }
                                        Spacer()
                                        Image(systemName: "chevron.right")
                                            .font(.system(size: 11, weight: .semibold))
                                            .foregroundStyle(Palette.inkMuted.opacity(0.6))
                                    }
                                }
                            }
                        }
                    }

                    if !filteredAgents.isEmpty {
                        Section("AI 助理与专员") {
                            ForEach(filteredAgents) { agent in
                                Button {
                                    Task {
                                        if let item = await store.openAgentDM(agentId: agent.id) {
                                            onOpen(item)
                                        }
                                    }
                                } label: {
                                    HStack(spacing: 12) {
                                        AgentAvatarBadge(
                                            name: agent.name,
                                            isPrivateAssistant: agent.isPrivateAssistant,
                                            appearance: agent.appearance,
                                            size: 36
                                        )
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(agent.name)
                                                .font(.system(size: 15, weight: .semibold))
                                                .foregroundStyle(Palette.ink)
                                            Text(agent.role.isEmpty ? "@\(agent.handle)" : agent.role)
                                                .font(.system(size: 12))
                                                .foregroundStyle(Palette.inkMuted)
                                        }
                                        Spacer()
                                        SectionTagPill(text: "AI", tint: Palette.accent)
                                    }
                                }
                            }
                        }
                    }

                    if !discoverableChannels.isEmpty {
                        Section("可加入的公开频道") {
                            ForEach(discoverableChannels) { ch in
                                Button {
                                    Task {
                                        if let item = await store.joinChannel(ch.id) {
                                            onOpen(item)
                                        }
                                    }
                                } label: {
                                    HStack(spacing: 12) {
                                        ChannelIconBadge(isPrivate: ch.visibility == "private", size: 36)
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(ch.name)
                                                .font(.system(size: 15, weight: .semibold))
                                                .foregroundStyle(Palette.ink)
                                            if !ch.topic.isEmpty {
                                                Text(ch.topic)
                                                    .font(.system(size: 12))
                                                    .foregroundStyle(Palette.inkMuted)
                                                    .lineLimit(1)
                                            }
                                        }
                                        Spacer()
                                        Text("加入")
                                            .font(.system(size: 12, weight: .semibold))
                                            .foregroundStyle(Palette.accent)
                                    }
                                }
                            }
                        }
                    }
                }
            }
            .searchable(text: $query, prompt: "查找同事、AI 专员或频道")
            .navigationTitle(showCreateChannel ? "新建频道" : "发起对话")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(showCreateChannel ? "返回" : "关闭") {
                        if showCreateChannel {
                            showCreateChannel = false
                        } else {
                            dismiss()
                        }
                    }
                }
            }
        }
    }
}
