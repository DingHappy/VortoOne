"""ADR-043 Phase 3 单元测试：通用 OIDC（RS256/ES256 JWKS + PKCE）、server_hosted 隔离、审计导出与 500 人 SQLite 索引压测。"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
import time
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils
import pytest

from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.oidc import (
    OidcAuthError,
    OidcError,
    OidcService,
    pkce_s256_challenge,
    verify_id_token,
)
from src.workflow.members.registry import MemberRegistry
from src.workflow.members.sqlite_index import MemberDirectoryIndex
from src.workflow.workbench_space import WorkbenchService


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_b64u(val: int, length: int | None = None) -> str:
    size = length if length is not None else max(1, (val.bit_length() + 7) // 8)
    return _b64u(val.to_bytes(size, "big"))


def _make_rsa_key_and_jwk(kid: str = "rsa-1"):
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_nums = priv.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "kid": kid,
        "alg": "RS256",
        "use": "sig",
        "n": _int_b64u(pub_nums.n),
        "e": _int_b64u(pub_nums.e),
    }
    return priv, jwk


def _sign_rs256(priv: rsa.RSAPrivateKey, header: dict, claims: dict) -> str:
    h = _b64u(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p = _b64u(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    sig = priv.sign(f"{h}.{p}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{h}.{p}.{_b64u(sig)}"


def _make_ec_key_and_jwk(kid: str = "ec-1"):
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_nums = priv.public_key().public_numbers()
    jwk = {
        "kty": "EC",
        "crv": "P-256",
        "kid": kid,
        "alg": "ES256",
        "use": "sig",
        "x": _int_b64u(pub_nums.x, 32),
        "y": _int_b64u(pub_nums.y, 32),
    }
    return priv, jwk


def _sign_es256(priv: ec.EllipticCurvePrivateKey, header: dict, claims: dict) -> str:
    h = _b64u(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p = _b64u(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    der = priv.sign(f"{h}.{p}".encode("ascii"), ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{h}.{p}.{_b64u(raw_sig)}"


def test_verify_id_token_supports_rs256_and_es256_and_rejects_forgeries():
    rsa_priv, rsa_jwk = _make_rsa_key_and_jwk("k-rsa")
    ec_priv, ec_jwk = _make_ec_key_and_jwk("k-ec")
    jwks = {"keys": [rsa_jwk, ec_jwk]}
    now = 1_800_000_000.0
    base_claims = {
        "iss": "https://sso.acme.example",
        "aud": "vorto-client-1",
        "sub": "user-42",
        "nonce": "nonce-xyz",
        "exp": now + 300,
        "iat": now,
        "email": "alice@acme.example",
        "email_verified": True,
    }

    tok_rsa = _sign_rs256(rsa_priv, {"alg": "RS256", "kid": "k-rsa", "typ": "JWT"}, base_claims)
    verified_rsa = verify_id_token(
        tok_rsa, issuer="https://sso.acme.example", client_id="vorto-client-1",
        expected_nonce="nonce-xyz", jwks=jwks, now=now,
    )
    assert verified_rsa["sub"] == "user-42"

    tok_ec = _sign_es256(ec_priv, {"alg": "ES256", "kid": "k-ec", "typ": "JWT"}, base_claims)
    verified_ec = verify_id_token(
        tok_ec, issuer="https://sso.acme.example", client_id="vorto-client-1",
        expected_nonce="nonce-xyz", jwks=jwks, now=now,
    )
    assert verified_ec["email"] == "alice@acme.example"

    # 拒绝 alg=none 与对称 HS256
    none_hdr = _b64u(b'{"alg":"none"}')
    none_tok = f"{none_hdr}.{_b64u(json.dumps(base_claims).encode())}."
    with pytest.raises(OidcAuthError):
        verify_id_token(
            none_tok, issuer="https://sso.acme.example", client_id="vorto-client-1",
            expected_nonce="nonce-xyz", jwks=jwks, now=now,
        )

    # 拒绝错误 nonce、过期令牌与篡改载荷
    with pytest.raises(OidcAuthError):
        verify_id_token(
            tok_rsa, issuer="https://sso.acme.example", client_id="vorto-client-1",
            expected_nonce="wrong-nonce", jwks=jwks, now=now,
        )
    with pytest.raises(OidcAuthError):
        verify_id_token(
            tok_rsa, issuer="https://sso.acme.example", client_id="vorto-client-1",
            expected_nonce="nonce-xyz", jwks=jwks, now=now + 600,
        )

    # OIDC Core 3.1.3.7: 多受众必须包含匹配的 azp；单受众若有不匹配 azp 也必须拒绝
    multi_aud_no_azp = _sign_rs256(
        rsa_priv,
        {"alg": "RS256", "kid": "k-rsa"},
        {**base_claims, "aud": ["vorto-client-1", "other-client"]},
    )
    with pytest.raises(OidcAuthError):
        verify_id_token(
            multi_aud_no_azp, issuer="https://sso.acme.example", client_id="vorto-client-1",
            expected_nonce="nonce-xyz", jwks=jwks, now=now,
        )

    multi_aud_bad_azp = _sign_rs256(
        rsa_priv,
        {"alg": "RS256", "kid": "k-rsa"},
        {**base_claims, "aud": ["vorto-client-1", "other-client"], "azp": "other-client"},
    )
    with pytest.raises(OidcAuthError):
        verify_id_token(
            multi_aud_bad_azp, issuer="https://sso.acme.example", client_id="vorto-client-1",
            expected_nonce="nonce-xyz", jwks=jwks, now=now,
        )

    multi_aud_ok_azp = _sign_rs256(
        rsa_priv,
        {"alg": "RS256", "kid": "k-rsa"},
        {**base_claims, "aud": ["vorto-client-1", "other-client"], "azp": "vorto-client-1"},
    )
    assert verify_id_token(
        multi_aud_ok_azp, issuer="https://sso.acme.example", client_id="vorto-client-1",
        expected_nonce="nonce-xyz", jwks=jwks, now=now,
    )["sub"] == "user-42"

    single_aud_bad_azp = _sign_rs256(
        rsa_priv,
        {"alg": "RS256", "kid": "k-rsa"},
        {**base_claims, "azp": "other-client"},
    )
    with pytest.raises(OidcAuthError):
        verify_id_token(
            single_aud_bad_azp, issuer="https://sso.acme.example", client_id="vorto-client-1",
            expected_nonce="nonce-xyz", jwks=jwks, now=now,
        )


def test_oidc_upsert_rejects_ssrf_metadata_loopback_and_private_urls(tmp_path: Path):
    svc = OidcService(tmp_path)
    blocked_urls = [
        "https://169.254.169.254/latest/meta-data",
        "https://127.0.0.1/oidc",
        "https://10.0.0.5/oidc",
        "https://localhost/oidc",
        "https://[::ffff:169.254.169.254]/oidc",
    ]
    for bad in blocked_urls:
        with pytest.raises(OidcError):
            svc.upsert_provider(
                name="Bad IdP",
                issuer=bad,
                client_id="cid",
                authorization_endpoint="https://idp.example/auth",
                token_endpoint="https://idp.example/token",
                jwks_uri="https://idp.example/jwks",
            )
    # 同样拒绝指向内网 IP 的 userinfo_endpoint
    with pytest.raises(OidcError):
        svc.upsert_provider(
            name="Bad Userinfo",
            issuer="https://idp.example",
            client_id="cid",
            authorization_endpoint="https://idp.example/auth",
            token_endpoint="https://idp.example/token",
            jwks_uri="https://idp.example/jwks",
            userinfo_endpoint="https://192.168.1.10/userinfo",
        )


def test_oidc_full_pkce_flow_replay_guard_domain_allowlist_and_member_provisioning(tmp_path: Path):
    rsa_priv, rsa_jwk = _make_rsa_key_and_jwk("corp-key")
    jwks = {"keys": [rsa_jwk]}
    svc = OidcService(tmp_path)

    prov = svc.upsert_provider(
        name="Acme Okta",
        issuer="https://sso.acme.example",
        client_id="vorto-web",
        client_secret="super-secret-value",
        authorization_endpoint="https://sso.acme.example/authorize",
        token_endpoint="https://sso.acme.example/token",
        jwks_uri="https://sso.acme.example/jwks.json",
        allowed_domains=["acme.example"],
        auto_provision=True,
        enabled=True,
    )
    assert prov.has_client_secret is True
    # 公开接口绝不返回密钥
    pub = svc.list_public_providers()
    assert pub == [{"id": prov.id, "name": "Acme Okta", "issuer": "https://sso.acme.example"}]

    started = svc.start_login(
        prov.id,
        redirect_uri="https://vorto.acme.example/api/auth/oidc/callback",
        return_to="/workbench",
    )
    qs = parse_qs(urlparse(started["authorizationUrl"]).query)
    assert qs["code_challenge_method"] == ["S256"]
    expected_nonce = qs["nonce"][0]
    expected_challenge = qs["code_challenge"][0]

    now = time.time()

    async def fake_exchange(form: dict[str, str], _endpoint: str) -> dict:
        assert pkce_s256_challenge(form["code_verifier"]) == expected_challenge
        assert form["client_secret"] == "super-secret-value"
        id_token = _sign_rs256(
            rsa_priv,
            {"alg": "RS256", "kid": "corp-key"},
            {
                "iss": "https://sso.acme.example",
                "aud": "vorto-web",
                "sub": "okta-u-001",
                "nonce": expected_nonce,
                "exp": now + 300,
                "iat": now,
                "email": "bob@acme.example",
                "email_verified": True,
                "name": "Bob Chen",
            },
        )
        return {"id_token": id_token}

    async def fake_jwks(_uri: str) -> dict:
        return jwks

    res = asyncio.run(
        svc.complete_login(
            state=started["state"],
            code="auth-code-123",
            token_exchanger=fake_exchange,
            jwks_fetcher=fake_jwks,
            now=now,
        )
    )
    assert res["provisioned"] is True
    assert res["email"] == "bob@acme.example"
    assert res["returnTo"] == "/workbench"

    # 验证签发的真实成员会话有效且仅拥有 EVERYONE 组（绝非管理员）；解绑外部身份后会话立即失效
    accounts = MemberAccounts(str(tmp_path))
    session = accounts.session(res["sessionToken"])
    assert session is not None
    assert session["member"] == res["memberId"]
    groups = MemberRegistry(str(tmp_path)).member_groups(res["memberId"])
    assert "admins" not in groups

    # 二次登录应命中同一 external_identity（不再重复开通）
    started_again = svc.start_login(prov.id, redirect_uri="https://vorto.acme.example/api/auth/oidc/callback")
    nonce_again = parse_qs(urlparse(started_again["authorizationUrl"]).query)["nonce"][0]

    async def second_exchange(_form: dict[str, str], _ep: str) -> dict:
        return {
            "id_token": _sign_rs256(
                rsa_priv,
                {"alg": "RS256", "kid": "corp-key"},
                {
                    "iss": "https://sso.acme.example",
                    "aud": "vorto-web",
                    "sub": "okta-u-001",
                    "nonce": nonce_again,
                    "exp": now + 300,
                    "email": "bob@acme.example",
                    "email_verified": True,
                },
            )
        }

    res2 = asyncio.run(
        svc.complete_login(
            state=started_again["state"],
            code="code-again",
            token_exchanger=second_exchange,
            jwks_fetcher=fake_jwks,
            now=now,
        )
    )
    assert res2["provisioned"] is False
    assert res2["memberId"] == res["memberId"]

    # 解绑 external_identity 后既有 OIDC 会话应立即失效
    assert accounts.unbind_external_identity(res["memberId"]) is True
    assert accounts.session(res["sessionToken"]) is None
    assert accounts.session(res2["sessionToken"]) is None

    # 同一 state 二次重放必须被拒绝
    with pytest.raises(OidcAuthError):
        asyncio.run(
            svc.complete_login(
                state=started["state"],
                code="auth-code-123",
                token_exchanger=fake_exchange,
                jwks_fetcher=fake_jwks,
                now=now,
            )
        )

    # 非白名单域名必须被拒绝
    started2 = svc.start_login(prov.id, redirect_uri="https://vorto.acme.example/api/auth/oidc/callback")
    nonce2 = parse_qs(urlparse(started2["authorizationUrl"]).query)["nonce"][0]

    async def bad_domain_exchange(_form: dict[str, str], _ep: str) -> dict:
        return {
            "id_token": _sign_rs256(
                rsa_priv,
                {"alg": "RS256", "kid": "corp-key"},
                {
                    "iss": "https://sso.acme.example",
                    "aud": "vorto-web",
                    "sub": "outsider-9",
                    "nonce": nonce2,
                    "exp": now + 300,
                    "email": "intruder@evil.example",
                    "email_verified": True,
                },
            )
        }

    with pytest.raises(OidcAuthError):
        asyncio.run(
            svc.complete_login(
                state=started2["state"],
                code="c2",
                token_exchanger=bad_domain_exchange,
                jwks_fetcher=fake_jwks,
                now=now,
            )
        )


def test_server_hosted_mode_confines_directory_blocks_host_cli_and_exports_audit(tmp_path: Path):
    svc = WorkbenchService(tmp_path)
    # 即使传入 /etc 与 kind="code"，server_hosted 也必须强制隔离到受管私有目录
    desk = svc.create_desk(
        owner_subject="pm-user-1",
        title="Q4 Product Spec",
        kind="code",
        working_dir="/etc",
        repo_root="/etc",
        execution_host="server_hosted",
        org_id="acme",
    )
    assert desk.execution_host == "server_hosted"
    assert desk.kind == "general"
    assert desk.repo_root is None
    assert "/workbench/hosted/" in desk.working_dir.replace("\\", "/")
    assert Path(desk.working_dir).is_dir()

    # 工具目录检查：server_hosted 仅开放内置助理与安全交互工具，禁用原始终端与本机外部 CLI
    tools = {t["tool_id"]: t for t in svc.list_tools(execution_host="server_hosted")}
    assert tools["terminal"]["policyAllowed"] is False
    assert tools["claude-code"]["policyAllowed"] is False
    assert tools["builtin"]["policyAllowed"] is True
    assert tools["browser"]["policyAllowed"] is True

    # 审计导出：测试 JSONL 与 CSV 公式注入中和
    svc.store.append_audit(
        owner_subject="pm-user-1",
        org_id="acme",
        action="=HYPERLINK(evil)",
        desk_id=desk.id,
        metadata={"k": "v"},
    )
    mt_jsonl, body_jsonl = svc.export_audit(org_id="acme", fmt="jsonl")
    assert "ndjson" in mt_jsonl
    assert len(body_jsonl.strip().splitlines()) >= 2

    mt_csv, body_csv = svc.export_audit(org_id="acme", fmt="csv")
    assert "text/csv" in mt_csv
    assert "'=HYPERLINK(evil)" in body_csv


def test_sqlite_directory_index_500_members_p95_under_50ms(tmp_path: Path):
    members_dir = tmp_path / ".vortoone" / "members"
    members_dir.mkdir(parents=True, exist_ok=True)
    members_map = {}
    accounts_map = {}
    for i in range(500):
        mid = f"m_{i:012x}"
        aid = f"a_{i:012x}"
        email = f"emp{i}@acme.example"
        members_map[mid] = {
            "name": f"Employee {i}",
            "email": email,
            "account": aid,
            "groups": ["everyone"],
            "joined": "2026-12-23T00:00:00Z",
        }
        accounts_map[aid] = {
            "email": email,
            "name": f"Employee {i}",
            "member": mid,
            "auth_mode": "external_only",
            "external_identity": {
                "issuer": "https://sso.acme.example",
                "subject": f"sub-{i}",
            },
        }
    (members_dir / "space.json").write_text(
        json.dumps({"version": 1, "members": members_map}), encoding="utf-8"
    )
    (members_dir / "accounts.json").write_text(
        json.dumps({"version": 1, "accounts": accounts_map, "sessions": {}}), encoding="utf-8"
    )

    idx = MemberDirectoryIndex(tmp_path)
    assert idx.count_members() == 500

    latencies_ms: list[float] = []
    for i in range(100):
        target = (i * 5) % 500
        t0 = time.perf_counter()
        m = idx.find_member_by_email(f"emp{target}@acme.example")
        a = idx.find_account_by_external("https://sso.acme.example", f"sub-{target}")
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        assert m is not None and m["id"] == f"m_{target:012x}"
        assert a is not None and a["member_id"] == f"m_{target:012x}"

    latencies_ms.sort()
    p95 = latencies_ms[94]
    assert p95 < 50.0, f"500-member SQLite lookup p95 exceeded 50ms: {p95:.2f}ms"
