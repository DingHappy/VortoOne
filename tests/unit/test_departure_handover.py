"""离职交接（docs/DEPARTURE_HANDOVER.md）：移出成员时把他手上团队的事交给一个接手人。

交 Mission、看板上派给他的卡、他建的例行工作、别人找他还没处理的请求、他建的频道；接手人看不到的不交。
例行工作交过去先停下。没选接手人时和以前一样只撤销。私人的东西不交。
"""
from src.workflow.staff.routines import Routines
from tests.unit.test_admin_routines_batch5a import _routine, case  # noqa: F401 - fixture
from tests.unit.test_goal_topics import _member_goal
from tests.unit.test_inbox_mentions import _named
from tests.unit.test_member_agents import _join, home  # noqa: F401 - fixture
from tests.unit.test_mission_runs import mission  # noqa: F401 - fixture
from tests.unit.test_channel_agents_answer import team  # noqa: F401 - fixture
from tests.unit.test_person_mentions import _post
from tests.unit.test_team_channels import _create


def _remove(home, member_id, heir=None):
    params = {"heir": heir} if heir else {}
    return home["owner"].delete(f"{home['base']}/members/{member_id}", params=params)


def _preview(home, member_id, heir=None):
    params = {"heir": heir} if heir else {}
    answer = home["owner"].get(f"{home['base']}/members/{member_id}/removal", params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _waiting(client, home):
    answer = client.get(f"{home['base']}/notifications", params={"filter": "waiting"})
    assert answer.status_code == 200, answer.text
    return answer.json()["items"]


def _card(home, title, assignee, **body):
    made = home["owner"].post(f"{home['base']}/issues", json={
        "title": title, "assignee": {"type": "person", "id": assignee}, **body})
    assert made.status_code == 200, made.text
    return made.json()


def _assignee(home, card):
    answer = home["owner"].get(f"{home['base']}/issues/by-number/{card['number']}")
    assert answer.status_code == 200, answer.text
    return answer.json()["assignee"]


def _owner_id(home):
    return home["owner"].get("/api/app/me").json()["user"]["id"]


def test_requests_and_cards_go_to_the_heir_only_where_the_heir_can_read(home):
    ana, bo = _join(home), _join(home, "bo@example.com", "小波")
    shared = _create(home, "支付", people=[ana.member_id, bo.member_id])
    secret = _create(home, "人事", visibility="private", people=[ana.member_id])
    _named(home, ana, "ana")
    asked = _post(home["owner"], shared, "@ana 这个能定吗", target=ana.member_id, kind="decision")
    assert asked.status_code == 200, asked.text
    assert _post(home["owner"], secret, "@ana 只有你看得到", target=ana.member_id).status_code == 200
    everyone = _card(home, "整理发票", ana.member_id)
    hidden = _card(home, "人事表", ana.member_id, audience={"mode": "people", "userIds": [ana.member_id]})
    finished = _card(home, "做完的", ana.member_id)
    assert home["owner"].patch(f"{home['base']}/issues/{finished['id']}", json={"status": "done"}).status_code == 200

    preview = _preview(home, ana.member_id, bo.member_id)
    assert preview["heir"] == {"userId": bo.member_id, "name": "小波"}
    assert preview["handover"]["requests"] == 1 and preview["handover"]["cards"] == 1
    assert preview["handover"]["skipped"] == 2             # 私密频道里的请求、只给他看的卡

    gone = _remove(home, ana.member_id, bo.member_id)
    assert gone.status_code == 200, gone.text
    result = gone.json()["handover"]
    assert result["handed"]["requests"] == 1 and result["handed"]["cards"] == 1 and result["failed"] == []

    waiting = _waiting(bo, home)
    assert [item["request"]["kind"] for item in waiting] == ["decision"]
    assert waiting[0]["source"]["messageId"] == asked.json()["id"]
    assert _assignee(home, everyone) == {"type": "person", "id": bo.member_id}
    assert _assignee(home, hidden) == {"type": "person", "id": ana.member_id}
    assert _assignee(home, finished) == {"type": "person", "id": ana.member_id}


def test_channels_he_created_go_to_the_heir(home):
    ana, bo = _join(home), _join(home, "bo@example.com", "小波")
    made = ana.post(f"{home['base']}/channels", json={"name": "ana-room", "visibility": "public"})
    assert made.status_code == 201, made.text
    channel_id = made.json()["id"]
    assert _preview(home, ana.member_id, bo.member_id)["handover"]["channels"] == 1
    assert _remove(home, ana.member_id, bo.member_id).json()["handover"]["handed"]["channels"] == 1
    listed = home["owner"].get(f"{home['base']}/channels").json()
    rows = listed["channels"] if isinstance(listed, dict) else listed
    assert next(row for row in rows if row["id"] == channel_id)["createdByUserId"] == bo.member_id


def test_routines_go_to_a_member_heir_paused(case):
    creator, manager = case["people"]["creator"], case["people"]["manager"]
    before = _routine(case, case["team"])
    assert before["initiator"] == creator.member_id and before["enabled"] is True

    preview = _preview(case, creator.member_id, manager.member_id)
    assert preview["routines"] == 1 and preview["handover"]["routines"] == 1

    assert _remove(case, creator.member_id, manager.member_id).status_code == 200
    after = _routine(case, case["team"])
    assert after["initiator"] == manager.member_id
    assert after["enabled"] is False and after["revision"] == before["revision"] + 1   # 接手人核对后再打开
    assert after["state"]["handover"]["from"] == creator.member_id
    owners = _routine(case, case["owners"])
    assert "initiator" not in owners                     # 所有者自己的例行工作不动


def test_the_owner_as_heir_takes_routines_over_as_before(case):
    creator = case["people"]["creator"]
    gone = _remove(case, creator.member_id, _owner_id(case))
    assert gone.status_code == 200, gone.text
    assert gone.json()["handover"]["routinesAwaitingOwner"] == 1
    item = _routine(case, case["team"])
    assert item["initiator"] == creator.member_id         # 照旧显示「创建者已离开，等待接手」
    assert Routines(case["root"]).creator_issue(item).reason == "creator_left"


def test_a_goal_he_set_goes_to_the_heir_and_runs_as_the_heir(mission):
    root_id, made = _member_goal(mission)
    assert made.status_code == 201, made.text
    route = f"{mission.base}/missions/{made.json()['id']}"
    home = vars(mission)
    bo = _join(home, "bo@example.com", "小波")
    unseen = _preview(home, mission.member.member_id, bo.member_id)["handover"]   # 他还不在这个频道：不交
    assert unseen["missions"] == 0 and unseen["skipped"] == 1
    assert mission.owner.post(f"{mission.channel}/members", json={"userId": bo.member_id}).status_code == 204

    assert _preview(home, mission.member.member_id, bo.member_id)["handover"]["missions"] == 1
    assert _remove(home, mission.member.member_id, bo.member_id).json()["handover"]["handed"]["missions"] == 1
    people = mission.owner.get(route + "/participants").json()
    assert people["setter"]["userId"] == bo.member_id
    view = bo.get(route).json()
    assert view["setBy"] is True and view["canCancelDraft"] is True


def test_without_an_heir_removal_is_as_before(home):
    ana = _join(home)
    channel = _create(home, "支付", people=[ana.member_id])
    _named(home, ana, "ana")
    assert _post(home["owner"], channel, "@ana 看一下", target=ana.member_id).status_code == 200
    card = _card(home, "整理发票", ana.member_id)
    preview = _preview(home, ana.member_id)
    assert preview["heir"] is None and "handover" not in preview
    assert _remove(home, ana.member_id).status_code == 204
    assert _assignee(home, card)["id"] == ana.member_id


def test_the_heir_must_be_someone_else_on_the_team(home):
    ana = _join(home)
    for heir in (ana.member_id, "m_nobody"):
        assert _remove(home, ana.member_id, heir).status_code == 400
        assert home["owner"].get(f"{home['base']}/members/{ana.member_id}/removal",
                                 params={"heir": heir}).status_code == 400
    assert any(row["userId"] == ana.member_id
               for row in home["owner"].get(f"{home['base']}/members").json()["members"])   # 没移出


def test_leaving_oneself_cannot_name_an_heir(home):
    ana, bo = _join(home), _join(home, "bo@example.com", "小波")
    assert ana.delete(f"{home['base']}/members/{ana.member_id}", params={"heir": bo.member_id}).status_code in (400, 403)


def test_someone_who_cannot_remove_him_cannot_hand_over(home):
    ana, bo = _join(home), _join(home, "bo@example.com", "小波")
    card = _card(home, "整理发票", ana.member_id)
    assert bo.delete(f"{home['base']}/members/{ana.member_id}", params={"heir": bo.member_id}).status_code == 403
    assert _assignee(home, card)["id"] == ana.member_id


def test_a_request_in_an_archived_channel_is_not_handed_over(home):
    ana, bo = _join(home), _join(home, "bo@example.com", "小波")
    _named(home, ana, "ana")
    old = _create(home, "旧项目", people=[ana.member_id, bo.member_id])
    assert _post(home["owner"], old, "@ana 收个尾", target=ana.member_id).status_code == 200
    assert home["owner"].delete(old).status_code == 204
    assert _preview(home, ana.member_id, bo.member_id)["handover"]["requests"] == 0
    assert _remove(home, ana.member_id, bo.member_id).json()["handover"]["handed"]["requests"] == 0
    assert _waiting(bo, home) == []


def test_handing_over_rechecks_who_may_remove_him(home):
    """路由先按「管理成员」拦；函数里再核对一次，直接调用也交不出去。"""
    import pytest

    from src.agents.principal import MEMBER, Principal
    from src.web import app_members
    from src.workflow.members.registry import Refused

    ana, bo = _join(home), _join(home, "bo@example.com", "小波")
    card = _card(home, "整理发票", ana.member_id)
    with pytest.raises(Refused):
        app_members.remove_member(home["root"], Principal(MEMBER, bo.member_id, home["root"]), ana.member_id,
                                  bo.member_id)
    assert _assignee(home, card)["id"] == ana.member_id
