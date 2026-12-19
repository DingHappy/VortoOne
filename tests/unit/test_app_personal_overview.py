"""The assistant can explain the current person's workspace, not the entire task ledger."""
import asyncio
import json

import pytest

from src.agents.principal import MEMBER, OWNER, Principal
from src.gateway.agent_session import PERSONAL_WORKSPACE_NOTE
from src.web import app_board, app_member_assistant, app_members, app_proposals, app_views as views, app_work_inbox
from src.web.app_personal_overview import overview, status_tool
from src.workflow.members.personal_space import space_root
from src.workflow.members.registry import MemberRegistry, Refused
from src.workflow.tasks.tasks import BackgroundTask, LedgerScan, TaskLedger
from src.workflow.workbench.personal_goals import PersonalGoals
from tests.unit.test_admin_board_delivery_batch6b import _work_in_review, people  # noqa: F401
from tests.unit.test_approval_cover import _cover, covered  # noqa: F401
from tests.unit.test_member_agents import OWNER_P, _join, home  # noqa: F401


def _owner(root):
    return Principal(OWNER, views.owner_id(root), root)


def _task(home, status, **dispatch):
    task = BackgroundTask.new("delegation", "请勿把任务原文传给助理")
    task.status = status
    task.collaboration = {"dispatch": {"source": "staff", "member": home["staff"]["id"],
                                       "delivery": "chat", **dispatch}, "review": "pending"}
    assert TaskLedger(home["root"]).save(task)
    return task


async def test_same_waiting_as_home_before_preview_and_no_historical_failures(home, monkeypatch):
    root, actor = home["root"], _owner(home["root"])
    agent = home["agent"]
    _task(home, "failed")

    def rows(root, who):
        return [app_work_inbox._item(root, who, "work_review", {"issueNumber": i, "taskId": "internal-key"},
                                     (str(i),), f"交付 {i}", "不要暴露报告内容", f"2026-12-{i:02d}T08:00:00Z",
                                     ["check", "peer"], agent["id"]) for i in range(1, 13)]

    def suggestions(root, who):
        return [app_work_inbox._item(root, who, "proposal_waiting", {"proposalId": "internal-key"},
                                     ("p",), "一个建议", "", "2026-12-14T08:00:00Z", [], agent["id"])]

    monkeypatch.setattr(app_work_inbox, "items", rows)
    monkeypatch.setattr(app_proposals, "waiting_items", suggestions)
    url = home["base"] + "/notifications"
    badge = home["owner"].get(url + "/count").json()["waiting"]
    page = home["owner"].get(url + "?filter=waiting").json()
    data = await overview(root, actor)
    waiting = data["waiting"]
    assert badge == page["counts"]["waiting"] == waiting["total"] == 13
    assert waiting["counts"] == {"work_review": 12, "proposal_waiting": 1}
    assert [r["title"] for r in waiting["items"]] == [r["latest"]["title"] for r in page["items"][:5]]
    assert waiting["items"][1] == {"kind": "work_review", "agent": agent["name"], "actions": ["check", "peer"],
                                   "number": 12, "title": "交付 12"}
    assert data["running"]["total"] == data["board"]["total"] == 0
    text = await status_tool(root, actor).handler({})
    assert json.loads(text)["首页等你处理"]["总数"] == 13
    assert not any(k in text for k in ("internal-key", "不要暴露", "任务原文", "work_review", agent["id"], root))


async def test_live_approvals_scoped_and_rechecked_even_in_same_session(covered):
    root = covered["root"]
    actor = Principal(MEMBER, covered["member"].member_id, root)
    tool = status_tool(root, actor)
    assert json.loads(await tool.handler({}))["首页等你处理"]["总数"] == 0
    assert _cover(covered).status_code == 200
    assert json.loads(await tool.handler({}))["首页等你处理"]["总数"] == 1
    head = await overview(root, _owner(root), sections={"waiting"})
    assert head["waiting"]["total"] == 6
    covered["bridge"].decided.append(("c-read", True, False, False))
    assert json.loads(await tool.handler({}))["首页等你处理"]["总数"] == 0
    assert (await overview(root, _owner(root), sections={"waiting"}))["waiting"]["total"] == 5


async def test_can_act_only_on_the_current_delivery_and_not_through_the_phone(home, people, monkeypatch):
    root, approver = home["root"], people["approver"]
    issue, task = await _work_in_review(home, people, monkeypatch)
    actor = Principal(MEMBER, approver.member_id, root)
    waiting = (await overview(root, actor, sections={"waiting"}))["waiting"]
    assert waiting["counts"] == {"work_review": 1}
    assert waiting["items"][0]["number"] == issue["number"]
    assert "accept" in waiting["items"][0]["actions"]
    with app_members.member_admin_scope(True):
        phone = await asyncio.create_task(overview(root, actor, sections={"waiting"}))
    assert phone["waiting"]["total"] == 0
    plain = Principal(MEMBER, people["plain"].member_id, root)
    assert (await overview(root, plain, sections={"waiting"}))["waiting"]["total"] == 0
    result = approver.post(f"{home['base']}/issues/{issue['id']}/review",
                           json={"action": "accept", "taskId": task, "revision": 1})
    assert result.status_code == 200
    assert (await overview(root, actor, sections={"waiting"}))["waiting"]["total"] == 0


async def test_members_can_only_read_their_own_goals_and_visible_cards_and_agents(home):
    root, ana = home["root"], _join(home)
    owner, actor = _owner(root), Principal(MEMBER, ana.member_id, root)
    app_board.create(root, owner, {"title": "团队的卡片"})
    app_board.create(root, owner, {"title": "仅限主人", "audience": {"mode": "people", "userIds": [owner.id]}})
    for space, goal in ((root, "所有者私事"), (space_root(root, actor.id), "我的学习计划")):
        PersonalGoals(space).create({"request_id": "plan", "objective": goal,
                                     "acceptance_criteria": ["读完"], "next_action": "读第一章"})
    mine = await overview(root, actor)
    assert mine["goals"] == {"total": 1, "items": ["我的学习计划"]}
    assert mine["board"]["total"] == 1 and mine["board"]["items"][0]["title"] == "团队的卡片"
    assert mine["team"]["peopleCount"] == 2 and mine["team"]["agentsCount"] == 1
    assert not any(k in str(mine) for k in ("仅限主人", "所有者私事", actor.id, owner.id, "@example.com"))
    theirs = await overview(root, owner)
    assert theirs["board"]["total"] == 2 and theirs["goals"]["items"] == ["所有者私事"]
    assert theirs["team"]["agentsCount"] == 1
    assert theirs["team"]["agents"][0]["name"] == home["agent"]["name"]
    registry = MemberRegistry(root)
    registry.set_act_level_on(OWNER_P, home["staff"]["id"], actor.id, "none")
    assert (await overview(root, actor, sections={"team"}))["team"]["agentsCount"] == 0
    registry.remove_member(OWNER_P, actor.id)
    for other in (actor, Principal(), Principal(OWNER, "fake", root), Principal(MEMBER, actor.id, "other")):
        with pytest.raises(Refused):
            await overview(root, other)


async def test_running_is_distinct_from_queue_blockers_other_people_and_private_sessions(home):
    root, ana = home["root"], _join(home)
    actor = Principal(MEMBER, ana.member_id, root)
    for status in ("running", "running", "queued", "failed", "blocked", "done"):
        _task(home, status)
    _task(home, "running", initiator={"kind": MEMBER, "id": actor.id})
    _task(home, "running", initiator={"kind": MEMBER, "id": actor.id}, channel={"id": "no-longer-visible"})
    _task(home, "running", channel={"privateDraft": True})
    _task(home, "running", personal_codex_owner="owner", codex_direct=True)
    _task(home, "running", routine="daily")
    assert await overview(root, actor, sections={"running"}) == {
        "running": {"total": 1, "queued": 0, "agents": [home["agent"]["name"]]}}
    assert await overview(root, _owner(root), sections={"running"}) == {
        "running": {"total": 2, "queued": 1, "agents": [home["agent"]["name"]]}}


async def test_missing_sources_are_never_reported_as_zero(home, monkeypatch):
    root = home["root"]
    actor = _owner(root)
    monkeypatch.setattr(TaskLedger, "scan", lambda self: LedgerScan((), 512, 0, True))

    def unavailable(*args):
        raise OSError("private path")

    monkeypatch.setattr(app_work_inbox, "items", unavailable)
    result = await overview(root, actor, sections={"waiting", "running"})
    assert result == {"waiting": None, "running": None}
    assert (await overview(root, actor, sections={"team"}))["team"]["agentsCount"] == 1
    text = await status_tool(root, actor).handler({})
    summary = json.loads(text)
    assert sorted(summary["暂未核实"]) == sorted(["专员执行", "等你处理"])
    assert "private path" not in text and "首页等你处理" not in summary


async def test_general_main_and_member_sessions_have_the_personal_tool_other_sessions_stay_legacy(home, monkeypatch):
    from src.web.routers import realtime

    root, ana = home["root"], _join(home)
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    monkeypatch.setattr("src.scheduling.work_status.work_status", lambda root: "legacy")
    main = realtime._new_agent()
    tool = main.tools["work_status"]
    assert tool.untrusted_source and tool.read_only and tool.operation_kind == "read"
    assert PERSONAL_WORKSPACE_NOTE in main.extra_system
    assert await tool.handler({}) == "legacy"
    realtime.turn_bindings(main).session = "sid-owner"
    assert json.loads(await tool.handler({}))["团队"]["成员数含本人"] == 2
    app_member_assistant.reset()
    try:
        member = app_member_assistant._session(root, ana.member_id)["agent"]
        assert PERSONAL_WORKSPACE_NOTE in member.extra_system
        assert "staff_list" not in member.tools
        assert json.loads(await member.tools["work_status"].handler({}))["团队"]["成员数含本人"] == 2
    finally:
        app_member_assistant.reset()
