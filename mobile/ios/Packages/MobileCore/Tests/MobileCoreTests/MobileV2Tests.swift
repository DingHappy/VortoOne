import CryptoKit
import XCTest
@testable import MobileCore

private final class StubTransport: MobileV2Transport, @unchecked Sendable {
    var lastRequest: URLRequest?
    var responseData: Data = Data("{\"ok\":true}".utf8)
    var statusCode: Int = 200

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        lastRequest = request
        let resp = HTTPURLResponse(
            url: request.url!,
            statusCode: statusCode,
            httpVersion: nil,
            headerFields: nil
        )!
        return (responseData, resp)
    }
}

private struct SoftwareTestSigner: RequestSigner {
    let approvalKey = P256.Signing.PrivateKey()

    func sign(_ message: Data, with key: SigningKey) async throws -> Data {
        try approvalKey.signature(for: message).derRepresentation
    }
}

final class MobileV2Tests: XCTestCase {
    func testConversationDirectoryPinsPrivateAssistantAndSortsByActivity() {
        let conversations = V2Conversations(
            dms: [
                V2DirectMessage(
                    channelId: "dm_main",
                    with: V2DmPeer(type: "agent", id: "ag_main", name: "Vorto 助理", handle: "assistant"),
                    lastMessage: V2DmLastMessage(id: "m1", body: "早安！", createdAt: "2026-12-06T08:00:00Z", authorType: "agent"),
                    unread: 0,
                    openedAt: nil
                ),
                V2DirectMessage(
                    channelId: "pd_alice",
                    with: V2DmPeer(type: "person", id: "m_alice", name: "Alice", handle: "alice"),
                    lastMessage: V2DmLastMessage(id: "m2", body: "刚测完 iOS 2.0", createdAt: "2026-12-06T09:30:00Z", authorType: "person"),
                    unread: 2,
                    openedAt: nil
                ),
                V2DirectMessage(
                    channelId: "dm_research",
                    with: V2DmPeer(type: "agent", id: "ag_res", name: "小研", handle: "researcher"),
                    lastMessage: V2DmLastMessage(id: "m3", body: "竞品报告已完成", createdAt: "2026-12-06T09:00:00Z", authorType: "agent"),
                    unread: 0,
                    openedAt: nil
                ),
            ],
            channels: [
                V2Channel(
                    id: "ch_eng",
                    name: "产品与研发",
                    topic: "移动端 2.0 讨论",
                    visibility: "public",
                    isMember: true,
                    canRead: true,
                    createdAt: "2026-12-01T00:00:00Z",
                    unreadCount: 4,
                    mentionCount: 1,
                    muted: false,
                    lastMessage: V2ChannelLastMessage(
                        id: "m4",
                        authorType: "person",
                        authorId: "m_alice",
                        authorName: "Alice",
                        preview: "@ding 看下最新架构图",
                        createdAt: "2026-12-06T09:15:00Z"
                    ),
                    can: nil,
                    department: false
                ),
            ],
            members: [
                V2Member(userId: "m_alice", name: "Alice", email: "alice@example.com", image: nil, avatarUrl: nil, role: .member, handle: "alice", timezone: nil),
            ],
            agents: [
                V2Agent(id: "ag_main", name: "Vorto 助理", handle: "assistant", role: "总助理", ownerUserId: nil, canTalk: true, builtin: "right_hand"),
                V2Agent(id: "ag_res", name: "小研", handle: "researcher", role: "研究专员", ownerUserId: nil, canTalk: true, builtin: nil),
            ],
            agentStatus: [
                V2AgentStatus(agentId: "ag_res", status: "running", detail: "整理竞品对比"),
            ]
        )

        let all = ConversationDirectory.buildRows(from: conversations, filter: .all, search: "")
        XCTAssertEqual(all.pinnedAssistant?.id, "dm_main")
        // Mention channel comes first, then newer DM, then older agent DM
        XCTAssertEqual(all.rows.map(\.id), ["ch_eng", "pd_alice", "dm_research"])
        XCTAssertEqual(all.rows.last?.isBusy, true)

        let onlyDMs = ConversationDirectory.buildRows(from: conversations, filter: .dm, search: "")
        XCTAssertNil(onlyDMs.pinnedAssistant)
        XCTAssertEqual(onlyDMs.rows.map(\.id), ["pd_alice"])

        let onlyUnread = ConversationDirectory.buildRows(from: conversations, filter: .unread, search: "")
        XCTAssertEqual(onlyUnread.rows.map(\.id), ["ch_eng", "pd_alice"])

        let searched = ConversationDirectory.buildRows(from: conversations, filter: .all, search: "小研")
        XCTAssertEqual(searched.rows.map(\.id), ["dm_research"])
    }

    func testMentionParserExtractsAndInsertsTeammatesAndAgents() {
        let members = [
            V2Member(userId: "u1", name: "Alice Wang", email: "a@x.com", image: nil, avatarUrl: nil, role: .member, handle: "alice", timezone: nil),
        ]
        let agents = [
            V2Agent(id: "a1", name: "小研", handle: "researcher", role: "研究专员", ownerUserId: nil, canTalk: true, builtin: nil),
        ]

        let active = MentionParser.activeQuery(in: "麻烦 @res")
        XCTAssertEqual(active?.query, "res")
        let list = MentionParser.candidates(query: active!.query, members: members, agents: agents)
        XCTAssertEqual(list.count, 1)
        XCTAssertEqual(list.first?.handle, "researcher")

        let replaced = MentionParser.insert(list[0], into: "麻烦 @res")
        XCTAssertEqual(replaced, "麻烦 @researcher ")

        // Email address in middle of word must not trigger mention popup
        XCTAssertNil(MentionParser.activeQuery(in: "发邮件到 test@example"))
    }

    func testRealtimeFrameDecodingCoversCoreEvents() {
        let ready = V2RealtimeFrame.decode(from: Data("{\"type\":\"ready\",\"orgId\":\"org1\",\"userId\":\"u1\"}".utf8))
        XCTAssertEqual(ready, .ready(orgId: "org1", userId: "u1"))

        let msgJSON = """
        {"type":"event","channelId":"ch1","event":{"type":"message.created","messageId":"m1","message":{"id":"m1","channelId":"ch1","threadId":null,"author":{"type":"person","id":"u1"},"body":"hello","createdAt":"2026-12-06T09:00:00Z"}}}
        """
        if case .messageCreated(let ch, let msg) = V2RealtimeFrame.decode(from: Data(msgJSON.utf8)) {
            XCTAssertEqual(ch, "ch1")
            XCTAssertEqual(msg.body, "hello")
        } else {
            XCTFail("Expected messageCreated")
        }

        let countsJSON = "{\"type\":\"event\",\"scope\":\"user\",\"event\":{\"type\":\"notification.counts\",\"unread\":3,\"waiting\":1}}"
        XCTAssertEqual(
            V2RealtimeFrame.decode(from: Data(countsJSON.utf8)),
            .notificationCounts(unread: 3, waiting: 1)
        )
    }

    func testDecideApprovalAttachesHardwareSignatureHeaders() async throws {
        let transport = StubTransport()
        transport.responseData = Data("""
        {"id":"ap1","runId":null,"agentId":"ag1","channelId":"dm1","threadId":null,"messageId":null,"tool":"wiki_write","scope":"workspace","title":"写入文档","detail":"更新发布记录","why":null,"params":{},"status":"approved","expiresAt":"2026-12-06T12:00:00Z","createdAt":"2026-12-06T09:00:00Z","canDecide":false,"requiresLocalOwner":false,"routine":false}
        """.utf8)

        let api = MobileV2API(transport: transport)
        let signer = SoftwareTestSigner()
        let decided = try await api.decideApproval(
            origin: "https://home.example.com",
            token: "v2m_test_token_12345678901234567890123456",
            approvalId: "ap1",
            approve: true,
            deviceId: "mv2_device_01",
            signer: signer
        )
        XCTAssertEqual(decided.status, "approved")

        let req = try XCTUnwrap(transport.lastRequest)
        XCTAssertEqual(req.url?.path, "/api/mobile/v2/approvals/decide")
        XCTAssertEqual(req.value(forHTTPHeaderField: "Authorization"), "Bearer v2m_test_token_12345678901234567890123456")

        let ts = try XCTUnwrap(req.value(forHTTPHeaderField: "X-VC-Timestamp"))
        let nonce = try XCTUnwrap(req.value(forHTTPHeaderField: "X-VC-Nonce"))
        let sigB64 = try XCTUnwrap(req.value(forHTTPHeaderField: "X-VC-Signature"))
        let sigData = try XCTUnwrap(Data(base64Encoded: sigB64))
        let body = try XCTUnwrap(req.httpBody)
        let signedMessage = RequestSigning.message(
            method: "POST",
            path: "/api/mobile/v2/approvals/decide",
            body: body,
            timestamp: ts,
            nonce: nonce,
            deviceId: "mv2_device_01"
        )
        let derSig = try P256.Signing.ECDSASignature(derRepresentation: sigData)
        XCTAssertTrue(signer.approvalKey.publicKey.isValidSignature(derSig, for: signedMessage))
    }
}
