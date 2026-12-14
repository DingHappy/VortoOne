"""Mobile Gateway v2（ADR-036）完整行为与安全契约测试。

覆盖：
1. 成员 external_identity 绑定、唯一性约束、查找与移出即撤销；
2. 统一登录平台短期断言（HS256 + Ed25519）核验、防跨家（aud）、防过期、防重放（jti）；
3. 自建空间邮箱直连登录（Owner + Member）与开关关闭；
4. 全链路协同：频道建群/加入/实时发消息/表情回应、真人私聊、动态收件箱、跨权限隔离；
5. 所有者审批强制 Secure Enclave P-256 批准钥匙硬件签名 + 防重放 nonce；
6. WebSocket /api/mobile/v2/ws 所有者与成员握手鉴权；
7. 内部桥防伪造（错误密钥/越权非白名单路径一律拒绝）。
"""
from __future__ import annotations

import base64
import json
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from fastapi.testclient import TestClient
import pytest

from src.agents.principal import OWNER, Principal
from src.gateway import mobile_signing as signing
from src.gateway.account_access import AccountIdentity
from src.gateway.account_registration import AccountRegistration
from src.gateway.account_service import AccountSession
from src.gateway.mobile_v2_sessions import (
    AssertionRejected,
    mint_hs256_assertion,
    verify_platform_assertion,
)
from src.workflow.home_identity import ensure_home_identity
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.owner_account import OwnerAccount


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _mint_eddsa_assertion(private_key, *, issuer: str, subject: str, home_id: str, ttl: int = 60, jti: str) -> str:
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "EdDSA", "typ": "vortoone-mobile-assertion"}, separators=(",", ":")).encode())
    payload = _b64url(
        json.dumps(
            {"iss": issuer, "sub": subject, "aud": home_id, "iat": now, "exp": now + ttl, "jti": jti},
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = private_key.sign(signing_input)
    return f"{header}.{payload}.{_b64url(sig)}"


def _p256_keypair():
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_raw = priv.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    return priv, base64.b64encode(pub_raw).decode("ascii")


def _sign_headers(priv, *, device_id: str, method: str, path: str, body: bytes, nonce: str = "nonce_abcdef1234567890"):
    ts = str(int(time.time()))
    msg = signing.message(method=method, path=path, body=body, timestamp=ts, nonce=nonce, device_id=device_id)
    sig = priv.sign(msg, ec.ECDSA(hashes.SHA256()))
    return {
        "X-VC-Timestamp": ts,
        "X-VC-Nonce": nonce,
        "X-VC-Signature": base64.b64encode(sig).decode("ascii"),
    }


def _add_member(root: str, owner_headers: dict, app, *, email: str, name: str, password: str) -> tuple[str, str]:
    from src.web import app_views as views

    org_id = views.home_id(root)
    origin = {"Origin": "http://testserver"}
    owner_client = TestClient(app, headers=origin)
    inv = owner_client.post(
        f"/api/app/organizations/{org_id}/invitations",
        json={"email": email},
        headers={**owner_headers, **origin},
    )
    assert inv.status_code in (200, 201), inv.text
    token = inv.json()["url"].rsplit("/", 1)[1]
    member_client = TestClient(app, headers=origin)
    signup = member_client.post(
        "/api/auth/sign-up/email",
        json={"name": name, "email": email, "password": password},
        headers={**origin, "x-invitation-token": token},
    )
    assert signup.status_code == 200, signup.text
    acc = member_client.post(f"/api/app/invitations/{token}/accept", json={}, headers=origin)
    assert acc.status_code == 200, acc.text
    member_id = member_client.get("/api/app/me", headers=origin).json()["user"]["id"]
    acct_id = MemberAccounts(root).account_of(member_id)
    assert acct_id is not None
    return member_id, acct_id


@pytest.fixture
def workspace_env(tmp_path, monkeypatch):
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "test-owner-secret-token")
    monkeypatch.setenv("VORTOONE_PLATFORM_ISSUER", "https://account.vortotech.com")
    monkeypatch.setenv("VORTOONE_PLATFORM_ASSERTION_SECRET", "platform-assertion-hmac-secret-0123456789")
    monkeypatch.setenv("VORTOONE_MOBILE_V2_EMAIL_LOGIN", "1")
    home_id = ensure_home_identity(str(tmp_path))["home_instance_id"]

    # 认领所有者账号（邮箱+密码）并登记平台归属
    owner_acct = OwnerAccount(str(tmp_path))
    claim_tok, _ = owner_acct.claim_link()
    owner_acct.claim(claim_tok, "Owner Ding", "owner@example.com", "OwnerPass123!")

    reg_session = AccountSession(
        identity=AccountIdentity(issuer="https://account.vortotech.com", subject="sub_owner_1"),
        device_id=1,
    )
    AccountRegistration(str(tmp_path)).register(reg_session, "Vorto Team Home", revision=0)

    # 通过正式邀请流加入团队成员 Alice 并绑定外部平台身份
    owner_headers = {"Authorization": "Bearer test-owner-secret-token"}
    alice_id, alice_acct_id = _add_member(
        str(tmp_path),
        owner_headers,
        app,
        email="alice@example.com",
        name="Alice",
        password="AlicePass123!",
    )
    MemberAccounts(str(tmp_path)).bind_external_identity(alice_id, "https://account.vortotech.com", "sub_alice_1")

    return {
        "root": str(tmp_path),
        "home_id": home_id,
        "alice_id": alice_id,
        "alice_acct_id": alice_acct_id,
        "owner_headers": owner_headers,
        "app": app,
    }


def test_member_external_identity_binding_and_uniqueness(workspace_env):
    root = workspace_env["root"]
    accounts = MemberAccounts(root)
    found = accounts.find_by_external_identity("https://account.vortotech.com/", "sub_alice_1")
    assert found is not None
    assert found["member"] == workspace_env["alice_id"]

    # 另一个成员不得绑定同一平台身份
    bob_id, _ = _add_member(
        root,
        workspace_env["owner_headers"],
        workspace_env["app"],
        email="bob@example.com",
        name="Bob",
        password="BobPass123!",
    )
    with pytest.raises(ValueError, match="已绑定"):
        accounts.bind_external_identity(bob_id, "https://account.vortotech.com", "sub_alice_1")

    assert accounts.unbind_external_identity(workspace_env["alice_id"]) is True
    assert accounts.find_by_external_identity("https://account.vortotech.com", "sub_alice_1") is None


def test_platform_assertion_eddsa_and_security_guards(workspace_env):
    home_id = workspace_env["home_id"]
    priv = ed25519.Ed25519PrivateKey.generate()
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")

    valid = _mint_eddsa_assertion(
        priv,
        issuer="https://account.vortotech.com",
        subject="sub_alice_1",
        home_id=home_id,
        ttl=60,
        jti="jti_eddsa_valid_1234567890",
    )
    verified = verify_platform_assertion(
        valid,
        expected_home_id=home_id,
        expected_issuer="https://account.vortotech.com",
        public_key_pem=pub_pem,
    )
    assert verified.subject == "sub_alice_1" and verified.home_id == home_id

    # 跨家 aud 必须拒绝
    wrong_aud = _mint_eddsa_assertion(
        priv,
        issuer="https://account.vortotech.com",
        subject="sub_alice_1",
        home_id="other_home_id",
        ttl=60,
        jti="jti_eddsa_wrong_aud_123456",
    )
    with pytest.raises(AssertionRejected, match="当前空间"):
        verify_platform_assertion(
            wrong_aud,
            expected_home_id=home_id,
            expected_issuer="https://account.vortotech.com",
            public_key_pem=pub_pem,
        )

    # 有效期过长必须拒绝
    too_long = _mint_eddsa_assertion(
        priv,
        issuer="https://account.vortotech.com",
        subject="sub_alice_1",
        home_id=home_id,
        ttl=600,
        jti="jti_eddsa_too_long_1234567",
    )
    with pytest.raises(AssertionRejected, match="上限"):
        verify_platform_assertion(
            too_long,
            expected_home_id=home_id,
            expected_issuer="https://account.vortotech.com",
            public_key_pem=pub_pem,
        )


def test_mobile_v2_end_to_end_collaboration_and_security(workspace_env, monkeypatch):
    from src.web import app_views as views
    from src.web.server import app

    home_id = workspace_env["home_id"]
    org_id = views.home_id(workspace_env["root"])
    secret = "platform-assertion-hmac-secret-0123456789"
    issuer = "https://account.vortotech.com"

    client = TestClient(app)
    if True:
        # 1. Discovery 公开可读
        disc = client.get("/api/mobile/v2/discovery")
        assert disc.status_code == 200
        assert disc.json()["homeId"] == home_id
        assert disc.json()["platformAssertionEnabled"] is True

        # 2. Owner 用平台断言登录，且同一断言不可重放
        owner_jwt = mint_hs256_assertion(secret=secret, issuer=issuer, subject="sub_owner_1", home_id=home_id)
        ex_owner = client.post("/api/mobile/v2/session/exchange", json={"assertion": owner_jwt, "deviceName": "Ding iPhone"})
        assert ex_owner.status_code == 200, ex_owner.text
        owner_tok = ex_owner.json()["token"]
        owner_dev_id = ex_owner.json()["device"]["deviceId"]
        assert ex_owner.json()["role"] == "owner"

        replay = client.post("/api/mobile/v2/session/exchange", json={"assertion": owner_jwt})
        assert replay.status_code == 401

        # 3. Member 用平台断言登录
        alice_jwt = mint_hs256_assertion(secret=secret, issuer=issuer, subject="sub_alice_1", home_id=home_id)
        ex_alice = client.post("/api/mobile/v2/session/exchange", json={"assertion": alice_jwt, "deviceName": "Alice iPhone"})
        assert ex_alice.status_code == 200, ex_alice.text
        alice_tok = ex_alice.json()["token"]
        assert ex_alice.json()["role"] == "member"

        # 4. 未绑定陌生平台主体拒绝 403
        stranger_jwt = mint_hs256_assertion(secret=secret, issuer=issuer, subject="sub_stranger", home_id=home_id)
        assert client.post("/api/mobile/v2/session/exchange", json={"assertion": stranger_jwt}).status_code == 403

        # 5. 自建空间邮箱直连登录也可用（Member & Owner），错密码 401
        email_ok = client.post(
            "/api/mobile/v2/session/email",
            json={"email": "alice@example.com", "password": "AlicePass123!", "deviceName": "Alice iPad"},
        )
        assert email_ok.status_code == 200 and email_ok.json()["role"] == "member"
        email_bad = client.post(
            "/api/mobile/v2/session/email",
            json={"email": "alice@example.com", "password": "WrongPassword!"},
        )
        assert email_bad.status_code == 401

        owner_hdr = {"Authorization": f"Bearer {owner_tok}"}
        alice_hdr = {"Authorization": f"Bearer {alice_tok}"}

        # 6. Bootstrap + Conversations 聚合
        boot_owner = client.get("/api/mobile/v2/bootstrap", headers=owner_hdr)
        assert boot_owner.status_code == 200, boot_owner.text
        assert boot_owner.json()["me"]["role"] == "owner"
        assert boot_owner.json()["home"]["id"] == org_id
        assert boot_owner.json()["home"]["homeInstanceId"] == home_id

        boot_alice = client.get("/api/mobile/v2/bootstrap", headers=alice_hdr)
        assert boot_alice.status_code == 200, boot_alice.text
        assert boot_alice.json()["me"]["role"] == "member"

        # 7. Owner 创建团队频道 -> Alice 加入 -> 双方实时发消息 + 表情回应
        ch_res = client.post(
            "/api/mobile/v2/channels/create",
            headers=owner_hdr,
            json={"name": "mobile-v2", "topic": "移动端 2.0 联调", "visibility": "public"},
        )
        assert ch_res.status_code in (200, 201), ch_res.text
        channel_id = ch_res.json()["id"]

        join_res = client.post("/api/mobile/v2/channels/join", headers=alice_hdr, json={"channelId": channel_id})
        assert join_res.status_code == 200, join_res.text

        msg_owner = client.post(
            "/api/mobile/v2/messages/send",
            headers=owner_hdr,
            json={"channelId": channel_id, "body": "欢迎来到 Mobile 2.0！"},
        )
        assert msg_owner.status_code == 200, msg_owner.text
        msg_id = msg_owner.json()["id"]

        msg_alice = client.post(
            "/api/mobile/v2/messages/send",
            headers=alice_hdr,
            json={"channelId": channel_id, "body": "收到，手机端交流秒达！", "replyTo": msg_id},
        )
        assert msg_alice.status_code == 200, msg_alice.text

        react_res = client.post(
            "/api/mobile/v2/messages/reaction",
            headers=alice_hdr,
            json={"messageId": msg_id, "reaction": "👍", "enabled": True},
        )
        assert react_res.status_code == 200, react_res.text

        msgs = client.get("/api/mobile/v2/messages", headers=alice_hdr, params={"channelId": channel_id})
        assert msgs.status_code == 200
        bodies = [m["body"] for m in msgs.json()["messages"]]
        assert "欢迎来到 Mobile 2.0！" in bodies and "收到，手机端交流秒达！" in bodies

        # 8. 真人私聊：Owner 打开与 Alice 的私聊并互发
        dm_open = client.post("/api/mobile/v2/dms/open", headers=owner_hdr, json={"userId": workspace_env["alice_id"]})
        assert dm_open.status_code == 200, dm_open.text
        dm_channel_id = dm_open.json()["channelId"]
        assert client.post(
            "/api/mobile/v2/messages/send",
            headers=owner_hdr,
            json={"channelId": dm_channel_id, "body": "私聊测试消息"},
        ).status_code == 200
        alice_dm_msgs = client.get("/api/mobile/v2/messages", headers=alice_hdr, params={"channelId": dm_channel_id})
        assert alice_dm_msgs.status_code == 200
        assert any(m["body"] == "私聊测试消息" for m in alice_dm_msgs.json()["messages"])

        # 9. 审批硬件签名强制校验（未签名 401；绑钥匙后签名验过、重放 nonce 401）
        decide_body = json.dumps({"approvalId": "nonexistent_card", "decision": "approve"}).encode("utf-8")
        unsigned = client.post(
            "/api/mobile/v2/approvals/decide",
            headers={**owner_hdr, "Content-Type": "application/json"},
            content=decide_body,
        )
        assert unsigned.status_code == 401

        priv, pub_b64 = _p256_keypair()
        bind = client.post("/api/mobile/v2/keys", headers=owner_hdr, json={"approvalKey": pub_b64})
        assert bind.status_code == 200 and bind.json()["device"]["hasApprovalKey"] is True

        sig_hdrs = _sign_headers(
            priv,
            device_id=owner_dev_id,
            method="POST",
            path="/api/mobile/v2/approvals/decide",
            body=decide_body,
            nonce="nonce_unique_00000001",
        )
        signed_first = client.post(
            "/api/mobile/v2/approvals/decide",
            headers={**owner_hdr, **sig_hdrs, "Content-Type": "application/json"},
            content=decide_body,
        )
        # 签名通过后进入主服务审批核对，因为卡片不存在返回 409（不再是 401）
        assert signed_first.status_code == 409

        signed_replay = client.post(
            "/api/mobile/v2/approvals/decide",
            headers={**owner_hdr, **sig_hdrs, "Content-Type": "application/json"},
            content=decide_body,
        )
        assert signed_replay.status_code == 401

        # 10. 实时 WebSocket 握手（Owner 与 Member 均收到 ready；无令牌拒绝）
        with client.websocket_connect("/api/mobile/v2/ws", headers=owner_hdr) as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready" and ready["orgId"] == org_id

        with client.websocket_connect("/api/mobile/v2/ws", headers=alice_hdr) as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready" and ready["orgId"] == org_id

        # 11. 伪造内部桥头访问非白名单路由或带假密钥必须被拒
        forged = client.get(
            "/api/config",
            headers={
                "X-VortoOne-Mobile-Relay": "wrong-secret",
                "X-VortoOne-Mobile-Role": "owner",
                "X-VortoOne-Mobile-Device": "fake",
                "X-VortoOne-Mobile-Proof": "1.deadbeef",
            },
        )
        assert forged.status_code == 401

        # 12. 移出成员后，其 v2m_ 移动会话立即失效
        from src.web import app_members

        app_members.remove_member(workspace_env["root"], Principal(OWNER, "owner", workspace_env["root"]), workspace_env["alice_id"])
        after_remove = client.get("/api/mobile/v2/bootstrap", headers=alice_hdr)
        assert after_remove.status_code == 401


def test_mobile_v2_invite_auto_bind_and_platform_client(workspace_env, monkeypatch):
    """Phase 2 端到端：Home 签发邀请 -> 成员携平台断言 + inviteToken 自动建号并绑定 external_identity -> 无感复登。"""
    import asyncio
    import httpx
    from src.gateway.platform_client import ThinPlatformClient, platform_client_from_env

    # 1. 验证 ThinPlatformClient 全量方法与零明文推送防线
    captured: list[tuple[str, str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        captured.append((request.method, request.url.path, body))
        if request.url.path.endswith("/invites"):
            return httpx.Response(200, json={
                "code": "inv_test123",
                "joinUrl": "https://account.vortotech.com/join/inv_test123",
                "deepLink": "vortocode-mobile-auth://join?code=inv_test123",
            })
        if "/push-targets/" in request.url.path:
            return httpx.Response(200, json={"targets": [{"deviceId": 7, "platform": "ios", "publicKey": "pub7"}]})
        return httpx.Response(200, json={"ok": True})

    plat_client = ThinPlatformClient(
        base_url="https://account.vortotech.com",
        home_token="vth_unit_test_secret_token",
        transport=httpx.MockTransport(handler),
    )

    async def run_client_checks():
        assert (await plat_client.heartbeat("home_1", name="Lab", endpoint="https://lab.test"))["ok"] is True
        assert (await plat_client.sync_member("home_1", subject="42", role="member"))["ok"] is True
        assert (await plat_client.remove_member("home_1", subject="42"))["ok"] is True
        inv = await plat_client.create_invite("home_1", home_invite_token="tok_local", email="bob@example.com")
        assert inv["code"] == "inv_test123"
        targets = await plat_client.fetch_push_targets("home_1", subject="42")
        assert len(targets) == 1 and targets[0]["deviceId"] == 7
        res = await plat_client.deliver_encrypted_push(
            "home_1",
            subject="42",
            route_hint={"kind": "message", "channelId": "c1"},
            envelopes=[{"deviceId": 7, "ciphertext": "opaque_blob"}],
        )
        assert res["ok"] is True
        with pytest.raises(ValueError, match="禁止携带明文字段"):
            await plat_client.deliver_encrypted_push(
                "home_1",
                subject="42",
                route_hint={"kind": "message", "body": "绝不能上云的明文"},
                envelopes=[],
            )

    asyncio.run(run_client_checks())
    assert platform_client_from_env() is None
    monkeypatch.setenv("VORTOONE_PLATFORM_HOME_TOKEN", "vth_unit_test_secret_token")
    assert platform_client_from_env() is not None

    # 2. 端到端邀请自动绑定：Owner 通过 /api/mobile/v2/invitations/create 发邀请（附带平台码），新成员携断言+邀请令牌自动加入
    monkeypatch.setattr("src.gateway.platform_client.platform_client_from_root", lambda _root: plat_client)
    from src.web.server import app

    home_id = workspace_env["home_id"]
    secret = "platform-assertion-hmac-secret-0123456789"
    issuer = "https://account.vortotech.com"
    client = TestClient(app)
    owner_assertion = mint_hs256_assertion(
        secret=secret,
        issuer=issuer,
        subject="sub_owner_1",
        home_id=home_id,
        email="owner@example.com",
    )
    owner_tok = client.post(
        "/api/mobile/v2/session/exchange",
        json={"assertion": owner_assertion, "deviceName": "Owner iPhone"},
    ).json()["token"]
    owner_hdr = {"Authorization": f"Bearer {owner_tok}"}

    inv_res = client.post(
        "/api/mobile/v2/invitations/create",
        headers=owner_hdr,
        json={"email": "bob@example.com"},
    )
    assert inv_res.status_code == 200, inv_res.text
    inv_json = inv_res.json()
    assert inv_json["platformCode"] == "inv_test123"
    home_invite_token = inv_json["url"].rsplit("/invite/", 1)[-1]

    # 邮箱不匹配的断言必须被拒，且不消耗邀请
    wrong_assertion = mint_hs256_assertion(
        secret=secret,
        issuer=issuer,
        subject="sub_charlie_9",
        home_id=home_id,
        email="charlie@example.com",
    )
    wrong_res = client.post(
        "/api/mobile/v2/session/exchange",
        json={"assertion": wrong_assertion, "inviteToken": home_invite_token, "deviceName": "Charlie iPhone"},
    )
    assert wrong_res.status_code == 403 and wrong_res.json()["error"]["code"] == "invite_email_mismatch"
    assert not any(path.endswith("/invites/confirm") for _, path, _ in captured)

    # 受邀邮箱本人的断言 + inviteToken 自动建号、接受邀请、绑定 external_identity 并签发 v2m_ 会话，同时两阶段回执确认平台邀请
    bob_assertion_1 = mint_hs256_assertion(
        secret=secret,
        issuer=issuer,
        subject="sub_bob_77",
        home_id=home_id,
        email="bob@example.com",
        name="Bob",
    )
    bob_ex = client.post(
        "/api/mobile/v2/session/exchange",
        json={"assertion": bob_assertion_1, "inviteToken": home_invite_token, "deviceName": "Bob iPhone"},
    )
    assert bob_ex.status_code == 200, bob_ex.text
    bob_data = bob_ex.json()
    assert bob_data["role"] == "member" and bob_data["token"].startswith("v2m_")
    confirm_calls = [body for method, path, body in captured if method == "POST" and path.endswith("/invites/confirm")]
    assert len(confirm_calls) == 1
    assert confirm_calls[0] == {
        "homeInviteToken": home_invite_token,
        "subject": "sub_bob_77",
        "role": "member",
    }
    bob_hdr = {"Authorization": f"Bearer {bob_data['token']}"}

    # 重放同一断言必须被拒
    replay_res = client.post(
        "/api/mobile/v2/session/exchange",
        json={"assertion": bob_assertion_1, "inviteToken": home_invite_token, "deviceName": "Bob iPhone"},
    )
    assert replay_res.status_code == 401

    # Bob 立刻可以拉 bootstrap 与会话列表
    boot = client.get("/api/mobile/v2/bootstrap", headers=bob_hdr)
    assert boot.status_code == 200 and boot.json()["me"]["email"] == "bob@example.com"

    # 之后 Bob 换新设备登录：不再需要 inviteToken，直接用新断言即可丝滑无感登录
    bob_assertion_2 = mint_hs256_assertion(
        secret=secret,
        issuer=issuer,
        subject="sub_bob_77",
        home_id=home_id,
        email="bob@example.com",
    )
    bob_relogin = client.post(
        "/api/mobile/v2/session/exchange",
        json={"assertion": bob_assertion_2, "deviceName": "Bob iPad"},
    )
    assert bob_relogin.status_code == 200 and bob_relogin.json()["memberId"] == bob_data["memberId"]


def test_mobile_v2_workbench_documents_and_attachments(workspace_env):
    from src.web import app_views as views
    from src.web.server import app

    home_id = workspace_env["home_id"]
    org_id = views.home_id(workspace_env["root"])
    secret = "platform-assertion-hmac-secret-0123456789"
    issuer = "https://account.vortotech.com"
    client = TestClient(app)

    owner_jwt = mint_hs256_assertion(secret=secret, issuer=issuer, subject="sub_owner_1", home_id=home_id)
    owner_tok = client.post("/api/mobile/v2/session/exchange", json={"assertion": owner_jwt}).json()["token"]
    owner_hdr = {"Authorization": f"Bearer {owner_tok}"}

    alice_jwt = mint_hs256_assertion(secret=secret, issuer=issuer, subject="sub_alice_1", home_id=home_id)
    alice_tok = client.post("/api/mobile/v2/session/exchange", json={"assertion": alice_jwt}).json()["token"]
    alice_hdr = {"Authorization": f"Bearer {alice_tok}"}

    # 1. conversations 返回 teamMode（已有 owner + Alice 两位成员，isPersonal=False）且保留 agent appearance
    conv = client.get("/api/mobile/v2/conversations", headers=owner_hdr)
    assert conv.status_code == 200, conv.text
    conv_json = conv.json()
    assert conv_json["teamMode"]["memberCount"] >= 2
    assert conv_json["teamMode"]["isPersonal"] is False
    assert any("appearance" in agent for agent in conv_json["agents"])

    # 2. 写入一篇团队 Wiki 页面
    wiki_create = client.post(
        f"/api/app/organizations/{org_id}/wiki/pages",
        headers={**workspace_env["owner_headers"], "Origin": "http://testserver"},
        json={"title": "移动端发布手册", "body": "# 发布流程\n\n- 检查 CI\n- 真机验收"},
    )
    assert wiki_create.status_code in (200, 201), wiki_create.text
    wiki_slug = wiki_create.json().get("slug") or wiki_create.json().get("page", {}).get("slug")
    assert wiki_slug

    # 3. Owner 上传 Markdown 交付物作为附件 -> 自动落盘到 Drive 并可经 /document 与 /document/file 读取
    md_bytes = "# 移动端架构评审\n\n一切就绪。".encode("utf-8")
    up = client.post(
        "/api/mobile/v2/attachments/upload",
        headers=owner_hdr,
        json={
            "filename": "architecture-review.md",
            "mimeType": "text/markdown",
            "dataBase64": base64.b64encode(md_bytes).decode("ascii"),
            "title": "移动端架构评审",
        },
    )
    assert up.status_code == 201, up.text
    uploaded = up.json()
    assert uploaded["id"] and uploaded["size"] == len(md_bytes)

    # 非法 base64 被拒绝
    bad_up = client.post(
        "/api/mobile/v2/attachments/upload",
        headers=owner_hdr,
        json={"filename": "bad.txt", "mimeType": "text/plain", "dataBase64": "!!!not-base64!!!"},
    )
    assert bad_up.status_code == 400

    # 成员不得越权上传到所有者私有 Drive（fail-closed）
    member_up = client.post(
        "/api/mobile/v2/attachments/upload",
        headers=alice_hdr,
        json={
            "filename": "note.txt",
            "mimeType": "text/plain",
            "dataBase64": base64.b64encode(b"hello").decode("ascii"),
        },
    )
    assert member_up.status_code == 403

    # 4. /workbench 聚合返回团队模式、制品与 Wiki
    wb_owner = client.get("/api/mobile/v2/workbench", headers=owner_hdr)
    assert wb_owner.status_code == 200, wb_owner.text
    wb_data = wb_owner.json()
    assert wb_data["teamMode"]["isPersonal"] is False
    assert any(item["id"] == uploaded["id"] for item in wb_data["artifacts"])
    assert any(item.get("slug") == wiki_slug for item in wb_data["wikiPages"])

    # 成员也能正常访问 /workbench（私有端点优雅降级为空列表）
    wb_member = client.get("/api/mobile/v2/workbench", headers=alice_hdr)
    assert wb_member.status_code == 200, wb_member.text
    assert wb_member.json()["artifacts"] == []

    # 5. /document 原生阅读器读取制品与 Wiki，且拒绝路径穿越
    doc_art = client.get("/api/mobile/v2/document", headers=owner_hdr, params={"kind": "artifact", "id": uploaded["id"]})
    assert doc_art.status_code == 200, doc_art.text
    assert "一切就绪" in (doc_art.json().get("markdown") or "")

    doc_wiki = client.get("/api/mobile/v2/document", headers=owner_hdr, params={"kind": "wiki", "id": wiki_slug})
    assert doc_wiki.status_code == 200, doc_wiki.text
    assert "真机验收" in (doc_wiki.json().get("markdown") or "")

    doc_bad = client.get("/api/mobile/v2/document", headers=owner_hdr, params={"kind": "wiki", "id": "../secret"})
    assert doc_bad.status_code == 400

    # /document/file 代理原始字节并带沙箱安全头
    raw_file = client.get("/api/mobile/v2/document/file", headers=owner_hdr, params={"id": uploaded["id"]})
    assert raw_file.status_code == 200, raw_file.text
    assert raw_file.content == md_bytes
    assert raw_file.headers.get("x-content-type-options") == "nosniff"

    # 6. 频道发消息支持携带 attachments（即使纯文字为空也能发送）
    ch = client.post("/api/mobile/v2/channels/create", headers=owner_hdr, json={"name": "design-sync"})
    assert ch.status_code in (200, 201), ch.text
    channel_id = ch.json()["id"]
    sent = client.post(
        "/api/mobile/v2/messages/send",
        headers=owner_hdr,
        json={
            "channelId": channel_id,
            "body": "",
            "attachments": [{"id": uploaded["id"], "name": "architecture-review.md", "mimeType": "text/markdown"}],
        },
    )
    assert sent.status_code == 200, sent.text
    assert f"vorto-artifact://{uploaded['id']}" in (sent.json().get("body") or "")


def test_p0_platform_binding_heartbeat_reconcile_and_desktop_invites(workspace_env, monkeypatch):
    """P0 #1 & #2：PlatformBindingStore 持久化、心跳+成员目录全量对账，以及 Desktop 邀请自动附带平台统一码。"""
    import asyncio
    import os
    import stat
    import httpx
    from src.gateway.platform_client import (
        PlatformBindingStore,
        ThinPlatformClient,
        platform_client_from_root,
        sync_platform_heartbeat_once,
    )
    from src.web import app_views as views
    from src.web.server import app

    root = workspace_env["root"]
    home_id = workspace_env["home_id"]
    org_id = views.home_id(root)

    # 1. PlatformBindingStore 原子落盘 0600，未配置环境变量时仍可构造客户端
    monkeypatch.delenv("VORTOONE_PLATFORM_HOME_TOKEN", raising=False)
    assert platform_client_from_root(root) is None
    store = PlatformBindingStore(root)
    saved = store.save(
        base_url="https://account.vortotech.com",
        home_id=home_id,
        home_token="vth_persisted_binding_secret",
        endpoint="https://team.vortotech.com",
        name="Vorto Team Home",
    )
    assert saved["home_token"] == "vth_persisted_binding_secret"
    assert stat.S_IMODE(os.stat(store._path).st_mode) == 0o600
    resolved = platform_client_from_root(root)
    assert resolved is not None and resolved.home_token == "vth_persisted_binding_secret"

    # 2. 心跳 + 全量成员目录对账（应自动收集已绑定的 Alice subject）
    captured: list[tuple[str, str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        captured.append((request.method, request.url.path, body))
        if request.url.path.endswith("/invites"):
            return httpx.Response(
                200,
                json={
                    "code": "inv_desktop_001",
                    "joinUrl": "https://account.vortotech.com/join/inv_desktop_001",
                    "deepLink": "vortocode-mobile-auth://join?code=inv_desktop_001",
                },
            )
        return httpx.Response(200, json={"ok": True})

    plat_client = ThinPlatformClient(
        base_url="https://account.vortotech.com",
        home_token="vth_persisted_binding_secret",
        transport=httpx.MockTransport(handler),
    )
    assert asyncio.run(sync_platform_heartbeat_once(root, client=plat_client)) is True
    assert any(m == "POST" and p == f"/v1/homes/{home_id}/heartbeat" for m, p, _ in captured)
    rec_calls = [b for m, p, b in captured if m == "PUT" and p == f"/v1/homes/{home_id}/members/reconcile"]
    assert rec_calls == [{"subjects": ["sub_alice_1"]}]

    # 3. Desktop 端直接调用 POST /api/app/organizations/{org_id}/invitations 也自动附带 platformCode / platformJoinUrl
    monkeypatch.setattr("src.gateway.platform_client.platform_client_from_root", lambda _root: plat_client)
    client = TestClient(app)
    desk_inv = client.post(
        f"/api/app/organizations/{org_id}/invitations",
        headers={**workspace_env["owner_headers"], "Origin": "http://testserver"},
        json={"email": "desktop-guest@example.com"},
    )
    assert desk_inv.status_code in (200, 201), desk_inv.text
    desk_json = desk_inv.json()
    assert desk_json["platformCode"] == "inv_desktop_001"
    assert desk_json["platformJoinUrl"] == "https://account.vortotech.com/join/inv_desktop_001"
    assert desk_json["platformDeepLink"] == "vortocode-mobile-auth://join?code=inv_desktop_001"

    store.clear()
    assert store.read() is None


def test_p0_safe_auto_link_and_explicit_bind_platform(workspace_env, monkeypatch):
    """P0 #4：既有未绑定桌面成员/所有者的已验证邮箱安全自动关联，以及显式 /account/bind-platform 绑定闭环。"""
    import httpx
    from src.gateway.platform_client import PlatformBindingStore, ThinPlatformClient
    from src.web.server import app

    root = workspace_env["root"]
    home_id = workspace_env["home_id"]
    secret = "platform-assertion-hmac-secret-0123456789"
    issuer = "https://account.vortotech.com"

    captured: list[tuple[str, str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        captured.append((request.method, request.url.path, body))
        if request.url.path == "/v1/homes/register":
            return httpx.Response(200, json={"homeId": home_id, "homeToken": "vth_owner_bound_token_123"})
        return httpx.Response(200, json={"ok": True})

    plat_client = ThinPlatformClient(
        base_url=issuer,
        home_token="vth_existing_home_token",
        transport=httpx.MockTransport(handler),
    )
    monkeypatch.setattr("src.gateway.platform_client.platform_client_from_root", lambda _root: plat_client)

    # 1. 创建一位未绑定平台身份的桌面老成员 David
    david_id, _ = _add_member(
        root,
        workspace_env["owner_headers"],
        app,
        email="david@example.com",
        name="David",
        password="DavidPass123!",
    )
    client = TestClient(app)

    # email_verified=False 绝不自动关联（fail-closed）
    unverified_jwt = mint_hs256_assertion(
        secret=secret,
        issuer=issuer,
        subject="sub_david_9",
        home_id=home_id,
        email="david@example.com",
        email_verified=False,
    )
    res_unverified = client.post("/api/mobile/v2/session/exchange", json={"assertion": unverified_jwt})
    assert res_unverified.status_code == 403 and res_unverified.json()["error"]["code"] == "not_member"

    # email_verified=True 精确匹配未绑定老成员 -> 安全自动绑定并同步到平台目录
    verified_jwt = mint_hs256_assertion(
        secret=secret,
        issuer=issuer,
        subject="sub_david_9",
        home_id=home_id,
        email="david@example.com",
        email_verified=True,
    )
    res_auto = client.post("/api/mobile/v2/session/exchange", json={"assertion": verified_jwt})
    assert res_auto.status_code == 200, res_auto.text
    assert res_auto.json()["role"] == "member" and res_auto.json()["memberId"] == david_id
    assert MemberAccounts(root).find_by_external_identity(issuer, "sub_david_9")["member"] == david_id
    assert any(m == "PUT" and p == f"/v1/homes/{home_id}/members/sub_david_9" for m, p, _ in captured)

    # 已绑定后，同邮箱但不同 subject 绝不能覆盖原绑定（fail-closed）
    impostor_jwt = mint_hs256_assertion(
        secret=secret,
        issuer=issuer,
        subject="sub_impostor_99",
        home_id=home_id,
        email="david@example.com",
        email_verified=True,
    )
    res_impostor = client.post("/api/mobile/v2/session/exchange", json={"assertion": impostor_jwt})
    assert res_impostor.status_code == 403 and res_impostor.json()["error"]["code"] == "not_member"

    # 2. 既有自建邮箱直连成员 Erin 显式调用 POST /api/mobile/v2/account/bind-platform 完成关联
    erin_id, _ = _add_member(
        root,
        workspace_env["owner_headers"],
        app,
        email="erin@example.com",
        name="Erin",
        password="ErinPass123!",
    )
    erin_email_login = client.post(
        "/api/mobile/v2/session/email",
        json={"email": "erin@example.com", "password": "ErinPass123!", "deviceName": "Erin iPhone"},
    )
    assert erin_email_login.status_code == 200
    erin_hdr = {"Authorization": f"Bearer {erin_email_login.json()['token']}"}

    erin_bind_jwt = mint_hs256_assertion(
        secret=secret,
        issuer=issuer,
        subject="sub_erin_5",
        home_id=home_id,
        email="erin@example.com",
        email_verified=True,
    )
    bind_res = client.post("/api/mobile/v2/account/bind-platform", headers=erin_hdr, json={"assertion": erin_bind_jwt})
    assert bind_res.status_code == 200, bind_res.text
    assert bind_res.json()["ok"] is True and bind_res.json()["platformSynced"] is True
    assert MemberAccounts(root).find_by_external_identity(issuer, "sub_erin_5")["member"] == erin_id
    # 重放断言必须拒绝
    assert client.post("/api/mobile/v2/account/bind-platform", headers=erin_hdr, json={"assertion": erin_bind_jwt}).status_code == 401

    # 3. 所有者通过邮箱直连后调用 /account/bind-platform：拒绝覆盖不同所有者；解除旧归属后可重新注册并落盘 vth_
    owner_email_login = client.post(
        "/api/mobile/v2/session/email",
        json={"email": "owner@example.com", "password": "OwnerPass123!", "deviceName": "Owner iPhone"},
    )
    assert owner_email_login.status_code == 200
    owner_hdr = {"Authorization": f"Bearer {owner_email_login.json()['token']}"}

    other_owner_jwt = mint_hs256_assertion(
        secret=secret, issuer=issuer, subject="sub_other_owner", home_id=home_id, email_verified=True
    )
    conflict = client.post("/api/mobile/v2/account/bind-platform", headers=owner_hdr, json={"assertion": other_owner_jwt})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "owner_already_bound"

    # 解除原登记后，所有者显式绑定并传 platformAccessToken -> 自动向平台注册 Home 并持久化 PlatformBindingStore
    reg_info = AccountRegistration(root).read()
    AccountRegistration(root).unregister(reg_info["revision"])

    async def fake_register_home(**kwargs):
        captured.append(("POST", "/v1/homes/register", kwargs))
        return {"homeId": kwargs["home_id"], "homeToken": "vth_owner_bound_token_123"}

    monkeypatch.setattr("src.gateway.platform_client.register_home_with_platform", fake_register_home)
    owner_bind_jwt = mint_hs256_assertion(
        secret=secret, issuer=issuer, subject="sub_owner_new", home_id=home_id, email="owner@example.com", email_verified=True
    )
    owner_bind = client.post(
        "/api/mobile/v2/account/bind-platform",
        headers=owner_hdr,
        json={
            "assertion": owner_bind_jwt,
            "platformAccessToken": "at_owner_platform_access_token_xyz",
            "publicEndpoint": "https://owner-home.vortotech.com",
            "homeName": "我的主创空间",
        },
    )
    assert owner_bind.status_code == 200, owner_bind.text
    assert owner_bind.json()["homeRegistered"] is True
    assert owner_bind.json()["platformSynced"] is True
    persisted = PlatformBindingStore(root).read()
    assert persisted is not None and persisted["home_token"] == "vth_owner_bound_token_123"
    assert AccountRegistration(root).read()["registration"]["owner"]["subject"] == "sub_owner_new"


def test_p1_platform_ciphertext_push_relay_and_heartbeat_unread(workspace_env, monkeypatch):
    """P1 #6 & P2 #8：无本地 APNs .p8 证书时经瘦平台中继 ECIES 密文推送（含解密闭环），以及心跳上报各成员未读数。"""
    import asyncio
    import httpx
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.x963kdf import X963KDF
    from src.gateway import mobile_push
    from src.gateway.mobile_devices import MobileDevices
    from src.gateway.platform_client import ThinPlatformClient, sync_platform_heartbeat_once
    from src.web.runtime import _collect_unread_by_subject

    root = workspace_env["root"]
    home_id = workspace_env["home_id"]
    issuer = "https://account.vortotech.com"

    # 确保未配置本地 APNs 证书（模拟自建 VPS 场景）
    monkeypatch.setattr(mobile_push, "configured", lambda: False)

    owner_priv, owner_pub = _p256_keypair()
    alice_priv, alice_pub = _p256_keypair()
    captured: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        captured.append((request.method, request.url.path, body))
        if request.url.path.endswith("/push-targets/sub_owner_1"):
            return httpx.Response(200, json={"targets": [{"deviceId": 101, "platform": "ios", "publicKey": owner_pub}]})
        if request.url.path.endswith("/push-targets/sub_alice_1"):
            return httpx.Response(200, json={"targets": [{"deviceId": 202, "platform": "ios", "publicKey": alice_pub}]})
        if request.url.path == "/v1/push/deliver":
            return httpx.Response(200, json={"ok": True, "delivered": len(body.get("envelopes") or []), "skipped": 0})
        return httpx.Response(200, json={"ok": True})

    plat_client = ThinPlatformClient(
        base_url=issuer,
        home_token="vth_push_relay_test_token",
        transport=httpx.MockTransport(handler),
    )
    monkeypatch.setattr("src.gateway.platform_client.platform_client_from_root", lambda _root: plat_client)

    def decrypt_ecies(priv_key, b64_blob: str) -> str:
        raw = base64.b64decode(b64_blob)
        eph_raw, sealed = raw[:65], raw[65:]
        eph_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), eph_raw)
        shared = priv_key.exchange(ec.ECDH(), eph_pub)
        aes_key = X963KDF(algorithm=hashes.SHA256(), length=16, sharedinfo=eph_raw).derive(shared)
        return AESGCM(aes_key).decrypt(b"\x00" * 16, sealed, None).decode("utf-8")

    # 1. Owner 密文推送中继：Home 本地加密 -> 平台只见密文 -> 手机私钥可原样解密
    secret_text = "审批提醒：同意部署生产版本 v2.0？"
    ok_owner = asyncio.run(
        mobile_push.push_owner(root, secret_text, category="waiting", route_hint={"kind": "approval", "approvalId": "ap_9"})
    )
    assert ok_owner is True
    deliveries = [b for m, p, b in captured if m == "POST" and p == "/v1/push/deliver"]
    assert len(deliveries) == 1
    assert secret_text not in json.dumps(deliveries[0], ensure_ascii=False)
    assert deliveries[0]["subject"] == "sub_owner_1"
    assert deliveries[0]["routeHint"] == {"kind": "approval", "approvalId": "ap_9"}
    assert decrypt_ecies(owner_priv, deliveries[0]["envelopes"][0]["ciphertext"]) == secret_text

    # 关闭 waiting 类别偏好后，中继推送同样遵守静默设置
    MobileDevices(root).set_push_preference("waiting", False)
    assert asyncio.run(mobile_push.push_owner(root, "不应发送", category="waiting")) is False

    # 2. Member 密文推送中继：只推给 Alice 绑定的 subject 与公钥
    member_text = "Owner 在 #产品频道 @了你"
    ok_alice = asyncio.run(
        mobile_push.push_member(root, workspace_env["alice_id"], member_text, route_hint={"kind": "message", "channelId": "ch_1"})
    )
    assert ok_alice is True
    deliveries = [b for m, p, b in captured if m == "POST" and p == "/v1/push/deliver"]
    assert len(deliveries) == 2
    assert deliveries[1]["subject"] == "sub_alice_1"
    assert decrypt_ecies(alice_priv, deliveries[1]["envelopes"][0]["ciphertext"]) == member_text

    # 3. P2 #8：心跳上报各成员未读数字典
    assert asyncio.run(
        sync_platform_heartbeat_once(root, client=plat_client, unread_by_subject_provider=_collect_unread_by_subject)
    ) is True
    hb_bodies = [b for m, p, b in captured if m == "POST" and p == f"/v1/homes/{home_id}/heartbeat"]
    assert len(hb_bodies) == 1
    assert "unreadBySubject" in hb_bodies[0]
    assert set(hb_bodies[0]["unreadBySubject"].keys()) == {"sub_owner_1", "sub_alice_1"}


def test_p1_team_member_channel_shared_attachments_and_isolation(workspace_env):
    """P1 #7：成员可在自己所属频道/私聊上传与预览共享附件（chatt_*），不在里面的人上传 404，且严格隔离所有者私有 Drive。"""
    from src.web.server import app

    root = workspace_env["root"]
    home_id = workspace_env["home_id"]
    secret = "platform-assertion-hmac-secret-0123456789"
    issuer = "https://account.vortotech.com"

    # 新增成员 Bob（不加入下方私密频道）
    bob_id, _ = _add_member(
        root,
        workspace_env["owner_headers"],
        app,
        email="bob-att@example.com",
        name="Bob",
        password="BobPass123!",
    )
    MemberAccounts(root).bind_external_identity(bob_id, issuer, "sub_bob_att")

    client = TestClient(app)

    def _tok(subject: str) -> dict[str, str]:
        jwt_str = mint_hs256_assertion(secret=secret, issuer=issuer, subject=subject, home_id=home_id)
        t = client.post("/api/mobile/v2/session/exchange", json={"assertion": jwt_str}).json()["token"]
        return {"Authorization": f"Bearer {t}"}

    owner_hdr = _tok("sub_owner_1")
    alice_hdr = _tok("sub_alice_1")
    bob_hdr = _tok("sub_bob_att")

    # Owner 与 Alice 开启真人私聊 DM（Bob 不在其中）
    dm_res = client.post("/api/mobile/v2/dms/open", headers=owner_hdr, json={"userId": workspace_env["alice_id"]})
    assert dm_res.status_code == 200, dm_res.text
    dm_id = dm_res.json()["channelId"]

    # 1. Alice 在 DM 中上传截图（带 channelId）-> 201，生成 chatt_* ID
    png_stub = b"\x89PNG\r\n\x1a\nfake-png-bytes"
    up_alice = client.post(
        "/api/mobile/v2/attachments/upload",
        headers=alice_hdr,
        json={
            "filename": "design-shot.png",
            "mimeType": "image/png",
            "dataBase64": base64.b64encode(png_stub).decode("ascii"),
            "channelId": dm_id,
        },
    )
    assert up_alice.status_code == 201, up_alice.text
    att_id = up_alice.json()["id"]
    assert att_id.startswith("chatt_")

    # 2. Alice 与 Owner 都能读取元数据与原始字节，且响应带安全沙箱头
    for hdr in (alice_hdr, owner_hdr):
        meta = client.get("/api/mobile/v2/document", headers=hdr, params={"kind": "artifact", "id": att_id})
        assert meta.status_code == 200, meta.text
        assert meta.json()["imagePreviewable"] is True
        raw = client.get("/api/mobile/v2/document/file", headers=hdr, params={"id": att_id})
        assert raw.status_code == 200 and raw.content == png_stub
        assert raw.headers.get("x-content-type-options") == "nosniff"
        assert "sandbox" in (raw.headers.get("content-security-policy") or "")

    # 3. 局外人 Bob 既不能向该 DM 上传，也不能读取该附件元数据或原始字节（fail-closed）
    bob_up = client.post(
        "/api/mobile/v2/attachments/upload",
        headers=bob_hdr,
        json={
            "filename": "intrude.png",
            "mimeType": "image/png",
            "dataBase64": base64.b64encode(png_stub).decode("ascii"),
            "channelId": dm_id,
        },
    )
    assert bob_up.status_code == 404      # 看不到这个私聊的人：当作没有（与电脑同一道门）
    assert client.get("/api/mobile/v2/document", headers=bob_hdr, params={"kind": "artifact", "id": att_id}).status_code == 403
    assert client.get("/api/mobile/v2/document/file", headers=bob_hdr, params={"id": att_id}).status_code == 403

    # 4. Alice 不带 channelId 上传仍被拒绝（所有者私有 Drive 严格隔离）
    alice_drive = client.post(
        "/api/mobile/v2/attachments/upload",
        headers=alice_hdr,
        json={"filename": "private.txt", "mimeType": "text/plain", "dataBase64": base64.b64encode(b"x").decode("ascii")},
    )
    assert alice_drive.status_code == 403






def test_relay_only_cannot_exchange_platform_email_invite_or_handover(workspace_env, monkeypatch):
    from src.gateway.relay_channels import approve_member
    from src.utils.ids import workspace_owner_id
    from src.web.server import app
    from src.workflow.members import join_codes
    from src.workflow.members.channels import TeamChannels
    from src.workflow.members.one_time import PENDING

    root = workspace_env["root"]
    owner = Principal(OWNER, workspace_owner_id(root), root)
    channels = TeamChannels(root, owner.id)
    private = channels.create(owner, "Private", "", "private", [], [])["id"]
    email, subject = "relay-only@example.test", "937301"
    member_id = approve_member(root, subject, email, [private])
    accounts = MemberAccounts(root)
    account_id = accounts.account_of(member_id)
    client = TestClient(app, headers={"Origin": "http://testserver"})
    sent = []
    monkeypatch.setattr(join_codes, "enabled", lambda: True)
    monkeypatch.setattr(join_codes, "CODES", join_codes.JoinCodes(send=lambda *args: sent.append(args)))
    result = client.post("/api/auth/request-password-reset", json={"email": email})
    assert result.json() == {"status": True} and not sent
    code, _ = PENDING.mint("account:" + account_id)
    assert client.post("/api/mobile/v2/session/owner-token", json={"oneTimeToken": code}).status_code == 401
    _, invite = channels.registry.invite(owner)
    for disabled in (False, True):
        if disabled:
            assert accounts.unbind_external_identity(member_id)
        for who, invitation in ((subject, None), ("8245", None), ("8245", invite)):
            assertion = mint_hs256_assertion(
                secret="platform-assertion-hmac-secret-0123456789", issuer="https://account.vortotech.com",
                subject=who, home_id=workspace_env["home_id"], email=email, email_verified=True,
            )
            body = {"assertion": assertion}
            if invitation:
                body["inviteToken"] = invitation
            response = client.post("/api/mobile/v2/session/exchange", json=body)
            assert response.status_code == 403 and "token" not in response.json()
        assert channels.registry.invitation(invite) is not None
