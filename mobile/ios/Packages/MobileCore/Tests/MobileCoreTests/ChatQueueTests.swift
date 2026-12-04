import XCTest
@testable import MobileCore

final class ChatQueueTests: XCTestCase {
    private func turn(_ state: String, outcome: String? = nil) -> ChatTurn {
        ChatTurn(rid: "app-0000000000000001", requestId: "q", state: state, reply: "", error: "", cards: [], outcome: outcome)
    }

    func testOnlyACleanFinishSendsTheNextMessage() {
        var queue = ChatQueue()
        XCTAssertTrue(queue.enqueue("  第一条 ", requestId: "r1"))
        XCTAssertTrue(queue.enqueue("第二条", requestId: "r2"))
        XCTAssertEqual(queue.next(after: turn("running"), needsReview: false), .none)
        XCTAssertEqual(queue.next(after: turn("waiting"), needsReview: false), .none)
        XCTAssertEqual(queue.next(after: turn("done"), needsReview: false), .send(.init(id: "r1", text: "第一条")))
        queue.sent("r1")
        XCTAssertEqual(queue.next(after: nil, needsReview: false), .send(.init(id: "r2", text: "第二条")))
    }

    func testUncleanEndsHoldUntilTheOwnerReleases() {
        for ended in [turn("failed"), turn("done", outcome: "unknown"), turn("busy")] {
            var queue = ChatQueue()
            queue.enqueue("排着的", requestId: "r1")
            guard case .hold = queue.next(after: ended, needsReview: false) else { return XCTFail("\(ended.state) should hold") }
            XCTAssertNotNil(queue.held)
            XCTAssertEqual(queue.next(after: turn("done"), needsReview: false), .none)   // 停住后不会自己再发
            XCTAssertEqual(queue.release()?.id, "r1")
            XCTAssertNil(queue.held)
        }
        var reviewing = ChatQueue()
        reviewing.enqueue("排着的", requestId: "r1")
        guard case .hold = reviewing.next(after: nil, needsReview: true) else { return XCTFail("review should hold") }
    }

    func testReviewedQueuedMessageGetsANewIdAndAwaitsManualSend() {
        var queue = ChatQueue()
        XCTAssertTrue(queue.enqueue("先整理目录", requestId: "old"))
        XCTAssertTrue(queue.enqueue("然后汇总", requestId: "second"))
        queue.hold("需要核对")

        XCTAssertFalse(queue.renewAfterReview("old", requestId: "second"))
        XCTAssertTrue(queue.renewAfterReview("old", requestId: "replacement"))
        XCTAssertEqual(queue.items.map(\.id), ["replacement", "second"])
        XCTAssertEqual(queue.next(after: turn("done"), needsReview: false), .none)
        XCTAssertEqual(queue.release(), .init(id: "replacement", text: "先整理目录"))
    }

    func testConfirmedBusyKeepsHeadAndRequiresAnExplicitRetry() {
        let original = ChatTurn(rid: "old-run", requestId: "first", state: "running", reply: "", error: "", cards: [], outcome: nil)
        let other = ChatTurn(rid: "other-run", requestId: "first", state: "busy", reply: "", error: "Busy", cards: [], outcome: nil)
        let busy = ChatTurn(rid: "old-run", requestId: "first", state: "busy", reply: "", error: "Busy", cards: [], outcome: nil)
        let retry = ChatTurn(rid: "new-run", requestId: "retry", state: "done", reply: "Sent", error: "", cards: [], outcome: nil)
        var queue = ChatQueue()
        queue.enqueue("First message", requestId: "first")
        queue.enqueue("Second message", requestId: "second")

        XCTAssertTrue(queue.beginAttempt("first"))
        XCTAssertTrue(queue.submitted("first", turn: original))
        XCTAssertNil(queue.settleSubmission(original, retryId: "unused"))
        XCTAssertNil(queue.settleSubmission(other, retryId: "unused"))
        XCTAssertEqual(queue.waitingItems.map(\.id), ["second"])
        queue.remove("first")
        XCTAssertEqual(queue.items.map(\.id), ["first", "second"])
        XCTAssertNil(queue.release())

        XCTAssertEqual(queue.settleSubmission(busy, retryId: "retry"), "first")
        XCTAssertEqual(queue.waitingItems.map(\.id), ["retry", "second"])
        XCTAssertEqual(queue.held, "Busy")
        XCTAssertEqual(queue.next(after: turn("done"), needsReview: false), .none)
        XCTAssertEqual(queue.release(), .init(id: "retry", text: "First message"))

        XCTAssertTrue(queue.beginAttempt("retry"))
        XCTAssertTrue(queue.submitted("retry", turn: retry))
        XCTAssertNil(queue.settleSubmission(busy, retryId: "obsolete"))
        XCTAssertEqual(queue.settleSubmission(retry, retryId: "unused"), "retry")
        XCTAssertEqual(queue.next(after: retry, needsReview: false), .send(.init(id: "second", text: "Second message")))
    }

    func testUncertainReceiptKeepsTheOriginalRequestForReview() {
        let original = ChatTurn(rid: "old-run", requestId: "first", state: "running", reply: "", error: "", cards: [], outcome: nil)
        let unknown = ChatTurn(rid: "old-run", requestId: "", state: "failed", reply: "", error: "", cards: [],
                               outcome: "unknown")
        var queue = ChatQueue()
        queue.enqueue("First message", requestId: "first")
        XCTAssertTrue(queue.beginAttempt("first"))
        XCTAssertTrue(queue.submitted("first", turn: original))
        XCTAssertEqual(queue.settleSubmission(unknown, retryId: "unused"), "first")
        XCTAssertEqual(queue.waitingItems.map(\.id), ["first"])
        XCTAssertEqual(queue.next(after: turn("done"), needsReview: true), .none)
    }

    func testLimitsAndRemoval() {
        var queue = ChatQueue()
        XCTAssertFalse(queue.enqueue("   ", requestId: "blank"))
        for index in 0..<ChatQueue.limit { XCTAssertTrue(queue.enqueue("第\(index)条", requestId: "r\(index)")) }
        XCTAssertTrue(queue.isFull)
        XCTAssertFalse(queue.enqueue("多出来的", requestId: "extra"))
        queue.remove("r4")
        XCTAssertFalse(queue.enqueue("重复 id", requestId: "r0"))   // 同一个请求 id 不排两次
        XCTAssertTrue(queue.enqueue("补上", requestId: "r4"))
        queue.hold("停住")
        for index in 0..<ChatQueue.limit { queue.remove("r\(index)") }
        XCTAssertTrue(queue.items.isEmpty)
        XCTAssertNil(queue.held)                                  // 清空后不再显示停住的原因
        XCTAssertEqual(queue.next(after: nil, needsReview: false), .none)
    }

    func testGatewayLimitKeepsTheWholeDraftAndCountsUnicodeScalars() {
        let exact = String(repeating: "😊", count: ChatQueue.maxTextLength)
        let tooLong = exact + "尾"
        XCTAssertFalse(ChatQueue.textTooLong(" \(exact)\n"))
        XCTAssertTrue(ChatQueue.textTooLong(tooLong))
        var queue = ChatQueue()
        XCTAssertFalse(queue.enqueue(tooLong, requestId: "long"))
        XCTAssertTrue(queue.items.isEmpty)
        XCTAssertTrue(queue.enqueue(exact, requestId: "exact"))
        XCTAssertEqual(queue.items.first?.text, exact)
    }

    func testAnAcceptedFirstSendKeepsItsTextAndLeavesFiveWaitingSlots() {
        let running = turn("running")
        var queue = ChatQueue()
        XCTAssertTrue(queue.enqueue("First send", requestId: running.requestId))
        XCTAssertTrue(queue.beginAttempt(running.requestId))
        XCTAssertTrue(queue.submitted(running.requestId, turn: running))
        for index in 0..<ChatQueue.limit {
            XCTAssertTrue(queue.enqueue("Waiting \(index)", requestId: "waiting-\(index)"))
        }
        XCTAssertTrue(queue.isFull)
        XCTAssertEqual(queue.waitingItems.count, ChatQueue.limit)
        XCTAssertEqual(queue.settleSubmission(turn("busy"), retryId: "manual-retry"), running.requestId)
        XCTAssertEqual(queue.waitingItems.first, .init(id: "manual-retry", text: "First send"))
        XCTAssertEqual(queue.next(after: turn("done"), needsReview: false), .none)
    }

    func testTurnDecodesStreamingFieldsAndStaysCompatible() throws {
        let raw: [String: Any] = ["rid": "app-0000000000000001", "request_id": "q", "state": "running", "reply": "",
                                  "error": "", "cards": [], "partial": "正在整理",
                                  "steps": [["id": "t1", "summary": "写入 notes/周报.md", "status": "running"]]]
        let live = try MobileAPI.decoder.decode(ChatTurn.self, from: JSONSerialization.data(withJSONObject: raw))
        XCTAssertEqual(live.partial, "正在整理")
        XCTAssertEqual(live.steps?.first?.isRunning, true)
        XCTAssertEqual(live.steps?.first?.statusLabel, "在忙")
        var old = raw; old.removeValue(forKey: "partial"); old.removeValue(forKey: "steps")
        let legacy = try MobileAPI.decoder.decode(ChatTurn.self, from: JSONSerialization.data(withJSONObject: old))
        XCTAssertNil(legacy.partial); XCTAssertNil(legacy.steps)
        XCTAssertEqual(ChatStep(id: "x", summary: "s", status: "weird").statusLabel, "无法确认")
    }

    func testOutboxRecoveryPreservesDraftAndNeverResendsAnAmbiguousAttempt() throws {
        var outbox = OwnerChatOutbox()
        XCTAssertTrue(outbox.queue.enqueue("First message", requestId: "q"))
        XCTAssertTrue(outbox.queue.enqueue("Second message", requestId: "next"))
        outbox.draft = "Still editing"
        outbox.captureOnly = true
        let undelivered = try JSONDecoder().decode(OwnerChatOutbox.self, from: JSONEncoder().encode(outbox))
        XCTAssertEqual(undelivered, outbox)
        var restored = undelivered
        restored.queue.restoreAfterLaunch()
        XCTAssertNotNil(restored.queue.held)
        XCTAssertEqual(restored.queue.next(after: nil, needsReview: false), .none)

        XCTAssertFalse(outbox.queue.submitted("q", turn: turn("running")))
        XCTAssertTrue(outbox.queue.beginAttempt("q"))
        restored = try JSONDecoder().decode(OwnerChatOutbox.self, from: JSONEncoder().encode(outbox))
        restored.queue.restoreAfterLaunch()
        XCTAssertTrue(restored.queue.isValid)
        XCTAssertEqual(restored.queue.reviewRequestId, "q")
        XCTAssertFalse(restored.queue.beginAttempt("q"))
        XCTAssertNil(restored.queue.release())
        XCTAssertEqual(restored.queue.next(after: turn("done"), needsReview: false), .none)
        XCTAssertTrue(restored.queue.renewAfterReview("q", requestId: "confirmed-new-request"))
        XCTAssertEqual(restored.queue.release()?.id, "confirmed-new-request")

        XCTAssertTrue(outbox.queue.submitted("q", turn: turn("running")))
        restored = try JSONDecoder().decode(OwnerChatOutbox.self, from: JSONEncoder().encode(outbox))
        restored.queue.restoreAfterLaunch()
        XCTAssertEqual(restored.queue.submittedRid, turn("running").rid)
        XCTAssertNil(restored.queue.reviewRequestId)
        XCTAssertNil(restored.queue.release())
        XCTAssertEqual(restored.queue.settleSubmission(turn("done"), retryId: "unused"), "q")
        XCTAssertEqual(restored.queue.next(after: turn("done"), needsReview: false),
                       .send(.init(id: "next", text: "Second message")))
    }
}
