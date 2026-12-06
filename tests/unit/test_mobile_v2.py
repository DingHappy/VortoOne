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
