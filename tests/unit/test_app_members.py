"""界面的 roles / members 接口：把写法对到成员登记处，规矩仍在登记处与内核。"""

import pytest
from fastapi.testclient import TestClient

from src.agents.principal import MEMBER, OWNER, Principal
from src.workflow.members.registry import MemberRegistry

TOKEN = "owner-token-for-test"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("VORTOCODE_API_TOKEN", "AUTODEV_API_TOKEN", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VORTOONE_API_TOKEN", TOKEN)
    from src.web.server import app
    client = TestClient(app)
    client.headers["Authorization"] = f"Bearer {TOKEN}"
    org = client.get("/api/app/me").json()["organizations"][0]["id"]
    return {"root": str(tmp_path), "client": client, "base": f"/api/app/organizations/{org}"}


def _join(root, name="小王", groups=()):
    registry = MemberRegistry(root)
    _, token = registry.invite(Principal(OWNER, "owner"), groups=groups)
    return registry.accept_invitation(token, name)


def _roles(home):
    return {role["id"]: role for role in home["client"].get(f"{home['base']}/roles").json()["roles"]}


def test_owner_sidebar_counts_current_members_but_not_pending_invites(home):
    root, client, base = home["root"], home["client"], home["base"]
    owner = Principal(OWNER, "owner")
    registry = MemberRegistry(root)
    registry.invite(owner, groups=[])
    assert client.get(f"{base}/overview").json()["people"] == 1
    joined = _join(root)
    assert client.get(f"{base}/overview").json()["people"] == 2
    registry.remove_member(owner, joined)
    assert client.get(f"{base}/overview").json()["people"] == 1


def test_a_new_space_lists_the_built_in_groups_in_order(home):
    body = home["client"].get(f"{home['base']}/roles").json()
    assert [(role["id"], role["kind"], role["position"]) for role in body["roles"]] == [
        ("admins", "custom", 0), ("everyone", "everyone", 1)]
    admins, everyone = body["roles"]
    assert admins["permissions"] == ["administrator", "control_computers"]
    assert (admins["actLevel"], admins["actLevelEditable"]) == ("execute", False)
    assert (everyone["actLevel"], everyone["actLevelEditable"]) == ("read", True)
    assert "talk_to_agents" in everyone["permissions"] and "own_browsers" in everyone["permissions"]
    assert everyone["people"] == 1 and not everyone["givable"]
    assert {area["id"] for area in body["areas"]} == {"chat", "agents", "tools", "knowledge", "org"}


def test_the_roles_page_learns_which_keys_are_not_enforced_yet(home):
    """ADR-039 决定 9：界面只承诺服务端兑现得了的，没接上的权限项由服务端点名。"""
    body = home["client"].get(f"{home['base']}/roles").json()
    assert "manage_billing" in body["notEnforced"] and "approve_actions" not in body["notEnforced"]
    assert body["partlyEnforced"] == ["approve_actions", "configure", "manage_channels", "manage_connectors",
                                      "manage_credentials", "manage_routines"]
    for enforced in ("review_memory", "invite_people", "view_usage", "view_audit"):     # 第 2 步第 2、3 批接上了
        assert enforced not in body["notEnforced"], enforced


def test_every_key_the_screen_offers_is_understood(home):
    from src.web import app_members
    offered = {key for area in app_members.AREAS for key in area["keys"]} | {"administrator"}
    created = home["client"].post(f"{home['base']}/roles", json={"name": "全开", "permissions": sorted(offered)})
    assert created.status_code == 200
    got = set(_roles(home)[created.json()["id"]]["permissions"])
    # 四个电脑键是一条阶梯，只留最高的一级
    assert got == offered - {"own_browsers", "own_computers", "control_browsers"}


def test_create_change_reorder_delete(home):
    client, base = home["client"], home["base"]
    made = client.post(f"{base}/roles", json={"name": "财务", "icon": "wallet", "color": "amber",
                                              "permissions": ["view_usage", "own_computers"]}).json()["id"]
    role = _roles(home)[made]
    assert (role["name"], role["icon"], role["color"], role["position"]) == ("财务", "wallet", "amber", 1)
    assert role["permissions"] == ["view_usage", "own_computers"]
    assert role["actLevel"] == "read"

    assert client.patch(f"{base}/roles/{made}", json={"name": "财务组", "permissions": ["view_audit"],
                                                      "hoist": True}).status_code == 204
    role = _roles(home)[made]
    assert (role["name"], role["permissions"], role["hoist"], role["icon"]) == ("财务组", ["view_audit"], True, "wallet")

    assert client.put(f"{base}/roles/order", json={"ids": [made, "admins", "everyone"]}).status_code == 204
    assert [role["id"] for role in client.get(f"{base}/roles").json()["roles"]] == [made, "admins", "everyone"]
    assert client.put(f"{base}/roles/order", json={"ids": ["everyone", made, "admins"]}).status_code == 403

    assert client.delete(f"{base}/roles/{made}").status_code == 204
    assert made not in _roles(home)


@pytest.mark.parametrize("legacy", [False, True])
def test_a_copy_takes_what_the_request_leaves_out(home, legacy):
    client, base = home["client"], home["base"]
    source = client.post(f"{base}/roles", json={"name": "财务", "color": "teal",
                                                "permissions": ["view_usage"], "actLevel": "none"}).json()["id"]
    if legacy:
        with MemberRegistry(home["root"])._change() as state:
            del state["groups"][source]["act"]
    copy = client.post(f"{base}/roles", json={"name": "财务二组", "copyFrom": source}).json()["id"]
    role = _roles(home)[copy]
    assert (role["permissions"], role["color"], role["actLevel"]) == (["view_usage"], "teal", "none")
    assert client.post(f"{base}/roles", json={"name": "x", "copyFrom": "g_missing"}).status_code == 404


def test_bad_requests_are_refused_not_half_applied(home):
    client, base = home["client"], home["base"]
    before = client.get(f"{base}/roles").json()
    for body in ({"name": ""}, {"name": "x", "permissions": ["fly"]}, {"name": "x", "permissions": "post"},
                 {"name": "x", "icon": "skull"}, {"name": "x", "mentionable": "yes"}):
        assert client.post(f"{base}/roles", json=body).status_code == 400
    assert client.patch(f"{base}/roles/everyone", json={"permissions": ["administrator"]}).status_code == 400
    assert client.patch(f"{base}/roles/admins", json={"permissions": []}).status_code == 400
    assert client.patch(f"{base}/roles/admins", json={"actLevel": "read"}).status_code == 400
    assert client.patch(f"{base}/roles/everyone", json={}).status_code == 400
    assert client.patch(f"{base}/roles/g_missing", json={"name": "x"}).status_code == 404
    assert client.delete(f"{base}/roles/everyone").status_code == 400
    assert client.put(f"{base}/roles/order", json={"ids": "admins"}).status_code == 400
    assert client.get(f"{base}/roles").json() == before


def test_permission_row_saves_only_that_row_and_drives_effective_member_permissions(home):
    client, base = home["client"], home["base"]
    permissions = ["post", "view_usage", "own_computers"]
    kept = client.post(f"{base}/roles", json={"name": "保留发言", "permissions": permissions,
                                             "actLevel": "write"}).json()["id"]
    cleared = client.post(f"{base}/roles", json={"name": "停止发言", "permissions": permissions}).json()["id"]
    separate_admin = client.post(f"{base}/roles", json={"name": "另一个管理员身份组",
                                 "permissions": ["administrator", "post"]}).json()["id"]
    registry = MemberRegistry(home["root"])
    kept_person = _join(home["root"], "保留成员", groups=[kept])
    cleared_person = _join(home["root"], "清除成员", groups=[cleared])
    before = _roles(home)

    response = client.put(f"{base}/permissions/post", json={
        "everyone": 0, "roles": [{"id": kept, "level": 1}]})
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    after = _roles(home)
    assert response.json() == client.get(f"{base}/roles").json()
    assert after[kept] == before[kept]
    assert after[cleared] == {**before[cleared], "permissions": ["view_usage", "own_computers"]}
    assert after["everyone"] == {**before["everyone"],
                                   "permissions": [key for key in before["everyone"]["permissions"] if key != "post"]}
    assert after["admins"] == before["admins"]
    assert after[separate_admin] == before[separate_admin]
    assert "chat.speak" in registry.standing(kept_person)["permissions"]
    assert "chat.speak" not in registry.standing(cleared_person)["permissions"]


def test_permission_row_shared_computer_ladder_keeps_other_fields(home):
    client, base = home["client"], home["base"]
    group = client.post(f"{base}/roles", json={"name": "配对成员", "permissions": ["post"],
                                              "actLevel": "none"}).json()["id"]
    member = _join(home["root"], groups=[group])
    before = _roles(home)
    response = client.put(f"{base}/permissions/computers", json={
        "everyone": 0, "roles": [{"id": group, "level": 3}]})
    assert response.status_code == 200, response.text
    after = _roles(home)
    assert after[group] == {**before[group], "permissions": ["post", "control_browsers"]}
    assert after["admins"] == before["admins"]
    assert "own_browsers" not in after["everyone"]["permissions"]
    assert MemberRegistry(home["root"]).standing(member)["computer"] == "all_browsers"


def test_permission_row_invalid_requests_preserve_every_role(home):
    client, base = home["client"], home["base"]
    created = client.post(f"{base}/roles", json={"name": "保留", "permissions": ["post"]}).json()["id"]
    before = _roles(home)

    def save(row, everyone, roles):
        return client.put(f"{base}/permissions/{row}", json={"everyone": everyone, "roles": roles})

    assert save("administrator", 0, []).status_code == 400
    assert save("undefined-row", 0, []).status_code == 400
    assert save("control_browsers", 0, []).status_code == 400
    assert save("post", 2, []).status_code == 400
    assert save("computers", 0, [{"id": created, "level": 5}]).status_code == 400
    assert save("post", 0, [{"id": created, "level": True}]).status_code == 422
    assert save("post", 0, [{"id": created, "level": 1}, {"id": created, "level": 0}]).status_code == 400
    assert save("post", 0, [{"id": created, "level": 0}, {"id": "g_removed", "level": 1}]).status_code == 404
    assert save("post", 0, [{"id": "admins", "level": 1}]).status_code == 400
    assert save("post", 0, [{"id": "everyone", "level": 1}]).status_code == 400
    assert _roles(home) == before


def test_changing_a_group_level_changes_members_effective_level(home):
    client, base = home["client"], home["base"]
    created = client.post(f"{base}/roles", json={"name": "编辑组", "actLevel": "write"})
    assert created.status_code == 200
    group = created.json()["id"]
    actor = Principal(MEMBER, _join(home["root"], groups=[group]))
    registry = MemberRegistry(home["root"])
    assert registry.act_level_on("editor", actor) == "write"

    assert client.patch(f"{base}/roles/{group}", json={"actLevel": "none"}).status_code == 204
    assert _roles(home)[group]["actLevel"] == "none"
    assert registry.act_level_on("editor", actor) == "read"  # 仍有「所有人」的级别
    assert client.patch(f"{base}/roles/everyone", json={"actLevel": "none"}).status_code == 204
    assert registry.act_level_on("editor", actor) == "none"


@pytest.mark.parametrize("value", [None, True, [], "admin"])
def test_invalid_action_level_does_not_change_roles(home, value):
    client, base = home["client"], home["base"]
    before = _roles(home)
    assert client.post(f"{base}/roles", json={"name": "试验组", "actLevel": value}).status_code == 400
    assert client.patch(f"{base}/roles/everyone", json={"actLevel": value}).status_code == 400
    assert _roles(home) == before


def test_members_list_and_their_groups(home):
    client, base = home["client"], home["base"]
    group = client.post(f"{base}/roles", json={"name": "财务"}).json()["id"]
    who = _join(home["root"])
    rows = client.get(f"{base}/members").json()["members"]
    assert [(row["role"], row["name"]) for row in rows] == [("owner", "我"), ("member", "小王")]
    assert rows[1]["userId"] == who and rows[1]["roleIds"] == []

    assert client.put(f"{base}/members/{who}/roles", json={"roleIds": [group]}).json() == {"roleIds": [group]}
    assert client.get(f"{base}/members").json()["members"][1]["roleIds"] == [group]
    assert _roles(home)[group]["people"] == 1 and _roles(home)["everyone"]["people"] == 2
    assert client.put(f"{base}/members/{who}/roles", json={"roleIds": ["g_missing"]}).status_code == 403
    assert client.put(f"{base}/members/m_missing/roles", json={"roleIds": []}).status_code == 404
    assert client.put(f"{base}/members/{who}/roles", json={}).status_code == 400

    assert client.delete(f"{base}/members/{who}").status_code == 204
    assert len(client.get(f"{base}/members").json()["members"]) == 1
    assert client.delete(f"{base}/members/{who}").status_code == 404


def test_writes_need_an_owner_token_on_the_service(home, monkeypatch):
    monkeypatch.delenv("VORTOONE_API_TOKEN")
    client, base = home["client"], home["base"]
    assert client.get(f"{base}/roles").status_code == 200
    assert not _roles(home)["everyone"]["actLevelEditable"]
    assert client.post(f"{base}/roles", json={"name": "财务"}).status_code == 403
    assert client.put(f"{base}/roles/order", json={"ids": ["admins", "everyone"]}).status_code == 403
    assert client.delete(f"{base}/members/m_x").status_code == 403
    assert not (MemberRegistry(home["root"]).directory / "space.json").exists()


def test_a_damaged_registry_is_reported_not_papered_over(home):
    registry = MemberRegistry(home["root"])
    _join(home["root"])
    (registry.directory / "space.json").write_text("{", encoding="utf-8")
    client, base = home["client"], home["base"]
    assert client.get(f"{base}/roles").status_code == 409
    assert client.get(f"{base}/members").status_code == 409
    assert client.post(f"{base}/roles", json={"name": "财务"}).status_code == 409
