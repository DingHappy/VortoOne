import Foundation

/// 回合进行中（或有卡等你）时，新消息先排在这台手机上，这一轮结束后再发（ADR-017 M2）。
///
/// 只有上一轮**正常结束**才自动发下一条；失败、结果无法核对、电脑上正有别的回合、旧请求要核对时
/// 都停住，等主人自己点「发出」——排队时写下的话可能已经不适合上一轮的结果。
/// 每条消息保留自己的请求 id；发送前的尝试和服务端回执一起保存在本机。
public struct ChatQueue: Codable, Equatable, Sendable {
    public struct Item: Codable, Identifiable, Equatable, Sendable {
        /// 发出时用的请求 id（重试复用）
        public let id: String
        public let text: String
    }

    private struct Submission: Codable, Equatable, Sendable {
        let requestId: String
        let rid: String
    }

    public enum Next: Equatable, Sendable {
        case none
        case send(Item)
        case hold(String)
    }

    public static let limit = 5
    public static let maxTextLength = 4_000
    public private(set) var items: [Item] = []
    /// 为什么停住不自动发；有值时只能手动「发出」
    public private(set) var held: String?
    private var submission: Submission?
    private var attemptedRequestId: String?

    public init() {}

    public var isFull: Bool { waitingItems.count >= Self.limit }
    public var waitingItems: [Item] { items.filter { $0.id != submission?.requestId } }
    public var submittedRid: String? { submission?.rid }
    public var reviewRequestId: String? { attemptedRequestId }
    public var isValid: Bool {
        items.count <= Self.limit + 1 && Set(items.map(\.id)).count == items.count
            && items.allSatisfy { !$0.id.isEmpty && !$0.text.isEmpty && !Self.textTooLong($0.text) }
            && (attemptedRequestId == nil || (submission == nil && attemptedRequestId == items.first?.id))
            && (submission == nil || (submission?.requestId == items.first?.id && submission?.rid.isEmpty == false))
    }

    /// The gateway counts Unicode code points after trimming, including in multi-scalar emoji.
    public static func textTooLong(_ text: String) -> Bool {
        text.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count > maxTextLength
    }

    /// 排一条；空消息或排满返回 false。
    @discardableResult
    public mutating func enqueue(_ text: String, requestId: String) -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !requestId.isEmpty, !trimmed.isEmpty, !Self.textTooLong(trimmed), !isFull,
              !items.contains(where: { $0.id == requestId }) else { return false }
        items.append(Item(id: requestId, text: trimmed))
        return true
    }

    public mutating func remove(_ id: String) {
        guard submission?.requestId != id else { return }
        items.removeAll { $0.id == id }
        if attemptedRequestId == id { attemptedRequestId = nil }
        if items.isEmpty { held = nil }
    }

    public mutating func hold(_ reason: String) { if !items.isEmpty { held = reason } }

    /// The owner has reviewed the old request. Replace its id in place and keep it held for a manual send.
    @discardableResult
    public mutating func renewAfterReview(_ id: String, requestId: String) -> Bool {
        guard replaceRequest(id, with: requestId) else { return false }
        if attemptedRequestId == id { attemptedRequestId = nil }
        hold("已准备新请求。请核对后点「发出」。")
        return true
    }

    private mutating func replaceRequest(_ id: String, with requestId: String) -> Bool {
        guard let index = items.firstIndex(where: { $0.id == id }),
              !requestId.isEmpty, !items.contains(where: { $0.id == requestId }) else { return false }
        items[index] = Item(id: requestId, text: items[index].text)
        return true
    }

    /// Persist before allowing the HTTP call. Without a receipt it needs an explicit review.
    @discardableResult
    public mutating func beginAttempt(_ id: String) -> Bool {
        guard submission == nil, attemptedRequestId == nil, items.first?.id == id else { return false }
        attemptedRequestId = id
        held = "排队消息的发送结果待确认，请先核对主要聊天。"
        return true
    }

    public mutating func restoreAfterLaunch() {
        if submittedRid == nil && held == nil {
            hold("已恢复排队消息，请点「发出」继续。")
        }
    }

    /// A gateway turn ID means it received the request, while the desktop may still decline it as busy.
    @discardableResult
    public mutating func submitted(_ id: String, turn: ChatTurn) -> Bool {
        guard submission == nil, attemptedRequestId == id, items.first?.id == id,
              turn.requestId == id, !turn.rid.isEmpty else { return false }
        submission = Submission(requestId: id, rid: turn.rid)
        attemptedRequestId = nil
        held = nil
        return true
    }

    public func submittedRequestId(for turn: ChatTurn) -> String? {
        guard let submission, submission.rid == turn.rid else { return nil }
        // After a gateway restart, the status endpoint can identify the turn but no longer has the request ID.
        if turn.requestId == submission.requestId || (turn.outcome == "unknown" && turn.requestId.isEmpty) {
            return submission.requestId
        }
        return nil
    }

    @discardableResult
    public mutating func settleSubmission(_ turn: ChatTurn, retryId: String) -> String? {
        guard turn.isFinished, let requestId = submittedRequestId(for: turn) else { return nil }
        submission = nil
        if turn.outcome == "unknown" {
            attemptedRequestId = requestId
            hold("排队消息的结果待核对，请先查看主要聊天。")
        } else if turn.state == "busy" {
            // A confirmed busy turn never ran. A new ID lets a manual retry reach the server.
            _ = replaceRequest(requestId, with: retryId)
            hold(turn.error.isEmpty ? "电脑上正在进行另一轮对话。稍后点「发出」。" : turn.error)
        } else {
            sent(requestId)
        }
        return requestId
    }

    /// The desktop's terminal status is known.
    public mutating func sent(_ id: String) {
        items.removeAll { $0.id == id }
        held = nil
    }

    /// 主人点「发出」：解除停住，返回第一条。
    public mutating func release() -> Item? {
        guard submission == nil, attemptedRequestId == nil else { return nil }
        held = nil
        return items.first
    }

    /// 回合有了新状态（或刚核对完旧请求）时决定下一步。
    public mutating func next(after turn: ChatTurn?, needsReview: Bool) -> Next {
        guard submission == nil, attemptedRequestId == nil, let first = items.first, held == nil else { return .none }
        if needsReview { return park("旧请求要先核对，排队的消息不会自动发出；核对后点「发出」。") }
        guard let turn else { return .send(first) }
        guard turn.isFinished else { return .none }
        if turn.finishedCleanly { return .send(first) }
        if turn.state == "busy" { return park("电脑上正在进行另一轮对话，排队的消息先不发；稍后点「发出」。") }
        return park("上一轮没有正常结束，排队的消息先不发；看过结果再点「发出」。")
    }

    private mutating func park(_ reason: String) -> Next {
        held = reason
        return .hold(reason)
    }
}

public struct OwnerChatOutbox: Codable, Equatable, Sendable {
    public var queue = ChatQueue()
    public var draft = ""
    public var captureOnly = false
    public var captureRequestId = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()

    public init() {}
}
