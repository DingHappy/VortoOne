"""ADR-039 第 2 步第 3 批（审计，决定 7）：管理动作记成「团队审计」，持有「看审计」的成员看得到。

工具调用和确认门的决定是「所有者个人」那部分：参数里有主人对话里的路径和命令，台账也分不出哪些发生在团队频道里，
所以只给所有者看。管理动作只记元数据（谁、凭哪个权限项、做了什么、对哪个对象），不记请求正文。
"""
import json

import pytest

from src.gateway.audit import audit_snapshot, record_decision_audit, record_tool_audit
from tests.unit.test_member_login import ORIGIN, _group, _join, home  # noqa: F401  (home 是夹具)

ADMINS = "admins"
SECRET_PATH = "/Users/owner/private/diary.md"


@pytest.fixture
def people(home):
    viewer = _group(home, "审计", ["view_audit"])
    return {
        "owner": home["owner"],
        "admin": _join(home, "admin@example.test", "管理员", roleIds=[ADMINS]),
        "viewer": _join(home, "viewer@example.test", "看审计的", roleIds=[viewer]),
        "plain": _join(home, "plain@example.test", "普通成员"),
    }


def _id(client):
    return client.get("/api/app/me").json()["user"]["id"]


def _rows(client, home, **query):
    answer = client.get(f"{home['base']}/audit", params=query)
    assert answer.status_code == 200, answer.text
    return answer.json()["rows"]


@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("viewer", True), ("plain", False)])
def test_the_audit_page_follows_view_audit(home, people, who, allowed):
    assert people[who].get(f"{home['base']}/audit").status_code == (200 if allowed else 403)


def test_an_admins_change_lands_in_the_team_audit(home, people):
    made = people["admin"].post(f"{home['base']}/roles", json={"name": "值班", "permissions": ["invite_people"]})
    assert made.status_code == 200, made.text
    admin = _id(people["admin"])
    for reader in ("owner", "viewer"):
        [row] = [r for r in _rows(people[reader], home) if r["action"] == "role.created" and r["actor"]["id"] == admin]
        assert row["actor"] == {"type": "person", "id": admin, "name": "管理员"}
        assert row["details"]["item"] == "space.manage_posts"
        assert row["outcome"] == "done"


def test_the_owners_own_admin_changes_are_there_too(home, people):
    plain = _id(people["plain"])
    group = _group(home, "临时", ["view_usage"])
    assert home["owner"].put(f"{home['base']}/members/{plain}/roles", json={"roleIds": [group]},
                             headers=ORIGIN).status_code == 200
    owner = _id(home["owner"])
    rows = _rows(people["viewer"], home)
    assert any(r["action"] == "member.role_changed" and r["actor"]["id"] == owner and r["target"]["id"] == plain
               for r in rows)


def test_a_refused_attempt_is_not_recorded(home, people):
    before = len(audit_snapshot(home["root"], 500)["entries"])
    assert people["plain"].post(f"{home['base']}/roles", json={"name": "偷偷建的"}).status_code == 403
    assert len(audit_snapshot(home["root"], 500)["entries"]) == before


def test_the_request_body_stays_out_of_the_ledger(home, people):
    answer = people["admin"].post(f"{home['base']}/invitations", json={"email": "secret-guest@example.test"})
    assert answer.status_code == 200, answer.text
    ledger = json.dumps(audit_snapshot(home["root"], 500)["entries"], ensure_ascii=False)
    assert "secret-guest@example.test" not in ledger
    assert answer.json()["url"].rsplit("/", 1)[1] not in ledger      # 邀请链接也不进台账
    assert any(r["action"] == "invitation.sent" and r["details"]["item"] == "space.invite"
               for r in _rows(home["owner"], home))


@pytest.mark.parametrize("who", ["admin", "viewer"])
def test_the_owners_personal_part_stays_the_owners(home, people, who):
    record_tool_audit(home["root"], session="staff:helper", mode="build", name="read_file",
                      args={"path": SECRET_PATH}, result="...")
    record_decision_audit(home["root"], session="owner-chat", mode="build", operation=f"cat {SECRET_PATH}",
                          decision=True, tainted=False)
    owners = _rows(home["owner"], home)
    assert any(r["action"] == "tool.call" for r in owners)
    assert any(r["action"].startswith("approval.") for r in owners)

    answer = people[who].get(f"{home['base']}/audit")
    assert SECRET_PATH not in answer.text
    rows = answer.json()["rows"]
    assert rows and all(r["action"] != "tool.call" and not r["action"].startswith("approval.") for r in rows)


def test_paging_and_filters_still_work_on_the_team_part(home, people):
    for name in ("一", "二", "三"):
        assert people["admin"].post(f"{home['base']}/roles", json={"name": name}).status_code == 200
    first = people["viewer"].get(f"{home['base']}/audit", params={"limit": 2}).json()
    assert len(first["rows"]) == 2 and first["next"]
    people_view = _rows(people["viewer"], home, actorType="person", kind="change")
    assert people_view and all(r["actor"]["type"] == "person" for r in people_view)
    assert _rows(people["viewer"], home, kind="tool") == []


def test_view_audit_no_longer_shows_as_not_in_effect(home, people):
    from src.web import app_members
    assert "space.view_audit" not in app_members.NOT_ENFORCED
    assert "space.view_audit" not in app_members.PARTLY_ENFORCED


def test_the_audit_is_not_on_the_phone_bridge_yet(home):
    """ADR-039 第 4 步再把团队审计放上手机（只读）。"""
    from src.web.mobile_v2_bridge import _allowed_path
    assert not _allowed_path("/api/app/organizations/o/audit")


# 第 2 步第 1 批放给管理员的写操作，每一条成功时都要记进团队审计（决定 7）。
ADMIN_WRITES = {
    ("PATCH", "/settings"), ("PATCH", ""), ("PUT", "/logo"), ("DELETE", "/logo"),
    ("POST", "/roles"), ("PUT", "/permissions/{row}"), ("PUT", "/roles/order"), ("PATCH", "/roles/{role_id}"),
    ("DELETE", "/roles/{role_id}"),
    ("PUT", "/members/{user_id}/roles"), ("DELETE", "/members/{user_id}"),
    ("DELETE", "/members/{user_id}/phones/{device_id}"), ("POST", "/members/{user_id}/password-link"),
    ("POST", "/invitations"), ("POST", "/invitations/batch"), ("DELETE", "/invitations/{invitation_id}"),
    ("PATCH", "/invitations/{invitation_id}"), ("POST", "/invitations/{invitation_id}/resend"),
    ("POST", "/join-requests/{suggestion_id}/approve"), ("POST", "/join-requests/{suggestion_id}/deny"),
    ("POST", "/invite-links"), ("PATCH", "/invite-links/{link_id}"), ("DELETE", "/invite-links/{link_id}"),
    ("POST", "/invite-links/{link_id}/renew"),
}


def test_every_admin_write_from_batch_one_is_audited():
    """第 1 批的接口都在空间设置与成员的路由器里；记账本身由上面几条用例经真实应用验过。"""
    from src.web.routers.app_api import workspace
    org = "/api/app/organizations/{org_id}"
    audited = set()
    for route in workspace.router.routes:
        if getattr(route, "admin_item", None):
            assert route.path.startswith(org), route.path
            audited |= {(method, route.path[len(org):]) for method in route.methods}
    assert audited == ADMIN_WRITES
