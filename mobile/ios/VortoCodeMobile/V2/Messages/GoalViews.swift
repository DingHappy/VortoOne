import MobileCore
import SwiftUI

/// 话题目标（ADR-038 第 7 步）在手机上：话题顶部的进度面板，和话题里的拍板卡、交付卡。
/// 拍板人（所有者、设目标的人、被点名的「决定」成员）能开始、暂停、继续、停止、拍板和验收；
/// 设目标、管拍板人、收尾在电脑上。谁能做什么由主服务核对，这里只按 `canAct` 决定显示不显示按钮。

private func goalBox<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
    content()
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
}

private func goalHint(_ text: String, color: Color = Palette.inkMuted) -> some View {
    Text(text)
        .font(.system(size: 12))
        .foregroundStyle(color)
        .fixedSize(horizontal: false, vertical: true)
}

private func goalButton(_ title: String, primary: Bool = false, busy: Bool = false,
                        action: @escaping () -> Void) -> some View {
    Button(action: action) {
        HStack(spacing: 5) {
            if busy { ProgressView().tint(primary ? Palette.bg : Palette.ink).controlSize(.small) }
            Text(title)
        }
        .font(.system(size: 14, weight: .semibold))
        .frame(maxWidth: .infinity)
        .frame(height: 40)
        .background(RoundedRectangle(cornerRadius: 10, style: .continuous)
            .fill(primary ? Palette.ink : Palette.surfaceMuted))
        .foregroundStyle(primary ? Palette.bg : Palette.ink)
    }
}

// MARK: - 话题顶部：目标与进度

struct GoalPanelView: View {
    @ObservedObject var store: WorkspaceStore
    let threadId: String

    @State private var confirmingStop = false

    private var goalView: V2GoalView? {
        guard let id = store.goalIdByThread[threadId], !id.isEmpty else { return nil }
        return store.goals[id]
    }

    var body: some View {
        Group {
            if let view = goalView, let goal = view.mission {
                panel(goal)
            }
        }
        .task(id: threadId) {
            // 没有推送事件：agent 在推进时隔一会儿再取，停着或收尾了就不再取。
            while !Task.isCancelled {
                await store.loadGoal(threadId: threadId)
                guard let goal = goalView?.mission, goal.needsRefresh else { break }
                try? await Task.sleep(nanoseconds: 8_000_000_000)
            }
        }
    }

    private func panel(_ goal: V2Goal) -> some View {
        let acting = store.actingGoalIds.contains(goal.id)
        return goalBox {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 6) {
                    SectionTagPill(text: "话题目标", tint: Palette.accent)
                    Text(goal.statusLabel)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(goal.waitingCount > 0 ? Palette.warnText : Palette.inkMuted)
                    Spacer(minLength: 0)
                    if let agent = goal.agentId.flatMap({ store.agent(for: $0) }) {
                        Text("负责：\(agent.name)").font(.system(size: 11)).foregroundStyle(Palette.inkMuted)
                    }
                }
                Text(goal.goal?.isEmpty == false ? goal.goal ?? "" : goal.title)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(Palette.ink)
                    .fixedSize(horizontal: false, vertical: true)
                planBody(goal)
                waitingBody(goal, acting: acting)
                actions(goal, acting: acting)
            }
        }
        .padding(.horizontal, 16)
        .accessibilityIdentifier("thread.goal.\(goal.id)")
        .confirmationDialog("立即停止？", isPresented: $confirmingStop, titleVisibility: .visible) {
            Button("立即停止", role: .destructive) {
                Task { _ = await store.actOnGoal(id: goal.id, .control("stop")) }
            }
        } message: {
            Text("停下正在做的这一步，并暂停话题目标。之后可以继续。")
        }
    }

    @ViewBuilder
    private func planBody(_ goal: V2Goal) -> some View {
        if let plan = goal.plan, plan.total > 0 {
            VStack(alignment: .leading, spacing: 4) {
                ProgressView(value: goal.progressFraction)
                    .tint(goal.waitingCount > 0 ? Palette.warnText : Palette.accent)
                Text("完成 \(plan.done)/\(plan.total) 步" + ((goal.runningTasks ?? 0) > 0 ? " · 正在做一步" : ""))
                    .font(.system(size: 12))
                    .foregroundStyle(Palette.inkMuted)
                ForEach((plan.items ?? []).prefix(8)) { item in
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Image(systemName: Self.icon(item.status))
                            .font(.system(size: 11))
                            .foregroundStyle(item.status == "waiting_you" ? Palette.warnText : Palette.inkMuted)
                        Text(item.title)
                            .font(.system(size: 13))
                            .foregroundStyle(item.status == "done" || item.status == "dropped" ? Palette.inkMuted : Palette.ink)
                            .strikethrough(item.status == "dropped")
                    }
                }
            }
        } else if goal.status == "active" {
            goalHint("agent 正在列计划。")
        }
    }

    private static func icon(_ status: String) -> String {
        switch status {
        case "done": return "checkmark.circle.fill"
        case "doing": return "circle.dotted"
        case "waiting_you": return "exclamationmark.circle"
        case "dropped": return "minus.circle"
        default: return "circle"
        }
    }

    @ViewBuilder
    private func waitingBody(_ goal: V2Goal, acting: Bool) -> some View {
        if let question = goal.openQuestion, !question.isEmpty {
            goalHint("agent 在问：\(question)", color: Palette.ink)
        }
        let decisions = goal.pending?.decisions ?? 0
        let deliveries = goal.pending?.deliveries ?? 0
        if decisions + deliveries > 0 {
            goalHint("等拍板人处理：" + [decisions > 0 ? "\(decisions) 个决定" : nil,
                                     deliveries > 0 ? "\(deliveries) 份交付" : nil].compactMap { $0 }.joined(separator: "、")
                     + "，在话题里的卡片上处理。", color: Palette.warnText)
        }
        if let provisional = goal.pending?.provisional, provisional > 0 {
            goalHint("agent 按建议先做了 \(provisional) 个决定，等确认。")
            if goal.mayAct {
                Button("确认这些决定") {
                    Task { _ = await store.actOnGoal(id: goal.id, .control("approve-provisional")) }
                }
                .font(.system(size: 13, weight: .semibold))
                .disabled(acting)
            }
        }
        if !goal.isOpen, let reason = goal.closeReason, !reason.isEmpty {
            goalHint(reason)
        }
    }

    @ViewBuilder
    private func actions(_ goal: V2Goal, acting: Bool) -> some View {
        if goal.mayAct {
            switch goal.status {
            case "proposed":
                goalButton("开始", primary: true, busy: acting) {
                    Task { _ = await store.actOnGoal(id: goal.id, .control("start")) }
                }
                .disabled(acting)
            case "active":
                HStack(spacing: 10) {
                    goalButton("立即停止") { confirmingStop = true }
                    goalButton("暂停", busy: acting) {
                        Task { _ = await store.actOnGoal(id: goal.id, .control("pause")) }
                    }
                }
                .disabled(acting)
                goalHint("暂停：不再开始新的一步，正在做的会做完。")
            case "paused":
                goalButton("继续", primary: true, busy: acting) {
                    Task { _ = await store.actOnGoal(id: goal.id, .control("resume")) }
                }
                .disabled(acting)
            case "awaiting_close":
                goalHint("agent 觉得做完了。收尾在电脑上。")
            default:
                EmptyView()
            }
        } else if goal.isOpen {
            goalHint("开始、暂停、拍板和验收由拍板人来做；你在话题里说的话 agent 会当资料读到。")
        }
    }
}

// MARK: - 话题里：拍板卡、交付卡

struct GoalCardView: View {
    @ObservedObject var store: WorkspaceStore
    let card: V2GoalCardRef

    @State private var choice: String?
    @State private var askingChanges = false
    @State private var changesNote = ""
    @State private var confirmingAccept = false

    private var view: V2GoalView? { store.goals[card.missionId] }
    private var acting: Bool { store.actingGoalIds.contains(card.missionId) }

    var body: some View {
        goalBox {
            if let view, let goal = view.mission {
                if card.isDelivery {
                    if let delivery = view.delivery(card.id) {
                        deliveryBody(goal, delivery)
                    } else {
                        goalHint("这份交付已经不在了。")
                    }
                } else if let decision = view.decision(card.id) {
                    decisionBody(goal, decision)
                } else {
                    goalHint("这个决定已经不在了。")
                }
            } else {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("正在取话题目标").font(.system(size: 13)).foregroundStyle(Palette.inkMuted)
                }
            }
        }
        .task(id: card.missionId) {
            if store.goals[card.missionId] == nil { await store.loadGoal(id: card.missionId) }
        }
        .sheet(isPresented: $askingChanges) {
            DeliveryChangesSheet(note: $changesNote) {
                let text = changesNote.trimmingCharacters(in: .whitespacesAndNewlines)
                askingChanges = false
                Task {
                    if await store.actOnGoal(id: card.missionId, .changes(deliveryId: card.id, note: text)) {
                        changesNote = ""
                    }
                }
            }
        }
        .confirmationDialog("验收通过？", isPresented: $confirmingAccept, titleVisibility: .visible) {
            Button("验收通过") {
                Task { _ = await store.actOnGoal(id: card.missionId, .accept(deliveryId: card.id)) }
            }
        } message: {
            Text("通过后话题目标就完成了。")
        }
    }

    // MARK: 拍板卡

    @ViewBuilder
    private func decisionBody(_ goal: V2Goal, _ decision: V2GoalDecision) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                SectionTagPill(text: "要拍板", tint: Palette.accent)
                Text(Self.decisionLabel(decision))
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(decision.status == "taken" ? Palette.inkMuted : Palette.warnText)
            }
            Text(decision.question)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(Palette.ink)
                .fixedSize(horizontal: false, vertical: true)
            if let why = decision.why, !why.isEmpty { goalHint("为什么问：\(why)") }
            if let impact = decision.impact, !impact.isEmpty { goalHint("影响：\(impact)") }
            ForEach(decision.options, id: \.self) { option in
                optionRow(goal, decision, option)
            }
            decisionFooter(goal, decision)
        }
    }

    private static func decisionLabel(_ decision: V2GoalDecision) -> String {
        switch decision.status {
        case "taken": return "已拍板"
        case "provisional": return "agent 先按建议做了，等确认"
        default: return decision.blocking ? "等拍板，agent 停在这里" : "等拍板"
        }
    }

    private func canChoose(_ goal: V2Goal, _ decision: V2GoalDecision) -> Bool {
        goal.mayAct && goal.isOpen && decision.status != "taken"
    }

    private func optionRow(_ goal: V2Goal, _ decision: V2GoalDecision, _ option: String) -> some View {
        let picked = decision.status == "taken" ? decision.chosen == option : (choice ?? decision.recommendation) == option
        let choosable = canChoose(goal, decision)
        return Button {
            if choosable { choice = option }
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Image(systemName: picked ? "largecircle.fill.circle" : "circle")
                    .foregroundStyle(picked ? Palette.accent : Palette.inkMuted)
                    .opacity(choosable || decision.status == "taken" ? 1 : 0)
                Text(option)
                    .font(.system(size: 14))
                    .foregroundStyle(Palette.ink)
                if decision.recommendation == option {
                    Text("agent 建议").font(.system(size: 11)).foregroundStyle(Palette.inkMuted)
                }
            }
            .multilineTextAlignment(.leading)
            .fixedSize(horizontal: false, vertical: true)
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(picked ? Palette.accentSoft : Palette.surfaceMuted))
        }
        .buttonStyle(.plain)
        .disabled(!choosable || acting)
        .accessibilityAddTraits(picked ? .isSelected : [])
    }

    @ViewBuilder
    private func decisionFooter(_ goal: V2Goal, _ decision: V2GoalDecision) -> some View {
        if decision.status == "taken" {
            let who = decision.chosenBy.map { store.memberName(for: $0) } ?? ""
            goalHint("\(who) 拍板：\(decision.chosen ?? "")", color: Palette.okText)
        } else if canChoose(goal, decision) {
            let option = choice ?? decision.recommendation
            goalButton(option.map { "拍板：\($0)" } ?? "先选一个", primary: true, busy: acting) {
                guard let option else { return }
                Task {
                    if await store.actOnGoal(id: goal.id, .decide(decisionId: decision.id, option: option)) {
                        choice = nil
                    }
                }
            }
            .disabled(option == nil || acting)
        } else if goal.isOpen {
            goalHint("等拍板人拍板。")
        }
    }

    // MARK: 交付卡

    @ViewBuilder
    private func deliveryBody(_ goal: V2Goal, _ delivery: V2GoalDelivery) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                SectionTagPill(text: "交付", tint: Palette.accent)
                Text(Self.deliveryLabel(delivery.status))
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(delivery.status == "pending" ? Palette.warnText : Palette.inkMuted)
            }
            Text(delivery.summary)
                .font(.system(size: 14))
                .foregroundStyle(Palette.ink)
                .fixedSize(horizontal: false, vertical: true)
            if !delivery.checklist.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text("核对清单").font(.system(size: 12, weight: .semibold)).foregroundStyle(Palette.ink)
                    ForEach(delivery.checklist) { item in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Image(systemName: item.checkedBy.isEmpty ? "square" : "checkmark.square.fill")
                                .font(.system(size: 12))
                                .foregroundStyle(item.checkedBy.isEmpty ? Palette.inkMuted : Palette.okText)
                            Text(item.text).font(.system(size: 13)).foregroundStyle(Palette.ink)
                        }
                    }
                }
            }
            deliveryFooter(goal, delivery)
        }
    }

    private static func deliveryLabel(_ status: String) -> String {
        switch status {
        case "accepted": return "已验收"
        case "changes_requested": return "提了修改"
        case "superseded": return "有新的交付"
        default: return "等验收"
        }
    }

    @ViewBuilder
    private func deliveryFooter(_ goal: V2Goal, _ delivery: V2GoalDelivery) -> some View {
        if delivery.status == "pending" {
            if goal.mayAct && goal.isOpen {
                HStack(spacing: 10) {
                    goalButton("提出修改") { askingChanges = true }
                    goalButton("验收通过", primary: true, busy: acting) { confirmingAccept = true }
                }
                .disabled(acting)
            } else {
                goalHint("等拍板人验收。")
            }
        } else if delivery.status != "superseded" {
            let who = delivery.decidedBy.map { store.memberName(for: $0) } ?? ""
            let what = delivery.status == "accepted" ? "验收通过" : "提了修改"
            goalHint("\(who) \(what)" + ((delivery.note ?? "").isEmpty ? "" : "：\(delivery.note ?? "")"),
                     color: delivery.status == "accepted" ? Palette.okText : Palette.inkMuted)
        }
    }
}

/// 提出修改：要改什么必填，agent 带着意见接着做。
private struct DeliveryChangesSheet: View {
    @Binding var note: String
    let onConfirm: () -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section("要改什么（agent 带着意见接着做）") {
                    TextField("比如：每类再补两条原话", text: $note, axis: .vertical)
                        .lineLimit(2...6)
                }
            }
            .navigationTitle("提出修改")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("提交") { onConfirm() }
                        .disabled(note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
        .presentationDetents([.medium])
    }
}
