import Foundation

/// 顶部头像和状态提示的情绪与动作态，与 Desktop 0.3.x 的 Slime 活体状态对齐。
public enum SlimeMood: String, Equatable, Sendable {
    case idle
    case thinking
    case writing
    case waiting
    case offline

    public static func resolve(
        contactProblem: Bool,
        canWrite: Bool,
        turnRunning: Bool,
        hasPartial: Bool = false,
        waitingCount: Int = 0
    ) -> SlimeMood {
        if contactProblem { return .offline }
        if waitingCount > 0 { return .waiting }
        if turnRunning { return hasPartial ? .writing : .thinking }
        if !canWrite { return .offline }
        return .idle
    }
}

/// 主人端底部导航（彻底替代旧版空抽屉与五段助理详情弹窗）。
public enum OwnerTab: String, CaseIterable, Identifiable, Sendable {
    case chat
    case approvals
    case me

    public var id: String { rawValue }
    public var title: String {
        switch self {
        case .chat: return VCCopy.Nav.chat
        case .approvals: return VCCopy.Nav.approvals
        case .me: return VCCopy.Nav.me
        }
    }
}

/// 审批页分段：待处理与审批记录。
public enum ApprovalsFilter: String, CaseIterable, Identifiable, Sendable {
    case pending
    case history

    public var id: String { rawValue }
    public var title: String {
        switch self {
        case .pending: return VCCopy.Nav.waiting
        case .history: return VCCopy.Nav.history
        }
    }
}

/// 成员端底部导航（ADR-033：收件箱 + 我的）。
public enum MemberTab: String, CaseIterable, Identifiable, Sendable {
    case inbox
    case me

    public var id: String { rawValue }
    public var title: String {
        switch self {
        case .inbox: return VCCopy.Nav.inbox
        case .me: return VCCopy.Nav.me
        }
    }
}

/// 主要聊天顶部、头像下面那一句：后台此刻在做什么。
/// 只用已经读到的数据，读不到就照实说，不把「没读到」说成「没事」。
public struct AssistantStatusLine: Equatable, Sendable {
    public enum Tone: Sendable, Equatable { case waiting, running, problem, quiet }
    public let text: String
    public let tone: Tone

    public init(text: String, tone: Tone) { self.text = text; self.tone = tone }

    /// - Parameters:
    ///   - waiting: 等你处理的件数（对话里的确认卡、专员动作）
    ///   - waitingUncertain: 有来源没读到，件数可能不全
    public static func make(contactProblem: Bool, canWrite: Bool, turnRunning: Bool, waiting: Int,
                            waitingUncertain: Bool = false) -> AssistantStatusLine {
        if contactProblem { return .init(text: "连不上常驻电脑", tone: .problem) }
        if waiting > 0 {
            return .init(text: "\(waiting)\(waitingUncertain ? "+" : "") 件\(VCCopy.Nav.waiting)", tone: .waiting)
        }
        if turnRunning { return .init(text: "\(VCCopy.Status.running)：正在处理…", tone: .running) }
        if !canWrite { return .init(text: "只读模式 · 需先在电脑批准本机", tone: .quiet) }
        if waitingUncertain { return .init(text: "部分来源待核对", tone: .quiet) }
        return .init(text: "在线 · 一切就绪", tone: .quiet)
    }
}

/// 「等你处理」里的一条：只是入口，决定在对应审批卡上做。
public struct WaitingItem: Identifiable, Equatable, Sendable {
    public enum Kind: Sendable, Equatable {
        /// 对话里的确认卡：挡着新消息，排最前
        case card
        /// 专员的单次动作；高级别卡片只能在电脑决定
        case staff
    }
    public let id: String
    public let kind: Kind
    public let title: String
    public let detail: String
    public let tainted: Bool

    public static func collect(cards: [ChatCard], staff: [StaffActionCard] = []) -> [WaitingItem] {
        let fromCards: [WaitingItem] = cards.map { card in
            WaitingItem(id: "card:" + card.id, kind: .card, title: "需要你确认 · " + card.categoryLabel,
                        detail: firstLine(card.text), tainted: card.tainted == true)
        }
        let fromStaff = staff.filter(\.isPending).map { card in
            WaitingItem(id: "staff:" + card.id, kind: .staff,
                title: card.memberName + (card.requiresDesktop ? " · 需要在电脑上批准" : card.canDecideOnPhone() ? " · 需要你确认" : " · 审批状态待核对"),
                detail: firstLine(card.message), tainted: card.tainted)
        }
        return fromCards + fromStaff
    }

    static func firstLine(_ text: String) -> String {
        let line = text.split(whereSeparator: \.isNewline).first.map(String.init) ?? ""
        return line.count > 80 ? String(line.prefix(80)) + "…" : line
    }
}

/// 头像兜底首字：名字的第一个字（英文转大写），没有名字用「V」。
public func assistantInitial(_ name: String?) -> String {
    guard let first = name?.trimmingCharacters(in: .whitespacesAndNewlines).first else { return "V" }
    return String(first).uppercased()
}
