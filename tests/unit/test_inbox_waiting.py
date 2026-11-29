"""收件箱的「等你处理」（ADR-032 第 2 步）：与审批页同一份现算，一条不少、不过时，也不把别人的批给他看。"""
from tests.unit.test_approval_cover import _cover, _ids, covered  # noqa: F401 - pytest fixture
from tests.unit.test_member_agents import home  # noqa: F401 - pytest fixture


def _waiting(client, home):
    response = client.get(f"{home['base']}/notifications", params={"filter": "waiting"})
    assert response.status_code == 200, response.text
    return response.json()


def _approval_ids(page):
    return [item["source"]["approvalId"] for item in page["items"]]


def test_owner_waiting_matches_the_approvals_page_exactly(covered):
    owner = covered["owner"]
    page = _waiting(owner, covered)
    assert sorted(_approval_ids(page)) == sorted(_ids(owner, covered))
    assert page["counts"]["waiting"] == len(_ids(owner, covered)) == 6
    item = page["items"][0]
    assert item["kind"] == "approval" and item["waiting"] is True and item["latest"]["title"]
    # 「未读」不把等你处理的再算一遍；角标里单独给 waiting
    assert page["counts"]["unread"] == 0
    assert owner.get(f"{covered['base']}/notifications/count").json() == {"unread": 0, "waiting": 6}
    assert owner.get("/api/app/me/unread").json()["organizations"][0]["waiting"] == 6


def test_decided_approvals_leave_the_list(covered):
    owner, bridge = covered["owner"], covered["bridge"]
    bridge.decided.append(("c-read", True, False, False))
    assert "c-read" not in _approval_ids(_waiting(owner, covered))
    assert _waiting(owner, covered)["counts"]["waiting"] == 5


def test_waiting_items_are_decided_in_approvals_not_marked_done(covered):
    owner, base = covered["owner"], covered["base"]
    item = _waiting(owner, covered)["items"][0]
    inbox = f"{base}/notifications/{item['id']}"
    assert owner.post(f"{inbox}/read", json={"read": False}).json()["waiting"] is True
    assert owner.post(f"{inbox}/done", json={"done": True}).status_code == 400
    assert owner.post(f"{inbox}/snooze", json={"until": None}).status_code == 400
    assert owner.post(f"{base}/notifications/done-all", json={}).json() == {"ids": []}
    assert _waiting(owner, covered)["counts"]["waiting"] == 6


def test_members_wait_only_on_what_they_cover(covered):
    member = covered["member"]
    assert _waiting(member, covered)["items"] == []          # 没被托付：没有等他批的
    assert _cover(covered).status_code == 200
    page = _waiting(member, covered)
    assert _approval_ids(page) == _ids(member, covered) == ["c-read"]
    assert member.get(f"{covered['base']}/notifications/count").json()["waiting"] == 1


def test_waiting_comes_first_in_all(covered):
    from src.scheduling.notices import record_notice

    record_notice(covered["root"], "例行作业跑完了", source="cron:qa")
    items = covered["owner"].get(f"{covered['base']}/notifications").json()["items"]
    flags = [item["waiting"] for item in items]
    assert flags == sorted(flags, reverse=True) and flags[-1] is False
