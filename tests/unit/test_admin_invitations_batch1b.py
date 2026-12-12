"""ADR-039 第 2 步第 1 批（1b 邀请与加入申请）：管邀请链接、换邮箱邀请链接要「邀请成员」，处理加入申请要「管理成员」。

链接会交回给操作的人，所以另有一条：带了他授予不了的身份组的链接和邀请，他看不到、续不了、换不了。
"""
import pytest
from fastapi.testclient import TestClient

from tests.unit.test_member_login import ORIGIN, _group, _invite, _join, home  # noqa: F401  (home 是夹具)

ADMINS = "admins"


def _visitor(home):
    return TestClient(home["app"], headers=ORIGIN)


def _ask(home, link, email):
    token = link["url"].rsplit("/", 1)[1]
    answer = _visitor(home).post(f"/api/app/invitations/{token}/requests", json={"name": "来申请的", "email": email})
    assert answer.status_code == 200, answer.text


@pytest.fixture
def people(home):
    invite = _group(home, "招募", ["invite_people"])
    review = _group(home, "成员管理", ["manage_members", "invite_people"])
    only_members = _group(home, "只管成员", ["manage_members"])
    return {
        "owner": home["owner"],
        "admin": _join(home, "admin@example.test", "管理员", roleIds=[ADMINS]),
        "inviter": _join(home, "inviter@example.test", "招募的", roleIds=[invite]),
        "reviewer": _join(home, "reviewer@example.test", "管成员的", roleIds=[review]),
        "members_only": _join(home, "only@example.test", "只管成员的", roleIds=[only_members]),
        "plain": _join(home, "plain@example.test", "普通成员"),
    }


# ── 邀请链接：space.invite ──────────────────────────────────────────────────────

@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("inviter", True),
                                          ("reviewer", True), ("members_only", False), ("plain", False)])
def test_invite_links_follow_the_invite_permission(home, people, who, allowed):
    client, base = people[who], home["base"]
    made = client.post(f"{base}/invite-links", json={"maxUses": 5})
    assert made.status_code == (200 if allowed else 403), made.text
    listed = client.get(f"{base}/invite-links")
    assert listed.status_code == (200 if allowed else 403)
    if not allowed:
        return
    link = made.json()
    assert link["id"] in {row["id"] for row in listed.json()["links"]}
    assert client.patch(f"{base}/invite-links/{link['id']}", json={"maxUses": 10}).json()["maxUses"] == 10
    assert client.post(f"{base}/invite-links/{link['id']}/renew", json={}).status_code == 200
    assert client.delete(f"{base}/invite-links/{link['id']}").status_code == 204


def test_a_link_granting_a_group_above_you_is_neither_shown_nor_handed_back(home, people):
    owner, base = home["owner"], home["base"]
    admin_link = owner.post(f"{base}/invite-links", json={"roleIds": [ADMINS]}).json()
    inviter = people["inviter"]
    assert admin_link["id"] not in {row["id"] for row in inviter.get(f"{base}/invite-links").json()["links"]}
    for method, suffix, body in (("patch", "", {"maxUses": 5}), ("post", "/renew", {}), ("delete", "", None)):
        kwargs = {"json": body} if body is not None else {}
        answer = getattr(inviter, method)(f"{base}/invite-links/{admin_link['id']}{suffix}", **kwargs)
        assert answer.status_code == 404, (method, suffix, answer.text)
    assert inviter.post(f"{base}/invite-links", json={"roleIds": [ADMINS]}).status_code == 403
    # 授予「管理员」只有所有者能做：管理员自己也只能授予排在自己之后的身份组，所以同样看不到
    assert admin_link["id"] not in {row["id"] for row in people["admin"].get(f"{base}/invite-links").json()["links"]}
    assert admin_link["id"] in {row["id"] for row in owner.get(f"{base}/invite-links").json()["links"]}


def test_only_the_opener_or_a_members_manager_changes_someone_elses_link(home, people):
    base = home["base"]
    plain_link = home["owner"].post(f"{base}/invite-links", json={"maxUses": 5}).json()
    assert people["inviter"].patch(f"{base}/invite-links/{plain_link['id']}", json={"maxUses": 10}).status_code == 403
    assert people["inviter"].delete(f"{base}/invite-links/{plain_link['id']}").status_code == 403
    assert people["reviewer"].patch(f"{base}/invite-links/{plain_link['id']}",
                                    json={"maxUses": 10}).status_code == 200


# ── 加入申请：space.manage_members ──────────────────────────────────────────────

@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("reviewer", True),
                                          ("inviter", False), ("plain", False)])
def test_join_requests_follow_manage_members(home, people, who, allowed):
    client, base = people[who], home["base"]
    assert people["plain"].post(f"{base}/join-requests/suggest",
                                json={"email": f"friend-{who}@example.test"}).status_code == 200
    assert people["plain"].post(f"{base}/join-requests/suggest",
                                json={"email": f"other-{who}@example.test"}).status_code == 200
    link = home["owner"].post(f"{base}/invite-links", json={}).json()
    _ask(home, link, f"asker-{who}@example.test")

    listed = client.get(f"{base}/join-requests")
    assert listed.status_code == (200 if allowed else 403), listed.text
    if not allowed:
        rows = home["owner"].get(f"{base}/join-requests").json()["requests"]
        for row in rows:
            assert client.post(f"{base}/join-requests/{row['id']}/approve", json={}).status_code == 403
            assert client.post(f"{base}/join-requests/{row['id']}/deny", json={}).status_code == 403
        return
    rows = {row["email"]: row for row in listed.json()["requests"]}
    suggested = rows[f"friend-{who}@example.test"]
    assert suggested["suggestedBy"] == "普通成员"
    approved = client.post(f"{base}/join-requests/{suggested['id']}/approve", json={})
    assert approved.status_code == 200 and approved.json()["outcome"] == "invited", approved.text
    assert client.post(f"{base}/join-requests/{rows[f'other-{who}@example.test']['id']}/deny",
                       json={}).status_code == 204
    asked = client.post(f"{base}/join-requests/{rows[f'asker-{who}@example.test']['id']}/approve", json={})
    assert asked.status_code == 200, asked.text


def test_a_manager_without_invite_cannot_approve_but_can_deny(home, people):
    """批准就是发邀请：只管成员、没有「邀请」的人批不了，拒绝可以。"""
    base, client = home["base"], people["members_only"]
    for email in ("a@example.test", "b@example.test"):
        assert people["plain"].post(f"{base}/join-requests/suggest", json={"email": email}).status_code == 200
    rows = {row["email"]: row for row in client.get(f"{base}/join-requests").json()["requests"]}
    assert client.post(f"{base}/join-requests/{rows['a@example.test']['id']}/approve", json={}).status_code == 403
    assert client.post(f"{base}/join-requests/{rows['b@example.test']['id']}/deny", json={}).status_code == 204


def test_requests_through_a_link_above_you_stay_with_whoever_can_issue_it(home, people):
    base = home["base"]
    admin_link = home["owner"].post(f"{base}/invite-links", json={"roleIds": [ADMINS]}).json()
    _ask(home, admin_link, "wants-admin@example.test")
    reviewer = people["reviewer"]
    assert "wants-admin@example.test" not in {row["email"] for row in
                                              reviewer.get(f"{base}/join-requests").json()["requests"]}
    request_id = next(row["id"] for row in home["owner"].get(f"{base}/join-requests").json()["requests"]
                      if row["email"] == "wants-admin@example.test")
    assert reviewer.post(f"{base}/join-requests/{request_id}/approve", json={}).status_code == 403
    assert reviewer.post(f"{base}/join-requests/{request_id}/deny", json={}).status_code == 403


def test_my_own_suggestions_stay_mine_even_for_a_manager(home, people):
    base = home["base"]
    assert people["plain"].post(f"{base}/join-requests/suggest", json={"email": "x@example.test"}).status_code == 200
    assert people["reviewer"].get(f"{base}/join-requests/mine").json()["suggestions"] == []
    assert home["owner"].get(f"{base}/join-requests/mine").status_code == 403


def test_member_writes_here_still_need_our_own_page(home, people):
    evil = {"Origin": "https://evil.example"}
    assert people["admin"].post(f"{home['base']}/invite-links", json={}, headers=evil).status_code == 403


def test_none_of_these_routes_reach_the_phone_bridge():
    """ADR-039 P4：手机上的管理员先只读。"""
    from src.web.mobile_v2_bridge import _allowed_path
    org = "/api/app/organizations/o"
    for path in (f"{org}/invite-links", f"{org}/invite-links/l", f"{org}/invite-links/l/renew",
                 f"{org}/invitations/i/resend", f"{org}/join-requests", f"{org}/join-requests/r/approve",
                 f"{org}/join-requests/r/deny"):
        assert not _allowed_path(path), path
