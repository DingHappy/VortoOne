"""Exercise the real OIDC callback, account files and independent browser / desktop cookie jars."""

import base64
import json
import secrets
import time
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import httpx
import pytest

from src.web import member_auth, server
from src.workflow.members import oidc, registry
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.registry import MemberRegistry

ISSUER = "https://enterprise-id.example"
EMAIL = "employee@example.org"
ORIGIN = "https://work.example"
DESKTOP = "/api/auth/desktop/"


def _encode(value):
    if not isinstance(value, bytes):
        value = json.dumps(value).encode()
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _client():
    return TestClient(
        server.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, follow_redirects=False
    )


@pytest.fixture
def login(tmp_path, monkeypatch):
    """Substitute only IdP network traffic. Sign each response against its actual nonce."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", secrets.token_urlsafe(32))
    monkeypatch.setenv("VORTOONE_PUBLIC_URL", ORIGIN)
    key = Ed25519PrivateKey.generate()
    provider = oidc.OidcService(tmp_path).upsert_provider(
        name="Enterprise",
        issuer=ISSUER,
        client_id="web",
        authorization_endpoint=ISSUER + "/authorize",
        token_endpoint=ISSUER + "/token",
        jwks_uri=ISSUER + "/keys",
        auto_provision=True,
    )
    oidc.clear_jwks_cache()
    params = {}

    def exchange(request):
        if request.url.path == "/keys":
            return httpx.Response(
                200,
                json={
                    "keys": [
                        {
                            "kid": "one",
                            "kty": "OKP",
                            "crv": "Ed25519",
                            "x": _encode(key.public_key().public_bytes_raw()),
                        }
                    ]
                },
            )
        assert request.url.path == "/token"
        body = parse_qs(request.content.decode())
        assert body["redirect_uri"] == [ORIGIN + "/api/auth/oidc/callback"]
        assert oidc.pkce_s256_challenge(body["code_verifier"][0]) == params["code_challenge"][0]
        header = _encode({"kid": "one", "alg": "EdDSA"})
        claims = _encode(
            {
                "iss": ISSUER,
                "aud": "web",
                "exp": time.time() + 300,
                "nonce": params["nonce"][0],
                "sub": "person1",
                "name": "Employee",
                "email": EMAIL,
                "email_verified": True,
            }
        )
        msg = f"{header}.{claims}"
        return httpx.Response(200, json={"id_token": msg + "." + _encode(key.sign(msg.encode()))})

    monkeypatch.setattr(
        oidc,
        "_build_safe_http_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(exchange)),
    )

    def complete(browser, request_id=None):
        started = browser.post(
            "/api/auth/oidc/start", json={"providerId": provider.id, "desktopRequestId": request_id}
        )
        assert started.status_code == 200, started.text
        params.update(parse_qs(urlsplit(started.json()["authorizationUrl"]).query))
        callback = browser.get(
            "/api/auth/oidc/callback", params={"state": params["state"][0], "code": "ok"}
        )
        assert callback.status_code == 303
        return callback.headers["location"]

    yield complete
    oidc.clear_jwks_cache()


@pytest.mark.parametrize("invalidate", [None, "unbind", "expired"])
def test_confirmed_browser_login_redeems_once_in_the_opening_window(tmp_path, login, invalidate):
    app, browser, other = _client(), _client(), _client()
    verifier = secrets.token_urlsafe(32)
    challenge = {"challenge": oidc.pkce_s256_challenge(verifier)}
    assert (
        app.post(
            DESKTOP + "open", json=challenge, headers={"Origin": "https://other.example"}
        ).status_code
        == 403
    )
    opened = app.post(DESKTOP + "open", json=challenge).json()
    rid = opened["requestId"]
    request = {"requestId": rid}
    assert other.post(DESKTOP + "request", json=request).status_code == 401
    assert login(browser, rid) == f"/desktop/sign-in?provider=oidc&request={rid}&done=1"
    # Even another valid session of this person cannot approve the pending request.
    assert login(other) == "/workbench"
    assert other.post(DESKTOP + "handoff", json=request).status_code == 401
    assert browser.post(DESKTOP + "request", json=request).json() == {"code": opened["code"]}
    assert app.post(DESKTOP + "redeem", json={"verifier": verifier}).json() == {"signedIn": False}
    assert browser.post(DESKTOP + "handoff", json=request).status_code == 200
    assert browser.post(DESKTOP + "handoff", json=request).status_code == 401
    assert other.post(DESKTOP + "redeem", json={"verifier": secrets.token_urlsafe(32)}).json() == {
        "signedIn": False
    }
    accounts = MemberAccounts(str(tmp_path))
    source = browser.cookies[member_auth.MEMBER_COOKIE]
    who = accounts.session(source)
    if invalidate == "unbind":
        accounts.unbind_external_identity(who["member"])
    if invalidate == "expired":
        with oidc.OidcService(tmp_path)._tx() as conn:
            conn.execute("UPDATE oidc_desktop_requests SET expires_at = 0")
    redeemed = app.post(DESKTOP + "redeem", json={"verifier": verifier})
    assert redeemed.json() == {"signedIn": invalidate is None}
    if invalidate:
        assert member_auth.MEMBER_COOKIE not in app.cookies
    else:
        token = app.cookies[member_auth.MEMBER_COOKIE]
        assert token != source
        assert accounts.session(token) == who
        assert app.get("/api/auth/oidc/admin/providers").status_code == 403
        assert app.get("/api/workbench/desks").status_code == 200
        accounts.unbind_external_identity(who["member"])
        assert accounts.session(token) is None
    assert app.post(DESKTOP + "redeem", json={"verifier": verifier}).json() == {"signedIn": False}


def test_oidc_email_link_preserves_existing_mobile_binding_and_does_not_revive_sessions(
    tmp_path, login
):
    accounts = MemberAccounts(str(tmp_path))
    aid = accounts.create(EMAIL, "Employee", "example-password")
    mid = MemberRegistry(str(tmp_path)).provision_external_member(
        name="Employee", email=EMAIL, account=aid, issuer=ISSUER
    )
    accounts.bind_member(aid, mid)
    password_token = accounts.open_session(aid)
    mobile = ("https://account.vortotech.com", "123")
    accounts.bind_external_identity(mid, *mobile)
    browser = _client()
    assert login(browser).startswith("/login?oidc_error=")
    assert member_auth.MEMBER_COOKIE not in browser.cookies
    assert accounts.find_by_external_identity(*mobile)["id"] == aid
    accounts.unbind_external_identity(mid)
    assert login(browser) == "/workbench"
    old = browser.cookies[member_auth.MEMBER_COOKIE]
    assert accounts.session(old)["id"] == aid
    accounts.unbind_external_identity(mid)
    assert login(browser) == "/workbench"
    assert accounts.session(old) is None
    second = browser.cookies[member_auth.MEMBER_COOKIE]
    accounts.bind_external_identity(mid, *mobile)
    accounts.bind_external_identity(mid, ISSUER, "person1")
    assert accounts.session(second) is None
    assert accounts.session(password_token)["id"] == aid


@pytest.mark.parametrize("failure", ["capacity", "after_replace", "bind"])
def test_oidc_can_retry_after_roster_or_account_link_failure(tmp_path, monkeypatch, login, failure):
    browser = _client()
    accounts = MemberAccounts(str(tmp_path))
    members = MemberRegistry(str(tmp_path))
    with monkeypatch.context() as m:
        if failure == "capacity":
            m.setattr(registry, "MAX_MEMBERS", 0)
        elif failure == "after_replace":
            provision = MemberRegistry.provision_external_member

            def replaced(self, **kwargs):
                provision(self, **kwargs)
                raise OSError("could not sync roster directory")

            m.setattr(MemberRegistry, "provision_external_member", replaced)
        else:

            def write_failed(*args):
                raise OSError("could not persist account link")

            m.setattr(MemberAccounts, "bind_member", write_failed)
        assert login(browser).startswith("/login?oidc_error=")
    assert accounts.account_with_email(EMAIL) is None
    assert members.snapshot()["members"] == {}
    assert login(browser) == "/workbench"
    assert len(members.snapshot()["members"]) == 1
    assert accounts.session(browser.cookies[member_auth.MEMBER_COOKIE])["email"] == EMAIL


def test_oidc_rechecks_index_candidates_and_falls_back_on_mismatch(tmp_path, monkeypatch, login):
    from contextlib import closing
    from src.workflow.members.sqlite_index import MemberDirectoryIndex

    browser = _client()
    accounts = MemberAccounts(str(tmp_path))
    assert login(browser) == "/workbench"
    aid = accounts.account_with_email(EMAIL)
    mid = accounts.get(aid)["member"]
    # The first lookup of an existing account warms the index. Session churn alone must
    # not force a rebuild on every subsequent callback.
    assert login(browser) == "/workbench"
    index = MemberDirectoryIndex(tmp_path)
    seen = []
    original = MemberAccounts.find_by_external_identity

    def record(self, issuer, subject, **kwargs):
        seen.append(kwargs.get("candidate_id"))
        return original(self, issuer, subject, **kwargs)

    monkeypatch.setattr(MemberAccounts, "find_by_external_identity", record)
    with monkeypatch.context() as m:

        def unexpected_rebuild(*args):
            pytest.fail("Unexpected full rebuild for a valid account hint")

        m.setattr(MemberDirectoryIndex, "sync_if_stale", unexpected_rebuild)
        assert login(browser) == "/workbench"
        assert seen == [aid]

    other = accounts.create("other@example.org", "Other", "another-password")
    with closing(index._connect()) as conn:
        conn.execute("UPDATE accounts_idx SET account_id=? WHERE account_id=?", (other, aid))
    assert login(browser) == "/workbench"
    assert seen[-1] == other
    assert accounts.session(browser.cookies[member_auth.MEMBER_COOKIE])["id"] == aid

    accounts.unbind_external_identity(mid)
    fresh = _client()
    assert login(fresh).startswith("/login?oidc_error=")
    assert seen[-1] == aid
    assert member_auth.MEMBER_COOKIE not in fresh.cookies
    assert accounts.find_by_external_identity(ISSUER, "person1") is None


@pytest.mark.parametrize("failure", ["corrupt", "symlink", "unwritable"])
def test_oidc_uses_authoritative_account_when_index_is_unavailable(
    tmp_path, monkeypatch, login, failure
):
    from src.workflow.members.sqlite_index import MemberDirectoryIndex

    browser = _client()
    assert login(browser) == "/workbench"
    accounts = MemberAccounts(str(tmp_path))
    aid = accounts.account_with_email(EMAIL)
    db = accounts.directory / "directory_index.sqlite3"
    target = tmp_path / "untouched"
    target.write_text("unchanged")
    if failure == "corrupt":
        db.write_bytes(b"invalid sqlite database")
    elif failure == "symlink":
        db.unlink()
        db.symlink_to(target)
    else:

        def unavailable(self):
            raise PermissionError("read-only")

        monkeypatch.setattr(MemberDirectoryIndex, "_init_db", unavailable)

    assert login(browser) == "/workbench"
    assert accounts.session(browser.cookies[member_auth.MEMBER_COOKIE])["id"] == aid
    assert target.read_text() == "unchanged"
