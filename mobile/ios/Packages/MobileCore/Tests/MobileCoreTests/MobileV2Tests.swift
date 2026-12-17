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
        let removed = #"{"type":"event","scope":"user","event":{"type":"notification.removed","id":"n1"}}"#
        XCTAssertEqual(V2RealtimeFrame.decode(from: Data(removed.utf8)), .notificationRemoved(id: "n1"))
    }

    func testProgressProxyRequiresMatchingServerAuthorAndShowsAnsweredInboxState() throws {
        let json = """
        {"id":"m1","channelId":"ch1","author":{"type":"agent","id":"personal-proxy:u1"},"body":"评审中",
         "createdAt":"2026-12-06T09:00:00Z","meta":{"personalProxy":{"onBehalfOfUserId":"u1", "onBehalfOfName":"Alex",
         "source":{"channelId":"ch1","messageId":"m0"}}}}
        """
        let decoder = JSONDecoder()
        let message = try decoder.decode(V2Message.self, from: Data(json.utf8))
        XCTAssertEqual(message.personalProxy?.onBehalfOfName, "Alex")
        XCTAssertEqual(message.personalProxy?.sourceMessageId, "m0")
        let forged = json.replacingOccurrences(of: "personal-proxy:u1", with: "ordinary-agent")
        XCTAssertNil(try decoder.decode(V2Message.self, from: Data(forged.utf8)).personalProxy)

        let inbox = """
        {"id":"n1","kind":"mention","waiting":false,"actors":[],"count":1,"source":{"channelId":"ch1"},
         "latest":{"title":"退款"},"request":{"kind":"progress","state":"answered"},
         "createdAt":"2026-12-06T09:00:00Z","updatedAt":"2026-12-06T09:00:01Z"}
        """
        let notice = try decoder.decode(V2Notification.self, from: Data(inbox.utf8))
        XCTAssertEqual(notice.headline, "我的助理已代答 · 退款")
        XCTAssertTrue(notice.isUnread)
    }

    func testWorkStopReopensItsOriginalReplyEvenWhenAlreadyRead() throws {
        let data = """
        {"id":"n1","kind":"work_blocked","waiting":true,"actors":[],"count":1,
         "source":{"channelId":"ch","threadId":"topic","messageId":"reply","issueNumber":7},
         "latest":{"title":"#7 修复通知","text":"本轮未完成"},
         "readAt":"now","createdAt":"now","updatedAt":"now"}
        """
        let notice = try JSONDecoder().decode(V2Notification.self, from: Data(data.utf8))
        XCTAssertTrue(notice.isWorkWaiting)
        XCTAssertFalse(notice.isUnread)
        XCTAssertEqual(notice.headline, "工作遇到阻碍 · #7 修复通知")
        XCTAssertEqual(notice.source.threadId, "topic")
        XCTAssertEqual(notice.source.messageId, "reply")
    }

    func testWorkNoticeKeepsItsOriginalTopicAndPaginatesIndependentlyOfUnread() throws {
        let page = """
        {"items":[{"id":"n1","kind":"mission_decision","waiting":true,"actors":[],"count":1,
         "source":{"channelId":"ch1","threadId":"t1","messageId":"m1"},"latest":{"title":"退款"},
         "readAt":"2026-12-06T09:00:00Z","createdAt":"2026-12-06T09:00:00Z","updatedAt":"2026-12-06T09:00:00Z"}],
         "counts":{"waiting":61,"unread":0},"nextCursor":"60"}
        """
        let response = try JSONDecoder().decode(V2NotificationsResponse.self, from: Data(page.utf8))
        let notice = try XCTUnwrap(response.items.first)
        XCTAssertEqual(response.nextCursor, 60)
        XCTAssertEqual(response.counts?["waiting"], 61)
        XCTAssertTrue(notice.isWorkWaiting)
        XCTAssertFalse(notice.isUnread)
        XCTAssertEqual(notice.headline, "等你决定 · 退款")
        XCTAssertEqual(notice.source.threadId, "t1")
        XCTAssertEqual(notice.source.messageId, "m1")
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

    func testThinPlatformOAuthAndInviteRedeemAndAssertionWithInviteToken() async throws {
        final class MockTransport: MobileV2Transport, @unchecked Sendable {
            var requests: [URLRequest] = []
            func data(for request: URLRequest) async throws -> (Data, URLResponse) {
                requests.append(request)
                let url = request.url!
                let path = url.path
                let body: String
                switch path {
                case "/oauth/token":
                    body = #"{"access_token":"plat_acc_1","refresh_token":"plat_ref_1","token_type":"Bearer","expires_in":900}"#
                case "/v1/homes":
                    body = #"{"homes":[{"homeId":"h1","name":"研发总部","endpoint":"https://h1.vorto.test","role":"owner","online":true,"unreadCount":3}]}"#
                case "/v1/invites/redeem":
                    body = #"{"homeId":"h2","name":"设计团队","endpoint":"https://h2.vorto.test","role":"member","homeInviteToken":"local_inv_abc","assertion":"jwt.part.sig","expiresIn":60}"#
                case "/v1/assertions/bind":
                    body = #"{"assertion":"bind.jwt.sig","alg":"HS256","homeId":"h2","expiresIn":60}"#
                case "/api/mobile/v2/account/bind-platform":
                    body = #"{"ok":true,"homeId":"h2","role":"member","issuer":"https://account.vortotech.com","subject":"42","homeRegistered":false,"platformSynced":true}"#
                case "/v1/push/register":
                    body = #"{"ok":true}"#
                case "/api/mobile/v2/session/exchange":
                    body = #"{"token":"v2m_member_new","homeId":"h2","role":"member","memberId":"m_9","device":{"deviceId":"d9","name":"iPhone","platform":"ios","role":"member","createdAt":"2026-12-06T00:00:00Z","lastSeenAt":"2026-12-06T00:00:00Z","expiresAt":"2027-01-05T00:00:00Z","hasDeviceKey":false,"hasApprovalKey":false,"pushRegistered":false,"current":true}}"#
                default:
                    let resp = HTTPURLResponse(url: url, statusCode: 403, httpVersion: nil, headerFields: nil)!
                    return (Data(#"{"error":"该邀请码仅限受邀邮箱本人使用"}"#.utf8), resp)
                }
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!
                return (Data(body.utf8), resp)
            }
        }

        let transport = MockTransport()
        let api = MobileV2API(transport: transport)

        let tokens = try await api.exchangeOAuthCode(
            platformOrigin: "https://account.vortotech.com",
            code: "auth_code_1",
            codeVerifier: "verifier_12345"
        )
        XCTAssertEqual(tokens.accessToken, "plat_acc_1")
        XCTAssertEqual(tokens.refreshToken, "plat_ref_1")
        let oauthBody = String(data: transport.requests[0].httpBody ?? Data(), encoding: .utf8) ?? ""
        XCTAssertTrue(oauthBody.contains("grant_type=authorization_code"))
        XCTAssertTrue(oauthBody.contains("client_id=vortocode-mobile-ios"))

        let homes = try await api.fetchPlatformWorkspaces(
            platformOrigin: "https://account.vortotech.com",
            accessToken: tokens.accessToken
        )
        XCTAssertEqual(homes.count, 1)
        XCTAssertEqual(homes[0].homeId, "h1")
        XCTAssertEqual(homes[0].online, true)

        let redeemed = try await api.redeemPlatformInvite(
            platformOrigin: "https://account.vortotech.com",
            accessToken: tokens.accessToken,
            code: "inv_xyz"
        )
        XCTAssertEqual(redeemed.homeInviteToken, "local_inv_abc")
        XCTAssertEqual(redeemed.endpoint, "https://h2.vorto.test")

        let sess = try await api.exchangeAssertion(
            origin: redeemed.endpoint,
            assertion: redeemed.assertion,
            inviteToken: redeemed.homeInviteToken,
            deviceName: "Test iPhone"
        )
        XCTAssertEqual(sess.token, "v2m_member_new")
        XCTAssertEqual(sess.role, .member)
        let exchangeBody = String(data: transport.requests.last?.httpBody ?? Data(), encoding: .utf8) ?? ""
        XCTAssertTrue(exchangeBody.contains("local_inv_abc"))

        let bindAssertion = try await api.mintBindAssertion(
            platformOrigin: "https://account.vortotech.com",
            accessToken: tokens.accessToken,
            homeId: "h2"
        )
        XCTAssertEqual(bindAssertion, "bind.jwt.sig")

        let bound = try await api.bindPlatformAccount(
            origin: "https://h2.vorto.test",
            token: sess.token,
            assertion: bindAssertion
        )
        XCTAssertTrue(bound.ok)
        XCTAssertTrue(bound.platformSynced)
        XCTAssertEqual(bound.subject, "42")

        try await api.registerPlatformPush(
            platformOrigin: "https://account.vortotech.com",
            accessToken: tokens.accessToken,
            apnsToken: String(repeating: "ab", count: 32),
            publicKey: "BPubKeyBase64",
            platform: "ios"
        )
        try await api.unregisterPlatformPush(
            platformOrigin: "https://account.vortotech.com",
            accessToken: tokens.accessToken,
            apnsToken: String(repeating: "ab", count: 32)
        )
        XCTAssertEqual(transport.requests.last?.httpMethod, "DELETE")

        // Flat platform error string decodes cleanly
        do {
            _ = try await api.fetchPlatformMe(platformOrigin: "https://account.vortotech.com", accessToken: "bad")
            XCTFail("Expected forbidden error")
        } catch let MobileV2APIError.forbidden(msg) {
            XCTAssertEqual(msg, "该邀请码仅限受邀邮箱本人使用")
        }
    }

    func testAttachmentParserWorkbenchAndAppearanceSync() async throws {
        let parsed = V2MessageAttachmentParser.parse("请审阅以下文档\n\n[📎 发布清单.md](vorto-artifact://art_001)\n[📎 架构图.png](vorto-artifact://art_002)")
        XCTAssertEqual(parsed.cleanBody, "请审阅以下文档")
        XCTAssertEqual(parsed.attachments.count, 2)
        XCTAssertEqual(parsed.attachments[0].id, "art_001")
        XCTAssertEqual(parsed.attachments[0].name, "发布清单.md")
        XCTAssertFalse(parsed.attachments[0].isImage)
        XCTAssertEqual(parsed.attachments[1].id, "art_002")
        XCTAssertTrue(parsed.attachments[1].isImage)

        let transport = StubTransport()
        transport.responseData = Data("""
        {
          "teamMode": {"memberCount": 3, "isPersonal": false},
          "workingRuns": [{"runId": "r1", "agentId": "ag_res", "agentName": "小研", "status": "running", "detail": "梳理 Q4 竞品矩阵"}],
          "missions": [{"id": "m1", "title": "iOS 2.0 体验统一", "goal": "对齐桌面端与移动端", "status": "active", "agentId": "ag_code", "plan": {"version": 1, "done": 2, "total": 4}}],
          "missionCounts": {"active": 1, "waitingYou": 0, "closed": 2},
          "proposals": [{"id": "p1", "title": "补充团队移动端规范", "status": "pending"}],
          "routines": [{"id": "rt1", "name": "每日研发晨报", "schedule": "工作日 09:00", "enabled": true}],
          "artifacts": [{"id": "art_1", "title": "移动端评测报告", "kind": "document"}],
          "wikiPages": [{"slug": "mobile-release", "title": "移动端发布手册", "folder": "研发流程"}]
        }
        """.utf8)

        let api = MobileV2API(transport: transport)
        let wb = try await api.workbench(origin: "https://home.example.com", token: "v2m_tok")
        XCTAssertEqual(wb.teamMode?.isPersonal, false)
        XCTAssertEqual(wb.workingRuns.first?.displaySubtitle, "梳理 Q4 竞品矩阵")
        XCTAssertEqual(wb.missions.first?.progressFraction, 0.5)
        XCTAssertEqual(wb.artifacts.first?.kindLabel, "文档")
        XCTAssertEqual(wb.wikiPages.first?.slug, "mobile-release")

        transport.responseData = Data(#"{"id":"chatt_9","title":"demo.png","filename":"demo.png","mimeType":"image/png","size":4,"kind":"file"}"#.utf8)
        let ref = try await api.uploadAttachment(
            origin: "https://home.example.com",
            token: "v2m_tok",
            filename: "demo.png",
            mimeType: "image/png",
            data: Data([1, 2, 3, 4]),
            channelId: "ch_design"
        )
        XCTAssertEqual(ref.id, "chatt_9")
        XCTAssertTrue(ref.isImage)
        let uploadBody = String(data: transport.lastRequest?.httpBody ?? Data(), encoding: .utf8) ?? ""
        XCTAssertTrue(uploadBody.contains("ch_design"))
    }

    // MARK: - Structured discussions (ADR-038 step 6)

    private static let discussionId = "dsc_" + String(repeating: "a", count: 32)

    private static let discussionJSON = """
    {"id":"\(discussionId)","state":"deciding","round":1,"rounds":2,"question":"导出要不要支持 Excel？",
     "initiator":"m_alice","initiatorKind":"member",
     "authors":[{"handle":"pm","state":"done","error":null},{"handle":"gem","state":"failed","error":"额度用完了"}],
     "critic":"critic","summarizer":"pm","calls":5,"maxCalls":12,"threadId":"msg_1","cardMessageId":"msg_1",
     "memo":{"options":[{"title":"只做 CSV","summary":"先做 CSV","pros":"快","sources":[1]},
                        {"title":"直接做 Excel","summary":"上 xlsx","sources":[1,2]}],
             "questions":["要不要限制 5 万行？"],"recommend":1,"recommend_reason":"先快速上线"},
     "memoPage":"export","memoMessageId":"msg_2","choice":null,"note":null,"reason":null,
     "decidedBy":null,"decidedAt":null,"createdAt":"2026-12-10T09:00:00Z",
     "running":[],"canStop":true,"canDecide":true}
    """

    func testDiscussionCardRefOnlyAcceptsDiscussionKindsAndRealIds() {
        let memo = V2DiscussionCardRef(meta: ["specCard": .object(["kind": .string("memo"), "id": .string(Self.discussionId)])])
        XCTAssertEqual(memo?.id, Self.discussionId)
        XCTAssertEqual(memo?.isMemo, true)
        let card = V2DiscussionCardRef(meta: ["specCard": .object(["kind": .string("discussion"), "id": .string(Self.discussionId)])])
        XCTAssertEqual(card?.isMemo, false)
        XCTAssertNil(V2DiscussionCardRef(meta: ["specCard": .object(["kind": .string("review"), "id": .string(Self.discussionId)])]))
        XCTAssertNil(V2DiscussionCardRef(meta: ["specCard": .object(["kind": .string("memo"), "id": .string("dsc_../plan")])]))
        XCTAssertNil(V2DiscussionCardRef(meta: nil))
    }

    func testDiscussionDecodesTheMemoAndNamesWhereEachOptionCameFrom() throws {
        let discussion = try JSONDecoder().decode(V2Discussion.self, from: Data(Self.discussionJSON.utf8))
        XCTAssertEqual(discussion.stateLabel, "等拍板")
        XCTAssertTrue(discussion.canDecide && discussion.isOpen && discussion.needsRefresh)
        XCTAssertEqual(discussion.memo?.recommendReason, "先快速上线")
        XCTAssertEqual(discussion.authors[1].stateLabel, "没交")
        let second = try XCTUnwrap(discussion.memo?.options[1])
        XCTAssertEqual(discussion.sourcesLabel(second), "方案 1（@pm）、方案 2（@gem）")
    }

    func testDecidingADiscussionPostsTheChosenOptionToTheGateway() async throws {
        let transport = StubTransport()
        transport.responseData = Data(Self.discussionJSON.replacingOccurrences(of: "\"deciding\"", with: "\"decided\"").utf8)
        let api = MobileV2API(transport: transport)
        let decided = try await api.decideDiscussion(
            origin: "https://home.example.com",
            token: "v2m_test_token_12345678901234567890123456",
            channelId: "ch_product",
            id: Self.discussionId,
            option: 2,
            note: "先试试"
        )
        XCTAssertEqual(decided.state, "decided")
        XCTAssertFalse(decided.needsRefresh)
        let req = try XCTUnwrap(transport.lastRequest)
        XCTAssertEqual(req.url?.path, "/api/mobile/v2/discussions/decide")
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: req.httpBody ?? Data()) as? [String: Any])
        XCTAssertEqual(body["option"] as? Int, 2)
        XCTAssertEqual(body["channelId"] as? String, "ch_product")
        XCTAssertEqual(body["note"] as? String, "先试试")
    }

    // MARK: - Topic goals (ADR-038 step 7)

    private static let goalId = "mission-" + String(repeating: "a", count: 32)

    private static let goalJSON = """
    {"mission":{"id":"\(goalId)","threadId":"msg_1","channelId":"ch_1","agentId":"ag_1","ownerId":"u_owner",
                "executor":"agent","title":"整理差评","goal":"把上周的差评分好类","findings":[],"openQuestion":null,
                "status":"active","repoDir":"","resumeTasks":true,"commandApproval":"always",
                "plan":{"version":2,"done":1,"total":3,"waiting":1,"doing":1,
                        "items":[{"id":"p1","title":"拉数据","status":"done"},{"id":"p2","title":"分类","status":"doing"}]},
                "pending":{"decisions":1,"provisional":1,"reviews":0,"commands":0,"deliveries":1},
                "runningTasks":1,"machine":null,"needsComputer":false,"role":"decide","canAct":true,"canManage":false,
                "canClose":true,"setBy":true,"createdAt":"2026-12-10T09:00:00Z","startedAt":"2026-12-10T09:01:00Z",
                "pausedAt":null,"closedAt":null,"closeReason":null,"wikiPageId":null},
     "decisions":[{"id":"decision-1","missionId":"\(goalId)","taskId":"t1","messageId":"msg_2","question":"按渠道还是按问题分？",
                   "options":["按渠道","按问题"],"recommendation":"按问题","why":"更好行动","impact":null,"blocking":true,
                   "status":"pending","chosen":null,"chosenBy":null,"chosenAt":null,"opinions":[],"createdAt":"2026-12-10T09:02:00Z"}],
     "deliveries":[{"id":"delivery-1","missionId":"\(goalId)","taskId":"t2","messageId":"msg_3","auto":false,
                    "summary":"分好了 5 类","artifactIds":[],"paths":[],
                    "checklist":[{"id":"c1","text":"每类有例子","checkedBy":["u_owner"]}],
                    "status":"pending","note":null,"saveToWiki":false,"decidedBy":null,"decidedAt":null,
                    "createdAt":"2026-12-10T09:03:00Z"}]}
    """

    func testGoalCardRefReadsDecisionAndDeliveryCardsAndRejectsUnsafeIds() {
        let decision = V2GoalCardRef(meta: ["missionDecision": .object(["missionId": .string(Self.goalId), "id": .string("decision-1")])])
        XCTAssertEqual(decision?.missionId, Self.goalId)
        XCTAssertEqual(decision?.isDelivery, false)
        let delivery = V2GoalCardRef(meta: ["missionDelivery": .object(["missionId": .string(Self.goalId), "id": .string("delivery-1")])])
        XCTAssertEqual(delivery?.isDelivery, true)
        XCTAssertNil(V2GoalCardRef(meta: ["missionDecision": .object(["missionId": .string("../x"), "id": .string("d")])]))
        XCTAssertNil(V2GoalCardRef(meta: ["missionDelivery": .object(["missionId": .string(Self.goalId), "id": .string("a/b")])]))
        XCTAssertNil(V2GoalCardRef(meta: ["missionSuggestion": .object(["missionId": .string(Self.goalId), "id": .string("d")])]))
        XCTAssertNil(V2GoalCardRef(meta: nil))
    }

    func testGoalViewDecodesTheDesktopMissionShapeAndCountsWhatWaitsForDeciders() throws {
        let view = try JSONDecoder().decode(V2GoalView.self, from: Data(Self.goalJSON.utf8))
        let goal = try XCTUnwrap(view.mission)
        XCTAssertEqual(goal.statusLabel, "正在推进")
        XCTAssertTrue(goal.mayAct && goal.isOpen && goal.needsRefresh)
        XCTAssertEqual(goal.waitingCount, 3)
        XCTAssertEqual(goal.progressFraction, 1.0 / 3.0, accuracy: 0.001)
        XCTAssertEqual(view.decision("decision-1")?.options, ["按渠道", "按问题"])
        XCTAssertEqual(view.delivery("delivery-1")?.checklist.first?.checkedBy, ["u_owner"])

        let none = try JSONDecoder().decode(V2GoalView.self, from: Data(#"{"mission":null,"decisions":[],"deliveries":[]}"#.utf8))
        XCTAssertNil(none.mission)
    }

    func testGoalActionsPostToTheGatewayRoutes() async throws {
        let transport = StubTransport()
        transport.responseData = Data(Self.goalJSON.utf8)
        let api = MobileV2API(transport: transport)
        let origin = "https://home.example.com"
        let token = "v2m_test_token_12345678901234567890123456"

        _ = try await api.goal(origin: origin, token: token, threadId: "msg_1")
        var req = try XCTUnwrap(transport.lastRequest)
        XCTAssertEqual(req.url?.path, "/api/mobile/v2/goal")
        XCTAssertEqual(req.url?.query, "threadId=msg_1")

        _ = try await api.decideGoal(origin: origin, token: token, id: Self.goalId, decisionId: "decision-1", option: "按问题")
        req = try XCTUnwrap(transport.lastRequest)
        XCTAssertEqual(req.url?.path, "/api/mobile/v2/goals/decide")
        var body = try XCTUnwrap(JSONSerialization.jsonObject(with: req.httpBody ?? Data()) as? [String: Any])
        XCTAssertEqual(body["option"] as? String, "按问题")
        XCTAssertEqual(body["decisionId"] as? String, "decision-1")

        _ = try await api.concludeGoalDelivery(origin: origin, token: token, id: Self.goalId, deliveryId: "delivery-1",
                                               action: "changes", note: "再补两条")
        req = try XCTUnwrap(transport.lastRequest)
        XCTAssertEqual(req.url?.path, "/api/mobile/v2/goals/deliveries")
        body = try XCTUnwrap(JSONSerialization.jsonObject(with: req.httpBody ?? Data()) as? [String: Any])
        XCTAssertEqual(body["action"] as? String, "changes")
        XCTAssertEqual(body["note"] as? String, "再补两条")

        _ = try await api.controlGoal(origin: origin, token: token, id: Self.goalId, action: "pause")
        req = try XCTUnwrap(transport.lastRequest)
        XCTAssertEqual(req.url?.path, "/api/mobile/v2/goals/control")
        body = try XCTUnwrap(JSONSerialization.jsonObject(with: req.httpBody ?? Data()) as? [String: Any])
        XCTAssertEqual(body["action"] as? String, "pause")
    }
}

extension MobileV2Tests {
    func testAdminReadsGoToTheReadOnlyGatewayRoutesAndDecodeTheDesktopShapes() async throws {
        let transport = StubTransport()
        let api = MobileV2API(transport: transport)
        let origin = "https://home.example.com"
        let token = "v2m_test_token_12345678901234567890123456"

        transport.responseData = Data("""
        {"month":"2026-12","since":"2026-12-01","until":"2026-12-14","totalUsd":1.5,"plansOnly":false,"limitsOn":false,
         "people":[{"userId":"owner-1","name":"老板","owner":true,"runs":2,"costUsd":1.0,"roleIds":[],"agents":[]},
                   {"userId":"m_aaaaaaaaaaaa","name":"小王","owner":false,"runs":1,"costUsd":0.5,"roleIds":["admins"]}],
         "live":[]}
        """.utf8)
        let usage = try await api.usagePeople(origin: origin, token: token, month: "2026-12")
        var req = try XCTUnwrap(transport.lastRequest)
        XCTAssertEqual(req.httpMethod, "GET")
        XCTAssertEqual(req.url?.path, "/api/mobile/v2/usage")
        XCTAssertEqual(req.url?.query, "view=people&month=2026-12")
        XCTAssertEqual(usage.totalUsd, 1.5)
        XCTAssertEqual(usage.people.map(\.name), ["老板", "小王"])

        transport.responseData = Data("""
        {"rows":[{"id":"a1","at":"2026-12-14T03:00:00+00:00","runId":null,"channelId":null,"channel":null,
                  "onBehalfOf":null,"approval":null,"secret":null,
                  "actor":{"type":"person","id":"m_aaaaaaaaaaaa","name":"小王"},"action":"role.created",
                  "target":{"type":"role","id":"r1"},"details":{"item":"space.manage_posts"},"outcome":"done"}],
         "next":"a1","status":"ok"}
        """.utf8)
        let page = try await api.teamAudit(origin: origin, token: token, before: "a0")
        req = try XCTUnwrap(transport.lastRequest)
        XCTAssertEqual(req.httpMethod, "GET")
        XCTAssertEqual(req.url?.path, "/api/mobile/v2/audit")
        XCTAssertEqual(req.url?.query, "before=a0")
        XCTAssertEqual(page.rows.first?.actor.name, "小王")
        XCTAssertEqual(page.rows.first?.action, "role.created")
        XCTAssertEqual(page.next, "a1")
        XCTAssertEqual(page.rows.first?.actionText, "创建了一个身份组")
    }

    func testAuditActionsReadLikeTheDesktop() throws {
        func text(_ action: String) throws -> String {
            let json = #"{"id":"x","at":"2026-12-14T00:00:00+00:00","action":"\#(action)","actor":{"type":"person"}}"#
            return try JSONDecoder().decode(V2AuditRow.self, from: Data(json.utf8)).actionText
        }
        XCTAssertEqual(try text("member.role_changed"), "更改了一位成员的角色")
        XCTAssertEqual(try text("invitation.sent"), "发送了一个邀请")
        XCTAssertEqual(try text("credential.deleted"), "删除了一个 AI 密钥")
        XCTAssertEqual(try text("routine.stopped"), "停止了一项例行工作")
        XCTAssertEqual(try text("spec.change_declined"), "退回了一份规格书")
        XCTAssertEqual(try text("mail.shown"), "查看了一封邮件")
        XCTAssertEqual(try text("mail_account.connected"), "连接了一个邮箱账号")
        XCTAssertEqual(try text("something.new"), "更改了工作区")
        XCTAssertEqual(try text("odd"), "odd")
    }
}
