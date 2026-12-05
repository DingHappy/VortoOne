import XCTest
@testable import MobileCore

final class MobileModelsTests: XCTestCase {
    private let instance = String(repeating: "a", count: 32)
    private func wire() -> [String: Any] {
        let stamp = "2026-10-26T10:00:00.123456+00:00"
        func source(_ data: [String: Any]) -> [String: Any] { ["status":"current","checked_at":stamp,"data":data] }
        return ["schema_version":1,"instance_id":instance,"sources":[
            "profile": source(["name":"助手"]), "main_chat":source(["sid":NSNull()]),
            "goals":source(["items":[["id":"personal-1","objective":"核对原生端","status":"active","next_action":"查看依据","blocker":"","revision":1]],"truncated":false])]]
    }
    private func decode(_ raw: [String: Any]) throws -> MobileSnapshot { try MobileAPI.decoder.decode(MobileSnapshot.self, from: JSONSerialization.data(withJSONObject: raw)) }
    /// 服务端两种回执：已生效（bound_at）和等 Desktop 批准（pending + 核对码）
    func testKeyBindingReceipts() throws {
        let bound = try MobileAPI.decoder.decode(KeyBinding.self, from: JSONSerialization.data(withJSONObject:
            ["ok": true, "bound_at": 1_793_550_000, "code": "AB12-CD34"]))
        XCTAssertFalse(bound.waitingApproval)
        let waiting = try MobileAPI.decoder.decode(KeyBinding.self, from: JSONSerialization.data(withJSONObject:
            ["ok": true, "pending": true, "requested_at": 1_793_550_000, "code": "AB12-CD34"]))
        XCTAssertTrue(waiting.waitingApproval)
        XCTAssertEqual(waiting.code, "AB12-CD34")
    }
    func testTimelineContractIncludesFailuresActionsAndUnknownKinds() throws {
        let data = Data(#"{"items":[{"id":"paused:1","at":"2026-11-02T10:00:00.123456+00:00","kind":"paused","title":"暂停推进","detail":"拒绝原因","status":"暂停中","tainted":false,"actions":[{"type":"resume_goal","id":"personal-one"}]},{"id":"new:1","at":"2026-11-02T10:00:00Z","kind":"future_kind","title":"新动态","detail":"","status":"","tainted":true,"actions":[]}],"unavailable":["codex_progress"],"generated_at":"2026-11-02T10:00:00Z"}"#.utf8)
        let timeline = try MobileAPI.decoder.decode(ActivityTimeline.self, from: data)
        XCTAssertEqual(timeline.items[0].actions[0].type, "resume_goal")
        XCTAssertNotNil(timeline.items[0].date)
        XCTAssertNotNil(timeline.items[1].date)
        XCTAssertEqual(timeline.items[1].kindLabel, "动态")
        XCTAssertEqual(timeline.unavailableLabels, ["Codex 进展"])
    }
    /// 对话接口的回包：回合、卡片、主要聊天记录（字段与服务端 app_turns / app_relay 一致）
    func testChatContracts() throws {
        let turn = try MobileAPI.decoder.decode(ChatTurn.self, from: JSONSerialization.data(withJSONObject: [
            "rid": "app-0123456789abcdef", "request_id": "req-00000001", "state": "waiting", "reply": "", "error": "",
            "cards": [["id": "card-abc", "text": "记成目标？", "risk": "normal", "status": "pending", "digest": String(repeating: "d", count: 64)]]]))
        XCTAssertFalse(turn.isFinished)
        XCTAssertEqual(turn.pendingCards.count, 1)
        XCTAssertFalse(turn.cards[0].needsFaceID)
        let history = try MobileAPI.decoder.decode(ChatHistory.self, from: JSONSerialization.data(withJSONObject: [
            "registered": true, "items": [["role": "user", "text": "hi", "rid": "r1", "source": "telegram-1", "at": "2026-11-02T08:00:00+00:00"],
                                          ["role": "assistant", "text": "你好", "source": "app"]]]))
        XCTAssertEqual(history.items[0].sourceLabel, "Telegram")
        XCTAssertNil(history.items[1].sourceLabel)
        XCTAssertTrue(history.items[0].isMine)
    }
    func testSnapshotMatchesOriginalContract() throws {
        let snapshot = try decode(wire()); try snapshot.validate(instance: instance)
        XCTAssertEqual(snapshot.sources.goals.data?.items.first?.statusLabel, "跟进中")
        XCTAssertNotNil(snapshot.sources.profile.checkedDate)
        XCTAssertThrowsError(try snapshot.validate(instance: String(repeating:"b",count:32)))
        var raw = wire(); raw["schema_version"] = 2
        XCTAssertThrowsError(try decode(raw).validate(instance: instance))
    }
    func testUnavailableSourcesCannotCarryFreshDataOrTimestamps() throws {
        var raw = wire(), sources = raw["sources"] as! [String: Any]
        sources["goals"] = ["status":"unavailable","checked_at":NSNull(),"data":NSNull()]; raw["sources"] = sources
        try decode(raw).validate(instance: instance)
        sources["goals"] = ["status":"unavailable","checked_at":"2026-10-26T10:00:00Z","data":NSNull()]; raw["sources"] = sources
        XCTAssertThrowsError(try decode(raw).validate(instance: instance))
    }
    func testNativeCredentialRejectsOtherTokenKindsAndDoesNotPrintSecrets() throws {
        let token = "vcn_" + String(repeating:"x",count:43)
        let raw: [String: Any] = ["schema_version":1,"token":token,"instance_id":instance,"name":"助手","expires_at":Int(Date().timeIntervalSince1970)+1000]
        let credential = try MobileAPI.decoder.decode(NativeCredential.self, from: JSONSerialization.data(withJSONObject: raw))
        try credential.validate(); XCTAssertFalse(String(reflecting:credential).contains(token))
        var bad = raw; bad["token"] = "vcm_" + String(repeating:"x",count:43)
        let invalid = try MobileAPI.decoder.decode(NativeCredential.self, from: JSONSerialization.data(withJSONObject: bad))
        XCTAssertThrowsError(try invalid.validate())
    }
}
