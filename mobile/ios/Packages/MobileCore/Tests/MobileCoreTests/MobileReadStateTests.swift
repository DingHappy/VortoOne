import XCTest
@testable import MobileCore

/// 只读来源的保留规则（目标来源已按 ADR-034 删掉，同样的规则用助手资料与主聊天来钉）。
final class MobileReadStateTests: XCTestCase {
    private let first = String(repeating: "a", count: 32)
    private let second = String(repeating: "b", count: 32)
    private func snapshot(instance: String? = nil, unavailable: Set<String> = [], name: String = "助手",
                          sid: String? = nil) throws -> MobileSnapshot {
        let stamp = "2026-10-26T10:00:00Z"
        func source(_ key: String, _ data: [String: Any]) -> [String: Any] {
            unavailable.contains(key) ? ["status":"unavailable", "checked_at":NSNull(), "data":NSNull()] : ["status":"current", "checked_at":stamp, "data":data]
        }
        let raw: [String: Any] = ["schema_version":1, "instance_id":instance ?? first, "sources":[
            "profile":source("profile", ["name":name]),
            "main_chat":source("main_chat", ["sid":sid.map { $0 as Any } ?? NSNull()])]]
        return try MobileAPI.decoder.decode(MobileSnapshot.self, from: JSONSerialization.data(withJSONObject: raw))
    }

    func testPartialFailureRetainsOnlyHistoricalDataWithOriginalTimestamp() throws {
        var state = MobileReadState()
        try state.accept(snapshot(), instance: first)
        let checked = state.profile.checkedDate
        try state.accept(snapshot(unavailable: ["profile"]), instance: first)
        XCTAssertEqual(state.profile.data?.name, "助手")
        XCTAssertEqual(state.profile.checkedDate, checked)
        XCTAssertEqual(state.profile.freshness, .historical)
        XCTAssertEqual(state.mainChat.freshness, .current)
        XCTAssertFalse(state.allCurrent)
        try state.accept(snapshot(name: "新名字"), instance: first)
        XCTAssertEqual(state.profile.data?.name, "新名字")
        XCTAssertTrue(state.allCurrent)
    }

    func testOtherSourceFailuresCannotReportEverythingCurrent() throws {
        for missing in ["profile", "main_chat"] {
            var state = MobileReadState()
            try state.accept(snapshot(unavailable: [missing]), instance: first)
            XCTAssertFalse(state.allCurrent)
        }
    }

    func testUnavailableBeforeFirstReadIsNotAnEmptyValue() throws {
        var state = MobileReadState()
        try state.accept(snapshot(unavailable: ["main_chat"]), instance: first)
        XCTAssertNil(state.mainChat.data)
        XCTAssertNil(state.mainChat.checkedDate)
        XCTAssertEqual(state.mainChat.freshness, .unavailable)
    }

    func testVerifiedNewValueReplacesRetainedOne() throws {
        var state = MobileReadState()
        try state.accept(snapshot(sid: "main"), instance: first)
        state.markHistorical()
        try state.accept(snapshot(sid: nil), instance: first)
        XCTAssertNil(state.mainChat.data?.sid)
        XCTAssertEqual(state.mainChat.freshness, .current)
    }

    func testChangingAssistantCannotReusePreviousRecords() throws {
        var state = MobileReadState()
        try state.accept(snapshot(), instance: first)
        try state.accept(snapshot(instance: second, unavailable: ["profile"]), instance: second)
        XCTAssertNil(state.profile.data)
        XCTAssertNil(state.profile.checkedDate)
        XCTAssertEqual(state.profile.freshness, .unavailable)
        XCTAssertEqual(state.instanceId, second)
    }

    func testRejectedSnapshotDoesNotMutateRetainedState() throws {
        var state = MobileReadState()
        try state.accept(snapshot(), instance: first)
        XCTAssertThrowsError(try state.accept(snapshot(instance: second, name: "别人的助手"), instance: first))
        XCTAssertEqual(state.instanceId, first)
        XCTAssertEqual(state.profile.data?.name, "助手")
        XCTAssertTrue(state.allCurrent)
    }

    func testBackgroundOrTransportFailureMarksAllRetainedSourcesHistorical() throws {
        var state = MobileReadState()
        try state.accept(snapshot(), instance: first)
        state.markHistorical()
        XCTAssertEqual(state.profile.freshness, .historical)
        XCTAssertEqual(state.mainChat.freshness, .historical)
        XCTAssertFalse(state.allCurrent)
        try state.accept(snapshot(unavailable: ["main_chat"]), instance: first)
        XCTAssertEqual(state.profile.freshness, .current)
        XCTAssertEqual(state.mainChat.freshness, .historical)
        state = MobileReadState()
        XCTAssertNil(state.instanceId)
        XCTAssertNil(state.profile.data)
        XCTAssertNil(state.mainChat.data)
    }

    func testRetiredGoalsSourceIsIgnored() throws {
        let raw: [String: Any] = ["schema_version":1, "instance_id":first, "sources":[
            "profile":["status":"current", "checked_at":"2026-10-26T10:00:00Z", "data":["name":"助手"]],
            "main_chat":["status":"current", "checked_at":"2026-10-26T10:00:00Z", "data":["sid":NSNull()]],
            "goals":["status":"current", "checked_at":"2026-10-26T10:00:00Z", "data":["items":[], "truncated":false]]]]
        var state = MobileReadState()
        try state.accept(MobileAPI.decoder.decode(MobileSnapshot.self, from: JSONSerialization.data(withJSONObject: raw)), instance: first)
        XCTAssertTrue(state.allCurrent)
    }
}
