import Foundation
import XCTest
@testable import MobileCore

private final class MemberStubProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: ((URLRequest) throws -> (Int, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let handler = Self.handler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (status, data) = try handler(request)
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: status,
                httpVersion: "HTTP/1.1",
                headerFields: ["Content-Type": "application/json"]
            )!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}

final class MemberAPITests: XCTestCase {
    private func makeAPI() throws -> MemberAPI {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MemberStubProtocol.self]
        let session = URLSession(configuration: config)
        return MemberAPI(entry: try AssistantEntry("https://home.example.com"), session: session)
    }

    private func json(_ value: Any) throws -> Data {
        try JSONSerialization.data(withJSONObject: value)
    }

    func testQRParsingAcceptsValidDesktopPayloadAndRejectsInvalidOnes() throws {
        let raw = #"{"v":1,"origin":"https://home.example.com:18443","member":"mem_alice","window":"0123456789abcdef0123456789abcdef"}"#
        let qr = try MemberPairingQR.parse(raw)
        XCTAssertEqual(qr.entry.displayAddress, "https://home.example.com:18443")
        XCTAssertEqual(qr.memberId, "mem_alice")
        XCTAssertEqual(qr.windowId, "0123456789abcdef0123456789abcdef")

        // Rejects insecure HTTP origin in release mode
        XCTAssertThrowsError(try MemberPairingQR.parse(
            #"{"v":1,"origin":"http://192.168.1.5:8080","member":"mem_alice","window":"0123456789abcdef0123456789abcdef"}"#
        ))
        // Rejects wrong version
        XCTAssertThrowsError(try MemberPairingQR.parse(
            #"{"v":2,"origin":"https://home.example.com","member":"mem_alice","window":"0123456789abcdef0123456789abcdef"}"#
        ))
        // Rejects bad window id
        XCTAssertThrowsError(try MemberPairingQR.parse(
            #"{"v":1,"origin":"https://home.example.com","member":"mem_alice","window":"not-hex"}"#
        ))
        // Allows HTTP loopback only when allowLoopback = true
        let loopback = try MemberPairingQR.parse(
            #"{"v":1,"origin":"http://127.0.0.1:18081","member":"mem_alice","window":"0123456789abcdef0123456789abcdef"}"#,
            allowLoopback: true
        )
        XCTAssertEqual(loopback.entry.host, "127.0.0.1")
    }

    func testTokenGeneratorMatchesServerRegexContract() {
        for _ in 0..<10 {
            let token = MemberTokenGenerator.makeDeviceToken()
            XCTAssertNotNil(token.range(of: #"^vcm_[A-Za-z0-9_-]{43}$"#, options: .regularExpression), token)
            let req = MemberTokenGenerator.makeRequestId()
            XCTAssertNotNil(req.range(of: #"^[a-f0-9]{32}$"#, options: .regularExpression), req)
        }
    }

    func testMemberPairingAndInboxFlow() async throws {
        let api = try makeAPI()
        let qr = try MemberPairingQR.parse(
            #"{"v":1,"origin":"https://home.example.com","member":"mem_alice","window":"0123456789abcdef0123456789abcdef"}"#
        )
        let token = MemberTokenGenerator.makeDeviceToken()
        let requestId = MemberTokenGenerator.makeRequestId()
        let future = Int(Date().timeIntervalSince1970) + 86_400

        MemberStubProtocol.handler = { req in
            switch (req.httpMethod, req.url?.path) {
            case ("POST", "/api/mobile/member/pairing/start"):
                return (200, try self.json([
                    "schema_version": 1,
                    "instance_id": "inst-1",
                    "id": requestId,
                    "name": "Alice iPhone",
                    "code": "ABCD-2345",
                    "expires_at": future,
                    "status": "pending",
                    "scopes": ["member:inbox"],
                    "device": NSNull(),
                ]))
            case ("POST", "/api/mobile/member/pairing/status"):
                return (200, try self.json([
                    "schema_version": 1,
                    "instance_id": "inst-1",
                    "id": requestId,
                    "name": "Alice iPhone",
                    "code": "ABCD-2345",
                    "expires_at": future,
                    "status": "approved",
                    "scopes": ["member:inbox"],
                    "device": [
                        "id": requestId,
                        "name": "Alice iPhone",
                        "created_at": future - 10,
                        "expires_at": future + 3600,
                    ],
                ]))
            case ("GET", "/api/mobile/member/inbox"):
                XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer " + token)
                XCTAssertEqual(req.value(forHTTPHeaderField: "X-VortoOne-Member"), "mem_alice")
                return (200, try self.json([
                    "items": [[
                        "id": "n1",
                        "kind": "mention",
                        "waiting": false,
                        "count": 1,
                        "latest": ["text": "@alice 请确认一下发布时间", "title": "产品发布"],
                        "readAt": NSNull(),
                        "doneAt": NSNull(),
                        "createdAt": "2026-12-06T07:00:00.000Z",
                        "updatedAt": "2026-12-06T07:00:00.000Z",
                    ]],
                    "counts": ["all": 1, "unread": 1, "mentions": 1, "waiting": 0, "reactions": 0],
                    "approvalsOnDesktop": true,
                ]))
            case ("POST", "/api/mobile/member/inbox/read"):
                return (200, try self.json(["ok": true]))
            case ("GET", "/api/mobile/member/devices"):
                return (200, try self.json([
                    "devices": [[
                        "id": requestId,
                        "name": "Alice iPhone",
                        "created_at": future - 10,
                        "expires_at": future + 3600,
                        "push": true,
                        "this": true,
                    ]],
                ]))
            case ("POST", "/api/mobile/member/logout"):
                return (200, try self.json(["ok": true]))
            default:
                return (404, Data("{}".utf8))
            }
        }

        let started = try await api.startPairing(qr: qr, requestId: requestId, deviceName: "Alice iPhone", deviceToken: token)
        XCTAssertTrue(started.isPending)
        XCTAssertEqual(started.code, "ABCD-2345")

        let approved = try await api.pairingStatus(memberId: "mem_alice", requestId: requestId, deviceToken: token)
        XCTAssertTrue(approved.isApproved)

        let cred = MemberCredential(
            origin: qr.entry.displayAddress,
            memberId: "mem_alice",
            deviceId: approved.device!.id,
            deviceName: approved.device!.name,
            token: token,
            instanceId: approved.instanceId,
            expiresAt: approved.device!.expiresAt
        )
        try cred.validate()

        let inbox = try await api.inbox(cred)
        XCTAssertEqual(inbox.items.count, 1)
        XCTAssertTrue(inbox.items[0].isUnread)
        XCTAssertEqual(inbox.items[0].displayTitle, "在 #产品发布 提到了你")
        XCTAssertEqual(inbox.items[0].displayBody, "@alice 请确认一下发布时间")
        XCTAssertTrue(inbox.approvalsOnDesktop)

        try await api.markRead(cred, ids: ["n1"])
        let devices = try await api.devices(cred)
        XCTAssertEqual(devices.count, 1)
        XCTAssertTrue(devices[0].isThisDevice)
        try await api.logout(cred)
    }
}
