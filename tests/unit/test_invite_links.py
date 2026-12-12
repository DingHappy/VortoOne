"""邀请链接（主人 2026-11-23 定）：所有者开链接；拿到的人只能申请，进门要所有者批准。
邮箱验证码是开关（默认关）：没证实的邮箱批准后生成邀请由所有者转交，证实了且设了密码的批准后直接进门。"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from src.utils.state_dir import state_dir
from src.workflow.members import join_codes
from tests.unit.test_member_agents import ORIGIN, PASSWORD, _join, home  # noqa: F401 - pytest fixture


def _visitor(home):
    return TestClient(home["app"], headers=ORIGIN)


def _token(link):
    return link["url"].rsplit("/", 1)[1]


def _ask(home, token, **body):
    return _visitor(home).post(f"/api/app/invitations/{token}/requests",
                               json={"name": "小李", "email": "li@example.com", **body})


def test_the_owner_opens_lists_renews_and_turns_off_links(home):
    owner, base = home["owner"], home["base"]
    plain = owner.post(f"{base}/invite-links", json={})
    assert plain.status_code == 200, plain.text
    assert plain.json()["url"].startswith("http://testserver/invite/") and plain.json()["maxUses"] is None
    again = owner.post(f"{base}/invite-links", json={})
    assert again.json()["id"] == plain.json()["id"]                         # 这个家自己的那条：续期不另开
    own = owner.post(f"{base}/invite-links", json={"maxUses": 5, "expiresIn": "7d"}).json()
    assert own["id"] != plain.json()["id"] and own["maxUses"] == 5
    links = owner.get(f"{base}/invite-links").json()["links"]
    assert {row["id"] for row in links} == {plain.json()["id"], own["id"]}
    assert all(row["waiting"] == 0 and row["uses"] == 0 for row in links)
    changed = owner.patch(f"{base}/invite-links/{own['id']}", json={"maxUses": 10, "expiresIn": "never"})
    assert changed.json()["maxUses"] == 10 and changed.json()["neverExpires"] is True
    assert changed.json()["url"] == own["url"]                               # 同一个地址
    assert owner.post(f"{base}/invite-links/{own['id']}/renew", json={}).status_code == 200
    for bad in ({"maxUses": 3}, {"expiresIn": "2y"}, {"agentIds": ["x"]}, {"channelIds": ["c"]}, {"other": 1}):
        assert owner.post(f"{base}/invite-links", json=bad).status_code == 400, bad
    assert owner.delete(f"{base}/invite-links/{own['id']}").status_code == 204
    assert [row["id"] for row in owner.get(f"{base}/invite-links").json()["links"]] == [plain.json()["id"]]
    preview = _visitor(home).get(f"/api/app/invitations/{_token(own)}").json()
    assert preview["kind"] == "link" and preview["closed"] is True
    member = _join(home)
    for method, path in (("get", "/invite-links"), ("post", "/invite-links")):
        assert getattr(member, method)(base + path, **({"json": {}} if method == "post" else {})).status_code == 403
    assert TestClient(home["app"]).get(f"{base}/invite-links").status_code == 401


def test_a_visitor_asks_and_the_owner_approval_makes_an_invitation_to_pass_on(home):
    owner, base = home["owner"], home["base"]
    link = owner.post(f"{base}/invite-links", json={}).json()
    token = _token(link)
    preview = _visitor(home).get(f"/api/app/invitations/{token}").json()
    assert preview == {"orgName": preview["orgName"], "email": "", "role": "member", "kind": "link",
                       "invitedBy": None, "mode": "personal", "agents": []}
    assert _visitor(home).get("/api/app/auth-config").json()["passwordReset"] is False          # 默认不发信
    asked = _ask(home, token, note="朋友推荐", password=PASSWORD)
    assert asked.status_code == 200, asked.text
    assert asked.json() == {"status": "pending", "email": "li@example.com", "emailed": False}   # 没证实：不收密码、不给 key
    [row] = owner.get(f"{base}/join-requests").json()["requests"]
    assert (row["name"], row["email"], row["note"], row["verified"]) == ("小李", "li@example.com", "朋友推荐", False)
    assert row["link"]["id"] == link["id"]
    saved = json.loads((state_dir(home["root"]) / "members" / "registry.json").read_text()) \
        if (state_dir(home["root"]) / "members" / "registry.json").exists() else None
    if saved is not None:
        assert all(item.get("sealed") is None for item in saved.get("link_requests", {}).values())
    approved = owner.post(f"{base}/join-requests/{row['id']}/approve", json={})
    assert approved.status_code == 200, approved.text
    assert approved.json()["outcome"] == "invited" and approved.json()["url"].startswith("http://testserver/invite/")
    assert owner.get(f"{base}/join-requests").json()["requests"] == []
    invite = _visitor(home).get(f"/api/app/invitations/{approved.json()['url'].rsplit('/', 1)[1]}").json()
    assert invite["kind"] == "email" and invite["email"] == "li@example.com"            # 写着他的邮箱，转给本人
    assert owner.get(f"{base}/invite-links").json()["links"][0]["uses"] == 1


def test_link_limits_closing_and_denial(home):
    owner, base = home["owner"], home["base"]
    link = owner.post(f"{base}/invite-links", json={"maxUses": 1}).json()
    token = _token(link)
    assert _ask(home, token).status_code == 200
    assert _ask(home, token, email="wang@example.com").status_code == 200
    rows = owner.get(f"{base}/join-requests").json()["requests"]
    assert len(rows) == 2
    assert owner.post(f"{base}/join-requests/{rows[0]['id']}/approve", json={}).status_code == 200
    full = owner.post(f"{base}/join-requests/{rows[1]['id']}/approve", json={})
    assert full.status_code == 409 and full.json()["error"]["code"] == "join.link_full_approval"
    assert _visitor(home).get(f"/api/app/invitations/{token}").json().get("full") is True
    late = _ask(home, token, email="zhao@example.com")
    assert late.status_code == 409 and late.json()["error"]["code"] == "join.link_full"
    assert owner.post(f"{base}/join-requests/{rows[1]['id']}/deny", json={}).status_code == 204
    other = owner.post(f"{base}/invite-links", json={"expiresIn": "1d"}).json()
    assert _ask(home, _token(other), email="zhou@example.com").status_code == 200
    assert owner.delete(f"{base}/invite-links/{other['id']}").status_code == 204
    assert owner.get(f"{base}/join-requests").json()["requests"] == []                  # 关掉：它的申请一起关
    closed = _ask(home, _token(other), email="wu@example.com")
    assert closed.status_code == 409 and closed.json()["error"]["code"] == "join.closed"
    assert _visitor(home).post("/api/app/invitations/nope/requests", json={"name": "x", "email": "a@b.co"}).status_code == 404


def test_bad_requests_and_signed_in_people(home):
    owner, base = home["owner"], home["base"]
    token = _token(owner.post(f"{base}/invite-links", json={}).json())
    for body in ({"name": "", "email": "li@example.com"}, {"name": "小李", "email": "nope"},
                 {"name": "小李", "email": "li@example.com", "note": "x" * 201},
                 {"name": "小李", "email": "li@example.com", "extra": 1}):
        assert _visitor(home).post(f"/api/app/invitations/{token}/requests", json=body).status_code == 400, body
    hostile = TestClient(home["app"], headers={"Origin": "https://elsewhere.example"})
    assert hostile.post(f"/api/app/invitations/{token}/requests",
                        json={"name": "小李", "email": "li@example.com"}).status_code == 403
    member = _join(home)
    assert member.post(f"/api/app/invitations/{token}/requests", json={}).status_code == 409
    assert owner.get(f"{base}/join-requests").json()["requests"] == []


def test_expired_link_leaves_an_application_unreviewable_until_renewed(home, monkeypatch):
    from src.workflow.members import invite_links

    owner, base = home["owner"], home["base"]
    moment = datetime.now(timezone.utc)
    monkeypatch.setattr(invite_links, "_now", lambda: moment)
    link = owner.post(f"{base}/invite-links", json={"expiresIn": "30m", "maxUses": 1}).json()
    token = _token(link)
    assert _ask(home, token).status_code == 200
    [row] = owner.get(f"{base}/join-requests").json()["requests"]
    moment += timedelta(minutes=30)
    assert _visitor(home).get(f"/api/app/invitations/{token}").json()["closed"] is True
    assert owner.get(f"{base}/join-requests").json()["requests"] == []
    approval = f"{base}/join-requests/{row['id']}/approve"
    refused = owner.post(approval, json={})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "join.closed"
    assert owner.get(f"{base}/invitations").json()["invitations"] == []
    assert owner.post(f"{base}/invite-links/{link['id']}/renew", json={}).status_code == 200
    [pending] = owner.get(f"{base}/join-requests").json()["requests"]
    assert pending["id"] == row["id"] and not pending["link"]["full"]
    assert owner.post(approval, json={}).json()["outcome"] == "invited"


def test_codes_are_off_by_default_and_say_so(home, monkeypatch):
    owner, base = home["owner"], home["base"]
    token = _token(owner.post(f"{base}/invite-links", json={}).json())
    off = _visitor(home).post(f"/api/app/invitations/{token}/code", json={"email": "li@example.com"})
    assert off.status_code == 409 and off.json()["error"]["code"] == "join.codes_off"
    monkeypatch.setenv("VORTOONE_JOIN_EMAIL_CODES", "1")                           # 只开开关、没配发信：照样关着
    assert _visitor(home).post(f"/api/app/invitations/{token}/code", json={"email": "li@example.com"}).status_code == 409
    assert _visitor(home).get("/api/app/auth-config").json()["passwordReset"] is False


@pytest.fixture
def mail(monkeypatch):
    sent = []
    monkeypatch.setenv("VORTOONE_JOIN_EMAIL_CODES", "1")
    monkeypatch.setenv("VORTOONE_SMTP_URL", "smtp+starttls://user:secret@mail.example:587")
    monkeypatch.setenv("VORTOONE_MAIL_FROM", "home@example.com")
    monkeypatch.setattr(join_codes, "CODES", join_codes.JoinCodes(send=lambda to, subject, text: sent.append((to, text))))
    return sent


def _code(mail):
    return mail[-1][1].split("验证码是 ")[1][:6]


@pytest.mark.parametrize("failed_store", ["account", "members"])
def test_direct_approval_retries_without_losing_the_application_or_seat(home, mail, monkeypatch, failed_store):
    from src.workflow.members.accounts import MemberAccounts
    from src.workflow.members.registry import MemberRegistry

    owner, base = home["owner"], home["base"]
    token = _token(owner.post(f"{base}/invite-links", json={"maxUses": 1}).json())
    visitor = _visitor(home)
    origin = f"/api/app/invitations/{token}"
    email = "li@example.com"
    assert visitor.post(origin + "/code", json={"email": email}).status_code == 200
    assert visitor.post(origin + "/code/check", json={"email": email, "code": _code(mail)}).status_code == 200
    key = _ask(home, token, password=PASSWORD).json()["key"]
    [row] = owner.get(f"{base}/join-requests").json()["requests"]
    approval = f"{base}/join-requests/{row['id']}/approve"

    def unavailable(*args, **kwargs):
        raise OSError("temporary write failure")

    with monkeypatch.context() as patch:
        store = MemberAccounts if failed_store == "account" else MemberRegistry
        patch.setattr(store, "_save", unavailable)
        assert owner.post(approval, json={}).status_code == 409
    prepared = MemberAccounts(home["root"]).account_with_email(email)
    if failed_store == "members":
        assert prepared
        assert visitor.post("/api/auth/sign-in/email", json={"email": email, "password": PASSWORD}).status_code == 200
        assert visitor.get("/api/app/me").json()["organizations"] == []
        assert visitor.post(origin + "/requests", json={}).json()["status"] == "pending"
        assert visitor.get(origin + "?receipt=1").json()["you"]["request"]["status"] == "pending"
    else:
        assert prepared is None
    assert owner.get(f"{base}/join-requests").json()["requests"] == [row]
    assert owner.get(f"{base}/invite-links").json()["links"][0]["uses"] == 0
    assert visitor.post(origin + "/requests/claim", json={"key": key}).json() == {"status": "pending"}

    assert owner.post(approval, json={}).json() == {"outcome": "joined"}
    assert owner.post(approval, json={}).json() == {"outcome": "joined"}
    assert owner.get(f"{base}/invite-links").json()["links"][0]["uses"] == 1
    assert owner.get(f"{base}/join-requests").json()["requests"] == []
    if prepared:
        assert MemberAccounts(home["root"]).account_with_email(email) == prepared
    joined = visitor.post(origin + "/requests/claim", json={"key": key}).json()
    assert joined["status"] == "in"
    assert visitor.post("/api/auth/sign-in/one-time-token", json={"token": joined["signIn"]}).status_code == 200
    assert visitor.get("/api/app/me").json()["organizations"][0]["id"] == joined["orgId"]


def _signed_in_guest(home, email, name):
    named = home["owner"].post(f"{home['base']}/invitations", json={"email": email})
    assert named.status_code == 200, named.text
    guest = _visitor(home)
    signed = guest.post("/api/auth/sign-up/email", json={"email": email, "name": name, "password": PASSWORD},
                        headers={"X-Invitation-Token": _token(named.json())})
    assert signed.status_code == 200, signed.text
    assert guest.get("/api/app/me").json()["organizations"] == []
    return guest


@pytest.mark.parametrize("with_codes", [False, True])
def test_signed_in_guest_can_apply_and_see_their_approval(home, with_codes, request):
    outbox = request.getfixturevalue("mail") if with_codes else []
    owner, base = home["owner"], home["base"]
    email = "guest@example.com"
    guest = _signed_in_guest(home, email, "小李")
    other = _signed_in_guest(home, "other@example.com", "小王")
    link = owner.post(f"{base}/invite-links", json={"maxUses": 1}).json()
    url = f"/api/app/invitations/{_token(link)}"
    receipt = url + "?receipt=1"
    assert guest.post(url + "/requests", json={}, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert guest.post(url + "/requests", json={"email": "other@example.com"}).status_code == 400
    if with_codes:
        no_proof = guest.post(url + "/requests", json={})
        assert no_proof.json()["error"]["code"] == "join.code_required"
        sent = guest.post(url + "/code", json={})
        assert sent.status_code == 200 and sent.json()["email"] == outbox[-1][0] == email
        checked = guest.post(url + "/code/check", json={"code": _code(outbox)})
        assert checked.status_code == 200 and checked.json() == {"verified": True}
    asked = guest.post(url + "/requests", json={"note": "一起做项目"})
    assert asked.status_code == 200, asked.text
    assert asked.json() == {"status": "pending", "email": email, "emailed": False}
    if not with_codes:
        # An anonymous submission for the same email cannot overwrite the account's application.
        duplicate = _visitor(home).post(url + "/requests", json={"name": "别的名字", "email": email})
        assert duplicate.json() == asked.json()
    [row] = owner.get(f"{base}/join-requests").json()["requests"]
    assert (row["name"], row["email"], row["note"], row["verified"]) == ("小李", email, "一起做项目", with_codes)
    pending = guest.get(receipt)
    assert pending.headers["cache-control"] == "private, no-store"
    assert pending.json()["you"]["request"] == {"status": "pending", "reason": None}
    assert "you" not in guest.get(url).json()
    assert "you" not in _visitor(home).get(receipt).json()
    assert other.get(receipt).json()["you"]["request"] is None
    approved = owner.post(f"{base}/join-requests/{row['id']}/approve", json={})
    assert approved.status_code == 200 and approved.json()["outcome"] == "invited"
    assert guest.get(receipt).json()["full"] is True
    assert guest.get(receipt).json()["you"]["request"]["status"] == "approved"
    accepted = guest.post(f"/api/app/invitations/{_token(approved.json())}/accept", json={})
    assert accepted.status_code == 200, accepted.text
    joined = guest.get(receipt).json()["you"]
    assert joined["member"] is True and joined["orgId"] == accepted.json()["orgId"]
    assert guest.post(url + "/requests", json={}).json()["error"]["code"] == "join.already_in"


def test_resubmitting_after_approval_does_not_create_another_application(home):
    owner, base = home["owner"], home["base"]
    guest = _signed_in_guest(home, "guest@example.com", "小李")
    token = _token(owner.post(f"{base}/invite-links", json={"maxUses": 5}).json())
    url = f"/api/app/invitations/{token}"
    first = guest.post(url + "/requests", json={})
    assert first.status_code == 200
    [applicant] = owner.get(f"{base}/join-requests").json()["requests"]
    assert owner.post(f"{base}/join-requests/{applicant['id']}/approve", json={}).status_code == 200

    retry = guest.post(url + "/requests", json={})
    assert retry.json() == first.json()
    assert guest.get(url + "?receipt=1").json()["you"]["request"]["status"] == "approved"
    assert owner.get(f"{base}/join-requests").json()["requests"] == []
    assert owner.get(f"{base}/invite-links").json()["links"][0]["uses"] == 1


def test_with_codes_on_a_proven_visitor_with_a_password_gets_in_on_approval(home, mail):
    owner, base = home["owner"], home["base"]
    token = _token(owner.post(f"{base}/invite-links", json={}).json())
    visitor = _visitor(home)
    assert visitor.get("/api/app/auth-config").json()["passwordReset"] is True
    unproven = _ask(home, token, password=PASSWORD)
    assert unproven.status_code == 400 and unproven.json()["error"]["code"] == "join.code_required"
    sent = visitor.post(f"/api/app/invitations/{token}/code", json={"email": "li@example.com"})
    assert sent.status_code == 200 and sent.json() == {"email": "li@example.com", "resendIn": 60}
    wait = visitor.post(f"/api/app/invitations/{token}/code", json={"email": "li@example.com"})
    assert wait.status_code == 429 and wait.json()["error"]["retryIn"] > 0
    wrong = visitor.post(f"/api/app/invitations/{token}/code/check", json={"email": "li@example.com", "code": "000000"
                         if _code(mail) != "000000" else "111111"})
    assert wrong.status_code == 400
    assert visitor.post(f"/api/app/invitations/{token}/code/check",
                        json={"email": "li@example.com", "code": _code(mail)}).json() == {"verified": True}
    asked = _ask(home, token, password=PASSWORD)
    assert asked.status_code == 200 and asked.json()["key"]
    key = asked.json()["key"]
    assert visitor.post(f"/api/app/invitations/{token}/requests/claim", json={"key": key}).json() == {"status": "pending"}
    assert visitor.post(f"/api/app/invitations/{token}/requests/claim", json={"key": "x" * 32}).status_code == 404
    [row] = owner.get(f"{base}/join-requests").json()["requests"]
    assert row["verified"] is True
    approved = owner.post(f"{base}/join-requests/{row['id']}/approve", json={})
    assert approved.json() == {"outcome": "joined"}
    claim = visitor.post(f"/api/app/invitations/{token}/requests/claim", json={"key": key}).json()
    assert claim["status"] == "in" and claim["orgId"]
    signed = visitor.post("/api/auth/sign-in/one-time-token", json={"token": claim["signIn"]})
    assert signed.status_code == 200 and signed.json()["user"]["email"] == "li@example.com"
    assert visitor.get("/api/app/me").json()["user"]["email"] == "li@example.com"       # 用申请时设的密码进了门
    again = TestClient(home["app"], headers=ORIGIN)
    assert again.post("/api/auth/sign-in/email", json={"email": "li@example.com", "password": PASSWORD}).status_code == 200


def test_a_denied_visitor_hears_it_and_the_password_digest_is_dropped(home, mail):
    owner, base = home["owner"], home["base"]
    token = _token(owner.post(f"{base}/invite-links", json={}).json())
    visitor = _visitor(home)
    visitor.post(f"/api/app/invitations/{token}/code", json={"email": "li@example.com"})
    visitor.post(f"/api/app/invitations/{token}/code/check", json={"email": "li@example.com", "code": _code(mail)})
    key = _ask(home, token, password=PASSWORD).json()["key"]
    [row] = owner.get(f"{base}/join-requests").json()["requests"]
    assert owner.post(f"{base}/join-requests/{row['id']}/deny", json={}).status_code == 204
    assert visitor.post(f"/api/app/invitations/{token}/requests/claim", json={"key": key}).json() == {
        "status": "denied", "reason": None}
    raw = "".join(path.read_text() for path in (state_dir(home["root"]) / "members").glob("*.json"))
    assert '"sealed": {' not in raw and PASSWORD not in raw


def test_password_reset_by_mail_only_with_mail_and_never_reveals_accounts(home, monkeypatch):
    member = _join(home)
    visitor = _visitor(home)
    off = visitor.post("/api/auth/request-password-reset", json={"email": "ana@example.com"})
    assert off.status_code == 409 and off.json()["code"] == "MAIL_OFF"
    sent = []
    monkeypatch.setenv("VORTOONE_JOIN_EMAIL_CODES", "1")
    monkeypatch.setenv("VORTOONE_SMTP_URL", "smtp+starttls://user:secret@mail.example:587")
    monkeypatch.setenv("VORTOONE_MAIL_FROM", "home@example.com")
    monkeypatch.setattr(join_codes, "CODES", join_codes.JoinCodes(send=lambda to, subject, text: sent.append((to, text))))
    known = visitor.post("/api/auth/request-password-reset", json={"email": "ana@example.com",
                                                                  "redirectTo": "https://evil.example/x"})
    unknown = visitor.post("/api/auth/request-password-reset", json={"email": "nobody@example.com"})
    assert known.json() == unknown.json() == {"status": True}                     # 回答一样：看不出谁有账号
    [(to, text)] = sent
    assert to == "ana@example.com" and "http://testserver/reset-password?token=" in text and "evil" not in text
    token = text.split("token=")[1].split()[0]
    reset = visitor.post("/api/auth/reset-password", json={"token": token, "newPassword": "another long secret"})
    assert reset.status_code == 200
    assert member is not None


def test_the_mail_password_never_reaches_agent_subprocesses(monkeypatch):
    from src.sandbox.policy import child_env
    monkeypatch.setenv("VORTOONE_SMTP_URL", "smtp+starttls://user:secret@mail.example:587")
    assert "VORTOONE_SMTP_URL" not in child_env()


@pytest.mark.parametrize("origin, public", [
    ("", False), ("https://127.0.0.1:4080", False), ("https://localhost", False),
    ("https://[::1]", False), ("http://untrusted.example", False),
    ("https://workspace.example.com:8443/", True),
])
def test_invite_route_matches_configured_destination_without_exposing_host(home, monkeypatch, origin, public):
    monkeypatch.setenv("VORTOONE_PUBLIC_URL", origin)
    config = _visitor(home).get("/api/app/auth-config").json()
    assert config["hasPublicInviteOrigin"] is public
    assert not origin or origin not in json.dumps(config)
    made = home["owner"].post(home["base"] + "/invite-links", json={}).json()
    assert made["url"].startswith((origin.rstrip("/") if public else "http://testserver") + "/invite/")


@pytest.mark.parametrize("destination", ["https://team.example.org", "https://93.184.216.34:8443"])
def test_direct_address_invites_use_the_local_workspace_without_relay(home, monkeypatch, destination):
    from src.gateway.remote_access import RemoteAccessStore

    def unexpected(*args, **kwargs):
        raise AssertionError("Direct invitations should not start an official connection")

    monkeypatch.delenv("VORTOONE_PUBLIC_URL", raising=False)
    monkeypatch.setattr("src.gateway.official_relay.RelayHome._post", unexpected)
    monkeypatch.delenv("VORTOONE_PLATFORM_HOME_TOKEN", raising=False)
    monkeypatch.setattr("src.gateway.remote_access.detect_remote_tools", lambda **kw: {})
    monkeypatch.setattr("src.gateway.platform_client.ThinPlatformClient.heartbeat", unexpected)
    monkeypatch.setattr("src.gateway.platform_client.ThinPlatformClient.create_invite", unexpected)
    owner, route = home["owner"], home["base"] + "/invite-links"
    assert not owner.get("/api/app/auth-config").json()["hasPublicInviteOrigin"]
    saved = owner.put(home["base"] + "/remote-access", headers=ORIGIN,
                      json={"mode": "custom", "publicOrigin": destination, "startTunnel": False})
    assert saved.status_code == 200
    assert owner.get("/api/app/auth-config").json()["hasPublicInviteOrigin"]
    created = owner.post(route, json={})
    assert created.status_code == 200 and created.json()["url"].startswith(destination + "/invite/")
    listed = owner.get(route).json()["links"]
    assert listed[0]["url"] == created.json()["url"]
    assert _ask(home, _token(created.json())).json()["status"] == "pending"
    queue = home["base"] + "/join-requests"
    row, = owner.get(queue).json()["requests"]
    grant = owner.post(f"{queue}/{row['id']}/approve", json={}).json()
    assert grant["url"].startswith(destination + "/invite/")
    browser = _visitor(home)
    credentials = {"email": "li@example.com", "password": PASSWORD}
    token = _token(grant)
    signup = browser.post("/api/auth/sign-up/email", json={**credentials, "name": "Direct member"},
                          headers={"x-invitation-token": token})
    assert signup.status_code == 200
    assert browser.post(f"/api/app/invitations/{token}/accept", json={}).status_code == 200
    member = browser.get("/api/app/me").json()["user"]["id"]
    again = _visitor(home)
    assert again.post("/api/auth/sign-in/email", json=credentials).status_code == 200
    assert again.get("/api/app/me").json()["user"]["id"] == member
    RemoteAccessStore(home["root"]).save(mode="off")
    assert not owner.get("/api/app/auth-config").json()["hasPublicInviteOrigin"]
