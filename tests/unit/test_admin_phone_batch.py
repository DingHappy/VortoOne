"""ADR-039 第 4 步：手机上按权限项只读用量与团队审计。

经 Mobile Gateway v2 → 回环内部桥 → 主服务，主服务照样按权限项判断。手机上只读：
网关只开 GET；桥对这几条路径只认 GET；主服务的 ``_member_may`` 经桥来的只认这两项的读请求。
所有者在手机上也只看团队审计（工具调用、确认门的决定只在电脑上看）。
"""
import pytest
from fastapi.testclient import TestClient

from src.gateway.audit import record_tool_audit
from src.web.mobile_v2_bridge import _allowed_path
from src.workflow.members.owner_account import OwnerAccount
from tests.unit.test_member_login import ORIGIN, PASSWORD, _group, _join, home  # noqa: F401  (home 是夹具)

OWNER_EMAIL = "boss@example.test"
SECRET_PATH = "/Users/owner/private/diary.md"


@pytest.fixture
def phones(home):
    account = OwnerAccount(home["root"])
    token, _ = account.claim_link()
    account.claim(token, "老板", OWNER_EMAIL, PASSWORD)
    usage = _group(home, "看用量", ["view_usage"])
    audit = _group(home, "看审计", ["view_audit"])
    _join(home, "admin@example.test", "管理员", roleIds=["admins"])
    _join(home, "usage@example.test", "看用量的", roleIds=[usage])
    _join(home, "audit@example.test", "看审计的", roleIds=[audit])
    _join(home, "plain@example.test", "普通成员")
    client = TestClient(home["app"])
    found = {"client": client}
    for who, email in (("owner", OWNER_EMAIL), ("admin", "admin@example.test"), ("usage", "usage@example.test"),
                       ("audit", "audit@example.test"), ("plain", "plain@example.test")):
        answer = client.post("/api/mobile/v2/session/email",
                             json={"email": email, "password": PASSWORD, "deviceName": "iPhone"})
        assert answer.status_code == 200, answer.text
        found[who] = {"Authorization": f"Bearer {answer.json()['token']}"}
    return found


@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("usage", True), ("audit", False),
                                          ("plain", False)])
def test_usage_on_the_phone_follows_view_usage(phones, who, allowed):
    for part in ("report", "people", "limits"):
        answer = phones["client"].get("/api/mobile/v2/usage", params={"view": part}, headers=phones[who])
        assert answer.status_code == (200 if allowed else 403), (part, answer.text)


@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("audit", True), ("usage", False),
                                          ("plain", False)])
def test_the_team_audit_on_the_phone_follows_view_audit(phones, who, allowed):
    answer = phones["client"].get("/api/mobile/v2/audit", headers=phones[who])
    assert answer.status_code == (200 if allowed else 403), answer.text


def test_a_plain_member_sees_only_their_own_usage_on_the_phone(phones, home):
    me = phones["client"].get("/api/mobile/v2/bootstrap", headers=phones["plain"]).json()["me"]["id"]
    owner_id = home["owner"].get("/api/app/me").json()["user"]["id"]
    person = "/api/mobile/v2/usage/person"
    assert phones["client"].get(person, params={"userId": me}, headers=phones["plain"]).status_code == 200
    assert phones["client"].get(person, params={"userId": owner_id}, headers=phones["plain"]).status_code in (403, 404)


def test_even_the_owner_sees_only_the_team_audit_on_the_phone(phones, home):
    record_tool_audit(home["root"], session="staff:helper", mode="build", name="read_file",
                      args={"path": SECRET_PATH}, result="...")
    assert home["owner"].post(f"{home['base']}/roles", json={"name": "值班"}, headers=ORIGIN).status_code == 200
    desktop = home["owner"].get(f"{home['base']}/audit").json()["rows"]
    assert any(r["action"] == "tool.call" for r in desktop)
    answer = phones["client"].get("/api/mobile/v2/audit", headers=phones["owner"])
    assert answer.status_code == 200 and SECRET_PATH not in answer.text
    rows = answer.json()["rows"]
    assert any(r["action"] == "role.created" for r in rows) and all(r["action"] != "tool.call" for r in rows)


def test_writes_do_not_go_through_the_phone(phones):
    client = phones["client"]
    for who in ("owner", "admin"):
        assert client.put("/api/mobile/v2/usage", headers=phones[who], json={}).status_code in (401, 405)
        assert client.post("/api/mobile/v2/audit", headers=phones[who], json={}).status_code in (401, 405)
    org = "/api/app/organizations/home-1"
    for path in (f"{org}/usage/limits", f"{org}/usage/people/m_aaaaaaaaaaaa", f"{org}/audit"):
        assert _allowed_path(path, "GET") and not _allowed_path(path, "PUT") and not _allowed_path(path, "POST")
    assert not _allowed_path(f"{org}/usage/people/m_aaaaaaaaaaaa/raise", "GET")


def test_from_the_phone_only_reading_usage_and_audit_counts(home, monkeypatch):
    """主服务这一道：经手机桥来的，持有权限项也只认这两项的读请求（桥与网关之外的第二道）。"""
    from types import SimpleNamespace

    from src.web.routers.app_api import _common
    admin = _join(home, "admin@example.test", "管理员", roleIds=["admins"])
    who = SimpleNamespace(is_owner=False, is_member=True, id=admin.get("/api/app/me").json()["user"]["id"])
    root = home["root"]
    read, write = SimpleNamespace(method="GET"), SimpleNamespace(method="PUT")
    monkeypatch.setattr(_common, "_via_bridge", lambda request: False)
    assert _common._member_may(write, root, who, "space.view_usage")             # 电脑上照常
    assert _common._member_may(read, root, who, "roles.manage_all")
    monkeypatch.setattr(_common, "_via_bridge", lambda request: True)
    for item in ("space.view_usage", "space.view_audit"):
        assert _common._member_may(read, root, who, item)
        assert not _common._member_may(write, root, who, item)
    for item in ("roles.manage_all", "space.manage_members", "space.edit_settings", "roles.approve"):
        assert not _common._member_may(read, root, who, item)
