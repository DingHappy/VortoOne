"""ADR-039 第 2 步第 1 批（成员与身份组）：管理接口按权限项放行，不再只认所有者。

每个接口都用四种人打一遍：所有者、「管理员」身份组的成员、持有对应权限项的成员、不持有的成员。
放行之后谁能动哪个身份组、哪位成员，仍由登记处按身份组先后核对；移除成员要 15 分钟内用密码登录过。
"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from src.workflow.members import accounts as accounts_module
from tests.unit.test_member_login import ORIGIN, PASSWORD, _group, _join, home  # noqa: F401  (home 是夹具)

ADMINS = "admins"


def _id(client):
    return client.get("/api/app/me").json()["user"]["id"]


def _signed_in_again(client, email):
    """敏感操作前凭密码重新登录（注册时的会话不算「刚用密码登录」，和改登录邮箱同一条规矩）。"""
    answer = client.post("/api/auth/sign-in/email", json={"email": email, "password": PASSWORD})
    assert answer.status_code == 200, answer.text


EMAILS = {"admin": "admin@example.test", "posts": "posts@example.test", "members": "members@example.test",
          "plain": "plain@example.test"}


def _roles(home):
    return {row["id"]: row for row in home["owner"].get(f"{home['base']}/roles").json()["roles"]}


@pytest.fixture
def people(home):
    """四种人，外加一个排在最后、谁都管得了的目标成员。持权限项的人各自的身份组都排在目标之前。"""
    posts = _group(home, "身份组管理", ["manage_roles"])
    members = _group(home, "成员管理", ["manage_members"])
    return {
        "owner": home["owner"],
        "admin": _join(home, "admin@example.test", "管理员", roleIds=[ADMINS]),
        "posts": _join(home, "posts@example.test", "管身份组的", roleIds=[posts]),
        "members": _join(home, "members@example.test", "管成员的", roleIds=[members]),
        "plain": _join(home, "plain@example.test", "普通成员"),
        "target": _join(home, "target@example.test", "目标"),
    }


# ── 身份组：space.manage_posts（界面键 manage_roles） ──────────────────────────────

@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("posts", True),
                                          ("members", False), ("plain", False)])
def test_identity_groups_follow_manage_posts(home, people, who, allowed):
    client, base = people[who], home["base"]
    created = client.post(f"{base}/roles", json={"name": f"{who} 建的", "permissions": []})
    assert created.status_code == (200 if allowed else 403), created.text

    low = _group(home, f"给 {who} 改的", [])
    renamed = client.patch(f"{base}/roles/{low}", json={"name": "改过名"})
    assert renamed.status_code == (204 if allowed else 403), renamed.text
    assert (_roles(home)[low]["name"] == "改过名") is allowed

    # 一行是整行设定：没列出的身份组都会被拿掉这一项，所以把已经有的照旧列上，再加上 low。
    # 只能批量给自己有的权限项：持「管理身份组」的人给的就是这一项。
    holders = [{"id": key, "level": 1} for key, row in _roles(home).items()
               if key not in (ADMINS, "everyone") and "manage_roles" in row["permissions"]]
    row = client.put(f"{base}/permissions/manage_roles",
                     json={"everyone": 0, "roles": [*holders, {"id": low, "level": 1}]})
    assert row.status_code == (200 if allowed else 403), row.text
    assert row.headers["cache-control"] == "no-store"

    order = list(_roles(home))
    a, b = order.index(low), order.index("everyone") - 1
    if a != b:
        order[a], order[b] = order[b], order[a]
        moved = client.put(f"{base}/roles/order", json={"ids": order})
        assert moved.status_code == (204 if allowed else 403), moved.text

    removed = client.delete(f"{base}/roles/{low}")
    assert removed.status_code == (204 if allowed else 403), removed.text
    assert (low not in _roles(home)) is allowed


@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("posts", True),
                                          ("members", False), ("plain", False)])
def test_the_team_permissions_matrix_follows_manage_posts(home, people, who, allowed):
    answer = people[who].get(f"{home['base']}/team/permissions-matrix")
    assert answer.status_code == (200 if allowed else 403), answer.text


def test_a_posts_manager_cannot_touch_groups_above_them_or_give_what_they_lack(home, people):
    client, base = people["posts"], home["base"]
    assert client.patch(f"{base}/roles/{ADMINS}", json={"name": "夺权"}).status_code == 403
    # 自己没有「邀请」，就不能把它批量给别的身份组
    low = _group(home, "下面的", [])
    row = client.put(f"{base}/permissions/view_audit", json={"everyone": 0, "roles": [{"id": low, "level": 1}]})
    assert row.status_code == 403
    assert "view_audit" not in _roles(home)[low]["permissions"]
    # 自建的身份组不能带上自己没有的权限项
    assert client.post(f"{base}/roles", json={"name": "我想当管理员", "permissions": ["administrator"]}).status_code == 403


def test_a_batch_row_change_leaves_groups_above_the_actor_alone(home, people):
    """批量改一行时，排在自己之前、这次没动的身份组不挡路。"""
    low = _group(home, "下面的", [])
    answer = people["posts"].put(f"{home['base']}/permissions/view_usage",
                                 json={"everyone": 0, "roles": [{"id": low, "level": 0}]})
    assert answer.status_code == 200, answer.text


# ── 成员：space.manage_members ──────────────────────────────────────────────────

@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("members", True),
                                          ("posts", False), ("plain", False)])
def test_member_management_follows_manage_members(home, people, who, allowed):
    client, base = people[who], home["base"]
    target = _id(people["target"])
    low = _group(home, f"给 {who} 授的", [])

    preview = client.post(f"{base}/roles/{low}/members/preview", json={"userIds": [target]})
    assert preview.status_code == (200 if allowed else 403), preview.text
    granted = client.put(f"{base}/members/{target}/roles", json={"roleIds": [low]})
    assert granted.status_code == (200 if allowed else 403), granted.text

    phones = client.get(f"{base}/members/{target}/phones")
    assert phones.status_code == (200 if allowed else 403), phones.text

    removal = client.get(f"{base}/members/{target}/removal")
    assert removal.status_code == (200 if allowed else 403), removal.text
    assert removal.headers["cache-control"] == "no-store"

    if who in EMAILS:
        _signed_in_again(client, EMAILS[who])
    gone = client.delete(f"{base}/members/{target}")
    assert gone.status_code == (204 if allowed else 403), gone.text
    still_there = people["target"].get("/api/app/me").status_code == 200
    assert still_there is not allowed


def test_a_members_manager_cannot_manage_someone_ranked_above_them(home, people):
    client, base = people["members"], home["base"]
    admin = _id(people["admin"])
    _signed_in_again(client, EMAILS["members"])
    assert client.get(f"{base}/members/{admin}/removal").status_code == 403
    assert client.get(f"{base}/members/{admin}/phones").status_code == 403
    assert client.delete(f"{base}/members/{admin}").status_code == 403
    assert client.put(f"{base}/members/{admin}/roles", json={"roleIds": []}).status_code == 403
    assert people["admin"].get("/api/app/me").status_code == 200
    # 也不能把自己没资格给的身份组（管理员）授给别人
    assert client.put(f"{base}/members/{_id(people['target'])}/roles",
                      json={"roleIds": [ADMINS]}).status_code == 403


def test_removing_a_member_needs_a_password_sign_in_within_15_minutes(home, people, monkeypatch):
    base, target = home["base"], _id(people["target"])
    later = accounts_module._now() + timedelta(minutes=16)
    monkeypatch.setattr(accounts_module, "_now", lambda: later)
    stale = people["admin"].delete(f"{base}/members/{target}")
    assert stale.status_code == 403
    assert stale.json()["error"]["code"] == "reauth.sign_in"
    assert people["admin"].get(f"{base}/members/{target}/removal").status_code == 200   # 只读的预览不用重新登录

    _signed_in_again(people["admin"], EMAILS["admin"])
    assert people["admin"].delete(f"{base}/members/{target}").status_code == 204
    # 所有者走主人令牌，不受这条约束
    other = _id(_join(home, "other@example.test", "另一个"))
    assert home["owner"].delete(f"{base}/members/{other}").status_code == 204


def test_member_writes_here_still_need_our_own_page(home, people):
    target = _id(people["target"])
    _signed_in_again(people["admin"], EMAILS["admin"])
    evil = {"Origin": "https://evil.example"}
    assert people["admin"].delete(f"{home['base']}/members/{target}", headers=evil).status_code == 403
    assert people["admin"].post(f"{home['base']}/roles", json={"name": "x", "permissions": []},
                                headers=evil).status_code == 403
    assert people["target"].get("/api/app/me").status_code == 200


def test_owner_cookie_without_our_own_page_is_still_refused(home, people):
    """所有者的证明强度不变：登录 Cookie 要同源。"""
    owner = TestClient(home["app"])
    assert owner.post("/api/auth/login", json={"token": "owner-token-for-test"}, headers=ORIGIN).status_code == 200
    target = _id(people["target"])
    elsewhere = {"Origin": "https://other.example.test"}
    assert owner.get(f"{home['base']}/members/{target}/removal", headers=elsewhere).status_code == 403
    assert owner.get(f"{home['base']}/members/{target}/phones", headers=elsewhere).status_code == 403
    assert owner.get(f"{home['base']}/members/{target}/removal", headers=ORIGIN).status_code == 200


def test_none_of_these_routes_reach_the_phone_bridge():
    """ADR-039 P4：手机上的管理员先只读；这一批的接口都不在手机桥的白名单里。"""
    from src.web.mobile_v2_bridge import _allowed_path
    org = "/api/app/organizations/o"
    for path in (f"{org}/roles", f"{org}/roles/r", f"{org}/roles/order", f"{org}/permissions/x",
                 f"{org}/roles/r/members/preview", f"{org}/members/m/roles", f"{org}/members/m/removal",
                 f"{org}/members/m", f"{org}/members/m/phones", f"{org}/members/m/phones/d",
                 f"{org}/team/permissions-matrix"):
        assert not _allowed_path(path), path
