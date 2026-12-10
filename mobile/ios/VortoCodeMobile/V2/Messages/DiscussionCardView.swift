import MobileCore
import SwiftUI

/// 结构化研讨（ADR-038 第 6 步）在手机上的两张卡：研讨卡显示进度，发起人和所有者能停；
/// 拍板卡列出备忘里的选项，拍板人选一个（可附一句话）或写理由退回。发起研讨在电脑上。
struct DiscussionCardView: View {
    @ObservedObject var store: WorkspaceStore
    let channelId: String
    let card: V2DiscussionCardRef

    @State private var choice: Int?
    @State private var note: String = ""
    @State private var reason: String = ""
    @State private var sendingBack = false
    @State private var confirmingStop = false

    private var discussion: V2Discussion? { store.discussions[card.id] }
    private var acting: Bool { store.actingDiscussionIds.contains(card.id) }

    var body: some View {
        Group {
            if let discussion {
                VStack(alignment: .leading, spacing: 10) {
                    header(discussion)
                    if card.isMemo {
                        memoBody(discussion)
                    } else {
                        progressBody(discussion)
                    }
                }
            } else {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("正在取研讨").font(.system(size: 13)).foregroundStyle(Palette.inkMuted)
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Palette.surface)
                .overlay(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .strokeBorder(Palette.line, lineWidth: 1)
                )
        )
        .task(id: card.id) {
            // 没有推送事件：进行中隔一会儿再取，结束了就停。
            while !Task.isCancelled {
                await store.loadDiscussion(channelId: channelId, id: card.id)
                if let shown = store.discussions[card.id], !shown.needsRefresh { break }
                try? await Task.sleep(nanoseconds: 8_000_000_000)
            }
        }
        .sheet(isPresented: $sendingBack) {
            SendBackMemoSheet(reason: $reason) {
                let text = reason.trimmingCharacters(in: .whitespacesAndNewlines)
                sendingBack = false
                Task {
                    if await store.actOnDiscussion(channelId: channelId, id: card.id, .sendBack(note: text)) {
                        reason = ""
                    }
                }
            }
        }
        .confirmationDialog("停止这次研讨？", isPresented: $confirmingStop, titleVisibility: .visible) {
            Button("停止研讨", role: .destructive) {
                Task { _ = await store.actOnDiscussion(channelId: channelId, id: card.id, .stop) }
            }
        } message: {
            Text("还在做的那一步做完也不会再贴出来。")
        }
    }

    private func header(_ discussion: V2Discussion) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                SectionTagPill(text: card.isMemo ? "决策备忘" : "结构化研讨", tint: Palette.accent)
                Text(discussion.stateLabel)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(discussion.state == "deciding" ? Palette.warnText : Palette.inkMuted)
            }
            Text(discussion.question)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(Palette.ink)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    @ViewBuilder
    private func progressBody(_ discussion: V2Discussion) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            ForEach(Array(discussion.authors.enumerated()), id: \.offset) { index, author in
                Text("方案 \(index + 1) · @\(author.handle) · \(author.stateLabel)"
                     + (author.state == "failed" && !(author.error ?? "").isEmpty ? "（\(author.error ?? "")）" : ""))
                    .font(.system(size: 13))
                    .foregroundStyle(Palette.ink)
            }
        }
        Text("红队 @\(discussion.critic)，挑刺 \(discussion.rounds) 轮；汇总 @\(discussion.summarizer)。已叫 agent \(discussion.calls)/\(discussion.maxCalls) 次。")
            .font(.system(size: 12))
            .foregroundStyle(Palette.inkMuted)
            .fixedSize(horizontal: false, vertical: true)
        if discussion.state == "drafting" {
            hint("方案都交了才一起贴出来，写的时候互相看不到。")
        }
        if discussion.state == "deciding" {
            hint("决策备忘写好了，在下面的拍板卡上拍板。")
        }
        if !discussion.isOpen, let reason = discussion.reason, !reason.isEmpty {
            hint(reason)
        }
        if discussion.canStop {
            Button("停止研讨") { confirmingStop = true }
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(Palette.dangerText)
                .disabled(acting)
        }
    }

    @ViewBuilder
    private func memoBody(_ discussion: V2Discussion) -> some View {
        if let memo = discussion.memo {
            ForEach(Array(memo.options.enumerated()), id: \.offset) { index, option in
                optionRow(discussion, memo: memo, number: index + 1, option: option)
            }
            if let disagreements = memo.disagreements, !disagreements.isEmpty {
                hint("没谈拢：\(disagreements)", color: Palette.ink)
            }
            if let questions = memo.questions, !questions.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    Text("需要拍板的问题").font(.system(size: 12, weight: .semibold)).foregroundStyle(Palette.ink)
                    ForEach(questions, id: \.self) { question in
                        Text("· \(question)").font(.system(size: 12)).foregroundStyle(Palette.ink)
                    }
                }
            }
            if let recommend = memo.recommend, let why = memo.recommendReason, !why.isEmpty {
                hint("汇总人建议选项 \(recommend)（只是建议）：\(why)")
            }
            hint("全文存在 Wiki「决策备忘」文件夹。")
            footer(discussion, memo: memo)
        } else {
            hint(discussion.state == "summarizing" ? "备忘在重写。" : (discussion.reason ?? ""))
        }
    }

    private func optionRow(_ discussion: V2Discussion, memo: V2DiscussionMemo, number: Int,
                           option: V2DiscussionOption) -> some View {
        let picked = discussion.state == "decided" ? discussion.choice == number : (choice ?? memo.recommend) == number
        return Button {
            if discussion.canDecide { choice = number }
        } label: {
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Image(systemName: picked ? "largecircle.fill.circle" : "circle")
                        .foregroundStyle(picked ? Palette.accent : Palette.inkMuted)
                        .opacity(discussion.canDecide || discussion.state == "decided" ? 1 : 0)
                    Text("选项 \(number)：\(option.title)")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                    if memo.recommend == number {
                        Text("汇总人建议").font(.system(size: 11)).foregroundStyle(Palette.inkMuted)
                    }
                }
                Text(option.summary).font(.system(size: 13)).foregroundStyle(Palette.ink)
                if let pros = option.pros, !pros.isEmpty {
                    Text("好处：\(pros)").font(.system(size: 12)).foregroundStyle(Palette.inkMuted)
                }
                if let cons = option.cons, !cons.isEmpty {
                    Text("代价和风险：\(cons)").font(.system(size: 12)).foregroundStyle(Palette.inkMuted)
                }
                Text("出自：\(discussion.sourcesLabel(option))").font(.system(size: 12)).foregroundStyle(Palette.inkMuted)
            }
            .multilineTextAlignment(.leading)
            .fixedSize(horizontal: false, vertical: true)
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(picked ? Palette.accentSoft : Palette.surfaceMuted)
            )
        }
        .buttonStyle(.plain)
        .disabled(!discussion.canDecide || acting)
        .accessibilityAddTraits(picked ? .isSelected : [])
    }

    @ViewBuilder
    private func footer(_ discussion: V2Discussion, memo: V2DiscussionMemo) -> some View {
        if discussion.state == "decided" {
            let who = discussion.decidedBy.map { store.memberName(for: $0) } ?? ""
            hint("\(who) 拍板：选项 \(discussion.choice ?? 0)" + ((discussion.note ?? "").isEmpty ? "" : "，\(discussion.note ?? "")")
                 + "。已请产品 agent 照这个选项写规格书。", color: Palette.okText)
        } else if discussion.state == "summarizing" {
            hint("已退回，汇总人在重写：\(discussion.note ?? "")")
        } else if discussion.canDecide {
            TextField("附一句话（可选，会发在话题里）", text: $note, axis: .vertical)
                .font(.system(size: 13))
                .lineLimit(1...4)
                .padding(8)
                .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Palette.surfaceMuted))
            HStack(spacing: 10) {
                Button {
                    sendingBack = true
                } label: {
                    Text("退回重写")
                        .font(.system(size: 14, weight: .semibold))
                        .frame(maxWidth: .infinity)
                        .frame(height: 40)
                        .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Palette.surfaceMuted))
                        .foregroundStyle(Palette.ink)
                }
                Button {
                    guard let option = choice ?? memo.recommend else { return }
                    let text = note.trimmingCharacters(in: .whitespacesAndNewlines)
                    Task {
                        if await store.actOnDiscussion(channelId: channelId, id: card.id, .decide(option: option, note: text)) {
                            note = ""
                        }
                    }
                } label: {
                    HStack(spacing: 5) {
                        if acting { ProgressView().tint(Palette.bg).controlSize(.small) }
                        Text((choice ?? memo.recommend).map { "拍板：选项 \($0)" } ?? "先选一个选项")
                    }
                    .font(.system(size: 14, weight: .semibold))
                    .frame(maxWidth: .infinity)
                    .frame(height: 40)
                    .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Palette.ink))
                    .foregroundStyle(Palette.bg)
                }
                .disabled((choice ?? memo.recommend) == nil)
            }
            .disabled(acting)
        } else if discussion.isOpen {
            hint("等所有者或发起研讨的人拍板。")
        }
    }

    private func hint(_ text: String, color: Color = Palette.inkMuted) -> some View {
        Text(text)
            .font(.system(size: 12))
            .foregroundStyle(color)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// 退回决策备忘：理由必填，汇总人照着重写。
private struct SendBackMemoSheet: View {
    @Binding var reason: String
    let onConfirm: () -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section("退回的理由（汇总人照着重写）") {
                    TextField("比如：少了「只改导入」这个选项", text: $reason, axis: .vertical)
                        .lineLimit(2...6)
                }
            }
            .navigationTitle("退回重写")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("退回") { onConfirm() }
                        .disabled(reason.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
        .presentationDetents([.medium])
    }
}
