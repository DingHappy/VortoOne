"""等别的能力的几组如实回答（2026-11-24）：密钥申请、保险库连接、agent 的浏览器和电脑。
没有的回真实的空，做不了的 409，不存在的记录 404；不收下用不了的东西。
GitHub App 与服务级 webhook 的如实回答已于 2026-12-05 随 Desktop 入口一起删除。"""
from fastapi.testclient import TestClient

from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401 - pytest fixture


def _calls(home):
    base, agent = home["base"], home["agent"]["id"]
    a = f"{base}/agents/{agent}"
    return [
        ("GET", f"{base}/secret-requests/r1", None, 404, "secret.not_found"),
        ("POST", f"{base}/secret-requests/r1/deliver", {"box": "x"}, 404, "secret.not_found"),
        ("POST", f"{base}/secret-requests/r1/decline", {}, 404, "secret.not_found"),
        ("POST", f"{base}/secret-requests/r1/vault", {}, 404, "secret.not_found"),
        ("GET", f"{a}/secrets", None, 200, {"secrets": []}),
        ("DELETE", f"{a}/secrets/API_KEY", None, 404, "secret.not_found"),
        ("POST", f"{base}/vault/connections", {"provider": "1password"}, 409, "vault.connections_unavailable"),
        ("PATCH", f"{base}/vault/connections/c1", {}, 404, "not_found"),
        ("POST", f"{base}/vault/connections/c1/sync", {}, 404, "not_found"),
        ("DELETE", f"{base}/vault/connections/c1", None, 404, "not_found"),
        ("PUT", f"{a}/browser", {"allowedDomains": ["example.com"]}, 409, "computer.unavailable"),
        ("POST", f"{a}/browser/open", {"url": "https://example.com"}, 409, "computer.unavailable"),
        ("POST", f"{a}/browser/stop", {}, 409, "computer.unavailable"),
        ("POST", f"{a}/browser/restart", {}, 409, "computer.unavailable"),
        ("POST", f"{a}/browser-profile/request", {}, 409, "computer.unavailable"),
        ("PUT", f"{a}/computer/target", {"machineId": "m"}, 409, "computer.unavailable"),
        ("PUT", f"{a}/browser-profile", {"profileId": "p"}, 404, "not_found"),
        ("GET", f"{a}/browser/control", None, 200, {"canControl": False}),
        ("GET", f"{a}/desktop/control", None, 200, {"canControl": False}),
        ("GET", f"{a}/desktop/picture", None, 404, "desktop.no_machine"),
    ]


def _check(answer, status, expected):
    assert answer.status_code == status, answer.text
    if isinstance(expected, str):
        assert answer.json()["error"]["code"] == expected
    elif expected is not None:
        assert answer.json() == expected


def test_the_owner_gets_honest_answers(home):
    owner = home["owner"]
    for method, path, body, status, expected in _calls(home):
        answer = owner.request(method, path, json=body, headers=ORIGIN)
        _check(answer, status, expected)
    assert owner.get(f"{home['base']}/agents/{home['agent']['id']}/screen/control", headers=ORIGIN).status_code == 422


def test_unknown_agents_and_missing_proof(home):
    owner, base = home["owner"], home["base"]
    for path in ("secrets", "browser/control", "desktop/picture"):
        assert owner.get(f"{base}/agents/nobody/{path}", headers=ORIGIN).status_code == 404, path
    browser = TestClient(home["app"])
    from tests.unit.test_member_agents import TOKEN
    assert browser.post("/api/auth/login", json={"token": TOKEN}).status_code == 200
    elsewhere = {"Origin": "https://evil.example"}
    answer = browser.post(f"{base}/vault/connections", json={}, headers=elsewhere)
    assert (answer.status_code, answer.json()["error"]["code"]) == (403, "owner_proof_required")   # 改要所有者证明
    assert browser.get(f"{base}/agents/{home['agent']['id']}/secrets", headers=elsewhere).status_code == 200


def test_members_get_the_same_honest_answers_where_they_may_ask(home):
    member, base, agent = _join(home), home["base"], home["agent"]["id"]
    assert member.get(f"{base}/agents/{agent}/browser/control").json() == {"canControl": False}
    assert member.get(f"{base}/secret-requests/r1").json()["error"]["code"] == "secret.not_found"
    assert member.post(f"{base}/vault/connections", json={}).json()["error"]["code"] == "vault.connections_unavailable"
    assert member.post(f"{base}/agents/{agent}/browser/stop", json={}).json()["error"]["code"] == "computer.unavailable"
    assert member.get(f"{base}/agents/{agent}/secrets").status_code == 403                    # 只给所有者


def test_asking_the_owner_for_a_webhook_is_refused_honestly(home):
    member = _join(home)
    refused = member.post(f"{home['base']}/admin-asks", json={"what": "webhook", "provider": "github"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "webhooks.unavailable")
    assert member.post(f"{home['base']}/admin-asks", json={"what": "webhook", "provider": "gitlab"}).status_code == 422
