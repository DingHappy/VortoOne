import XCTest
@testable import MobileCore

final class AssistantShellStateTests: XCTestCase {
    private func decode<T: Decodable>(_ type: T.Type, _ raw: [String: Any]) throws -> T {
        try MobileAPI.decoder.decode(T.self, from: JSONSerialization.data(withJSONObject: raw))
    }

    func testStatusLinePutsProblemsAndWaitingFirst() {
        XCTAssertEqual(AssistantStatusLine.make(contactProblem: true, canWrite: true, turnRunning: true, waiting: 2).tone, .problem)
        let waiting = AssistantStatusLine.make(contactProblem: false, canWrite: true, turnRunning: true, waiting: 2)
        XCTAssertEqual(waiting, .init(text: "2 件等你处理", tone: .waiting))
        XCTAssertEqual(AssistantStatusLine.make(contactProblem: false, canWrite: true, turnRunning: false, waiting: 1,
                                                waitingUncertain: true).text, "1+ 件等你处理")
        XCTAssertEqual(AssistantStatusLine.make(contactProblem: false, canWrite: true, turnRunning: true, waiting: 0).tone, .running)
    }

    func testStatusLineNeverSaysIdleWhenSourcesAreMissing() {
        XCTAssertEqual(AssistantStatusLine.make(contactProblem: false, canWrite: true, turnRunning: false, waiting: 0,
                                                waitingUncertain: true).text, "部分来源待核对")
        XCTAssertEqual(AssistantStatusLine.make(contactProblem: false, canWrite: false, turnRunning: false, waiting: 0).text,
                       "只读模式 · 需先在电脑批准本机")
        XCTAssertEqual(AssistantStatusLine.make(contactProblem: false, canWrite: true, turnRunning: false, waiting: 0).text,
                       "在线 · 一切就绪")
    }

    func testSlimeMoodReflectsRuntimeState() {
        XCTAssertEqual(SlimeMood.resolve(contactProblem: true, canWrite: true, turnRunning: true, waitingCount: 1), .offline)
        XCTAssertEqual(SlimeMood.resolve(contactProblem: false, canWrite: true, turnRunning: true, waitingCount: 2), .waiting)
        XCTAssertEqual(SlimeMood.resolve(contactProblem: false, canWrite: true, turnRunning: true, hasPartial: false), .thinking)
        XCTAssertEqual(SlimeMood.resolve(contactProblem: false, canWrite: true, turnRunning: true, hasPartial: true), .writing)
        XCTAssertEqual(SlimeMood.resolve(contactProblem: false, canWrite: false, turnRunning: false), .offline)
        XCTAssertEqual(SlimeMood.resolve(contactProblem: false, canWrite: true, turnRunning: false), .idle)
    }

    func testWaitingItemsKeepChatCardsFirst() throws {
        let card = try decode(ChatCard.self, ["id": "c1", "text": "改一下周报\n第二行", "risk": "normal", "status": "pending",
                                              "digest": "d", "operation_kind": "own_data", "tainted": true])
        let items = WaitingItem.collect(cards: [card])
        XCTAssertEqual(items.map(\.id), ["card:c1"])
        XCTAssertEqual(items[0].title, "需要你确认 · 你的事项")
        XCTAssertEqual(items[0].detail, "改一下周报")
        XCTAssertTrue(items[0].tainted)
    }

    func testNavigationTabsAndInitials() {
        XCTAssertEqual(OwnerTab.allCases.map(\.title), ["对话", "审批", "我的"])
        XCTAssertEqual(ApprovalsFilter.allCases.map(\.title), ["等你处理", "审批记录"])
        XCTAssertEqual(MemberTab.allCases.map(\.title), ["收件箱", "我的"])
        XCTAssertEqual(assistantInitial("  vorto"), "V")
        XCTAssertEqual(assistantInitial("小助"), "小")
        XCTAssertEqual(assistantInitial(nil), "V")
    }

    func testSharedApprovalCopyFallbacks() {
        XCTAssertEqual(ApprovalLabels.category(nil), "类别待核对")
        XCTAssertEqual(ApprovalLabels.category("future"), "未分类操作")
        XCTAssertEqual(ApprovalLabels.risk("high"), "加强确认")
        XCTAssertEqual(ApprovalLabels.risk("future"), "级别待核对")
        XCTAssertEqual(ApprovalLabels.scope("existing_trust"), "既有授权范围")
        XCTAssertEqual(ApprovalLabels.source(nil), "来源待核对")
    }

    func testChatItemParsesTimestamps() {
        let withMs = ChatItem(role: "assistant", text: "ok", at: "2026-12-06T07:00:00.123Z")
        let plain = ChatItem(role: "user", text: "hi", at: "2026-12-06T07:00:00Z")
        XCTAssertNotNil(withMs.parsedDate)
        XCTAssertNotNil(plain.parsedDate)
    }
}
