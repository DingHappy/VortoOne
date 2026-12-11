"""Mission 并进话题（ADR-038 第 7 步，主人 2026-12-10 定）。

- 成员也能给话题设目标：之后每一步都按他的身份派（权限按发起人封顶、用量记在他名下），他能收尾、取消自己设的目标；
- 负责的 agent 可以是原生 agent，也可以是 Harness Hub 接入的团队 agent：harness 经团队 MCP 拿 goal_* 工具，
  在目标的一步里不给 ask_decision（拍板走目标自己的拍板卡，才会停下等人）；
- 额度用完是停下条件之一；
- 旧 Mission 一次性迁移：进行中的先停下，评论身份、加入申请、建议、表态删掉，只做一次。
真实派发、执行池和频道记录，只有模型是假的。
"""
import asyncio
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from src.web import app_missions
from tests.unit.test_channel_agents_answer import _client, _until, team  # noqa: F401
from tests.unit.test_member_agents import home  # noqa: F401 - pytest fixture
from tests.unit.test_mission_runs import PLAN_A, PLAN_DONE, _note, _settled, mission  # noqa: F401
from tests.unit.test_team_channels import _override


def _member_goal(case, goal="把上周的差评分好类"):
    member = case.member
    root = member.post(case.channel + "/messages", json={"body": "成员开的话题"})
    assert root.status_code == 200, root.text
    made = member.post(case.base + "/missions", json={"agentId": case.agent, "threadId": root.json()["id"], "goal": goal})
    return root.json()["id"], made


def _tasks_of(case, mission_id):
    from src.workflow.tasks.tasks import TaskLedger
    return [t for t in TaskLedger(case.root).list(limit=100)
            if (t.collaboration or {}).get("dispatch", {}).get("mission") == mission_id]


async def test_a_member_sets_a_goal_and_every_step_runs_as_that_member(mission):
    mission.script.extend([([("goal_plan", {"items": PLAN_A})], "第一步"),
                           ([("goal_plan", {"items": PLAN_DONE})], "做完了")])
    _, made = _member_goal(mission)
    assert made.status_code == 201, made.text
    goal = made.json()
    assert goal["role"] == "decide" and goal["setBy"] is True and goal["canCancelDraft"] is True
    route = f"{mission.base}/missions/{goal['id']}"
    people = mission.owner.get(route + "/participants").json()      # 话题头的拍板人里列出设目标的人
    assert people["setter"]["userId"] == mission.member.member_id and people["participants"] == []
    async with _client(mission, mission.member) as member:
        started = await member.post(route + "/start", json={})
        assert started.status_code == 200, started.text
        await _until(lambda: mission.owner.get(route).json()["status"] == "awaiting_close"
                     and mission.owner.get(route).json()["runningTasks"] == 0)
    steps = _tasks_of(mission, goal["id"])
    assert len(steps) == 2
    for task in steps:                      # 按设目标的成员办事：权限按他封顶，用量记在他名下
        assert task.collaboration["dispatch"]["initiator"] == {"kind": "member", "id": mission.member.member_id}
    view = mission.member.get(route).json()
    assert view["canClose"] is True and view["canManage"] is False      # 管拍板人仍只有所有者
    closed = mission.member.post(route + "/close", json={"outcome": "done"})
    assert closed.status_code == 200 and closed.json()["status"] == "done"


def test_another_member_cannot_close_or_cancel_a_goal_they_did_not_set(mission):
    from tests.unit.test_member_agents import _join
    _, made = _member_goal(mission)
    route = f"{mission.base}/missions/{made.json()['id']}"
    other = _join(mission.__dict__, "lin@example.com", "小林")
    assert other.post(mission.channel + "/join").status_code in (204, 403, 404)
    assert other.post(route + "/close", json={"outcome": "canceled"}).status_code in (403, 404)
    assert mission.owner.post(route + "/close", json={"outcome": "canceled"}).json()["status"] == "canceled"


def test_a_member_can_only_set_a_goal_for_an_agent_they_may_call(mission):
    member = mission.member
    assert _override(mission.owner, mission.channel, "person", member.member_id, deny=["talk_to_agents"]).status_code == 200
    _, made = _member_goal(mission)
    assert made.status_code == 403, made.text
    assert "叫 agent" in made.json()["error"]["message"]


async def test_a_member_goal_stops_when_the_member_loses_the_right_to_call(mission):
    mission.seen.release = asyncio.Event()
    mission.script.extend([([("goal_plan", {"items": PLAN_A})], "第一步")] * 3)
    _, made = _member_goal(mission)
    route = f"{mission.base}/missions/{made.json()['id']}"
    async with _client(mission, mission.member) as member:
        assert (await member.post(route + "/start", json={})).status_code == 200
        await _until(lambda: mission.owner.get(route).json()["runningTasks"] == 1)
        # 做着的时候成员被收回叫 agent 的权限：这一步做完后下一步派不出去，目标停下并在话题里说明
        assert _override(mission.owner, mission.channel, "person", mission.member.member_id,
                         deny=["talk_to_agents"]).status_code == 200
        mission.seen.release.set()
        await _until(lambda: mission.owner.get(route).json()["status"] == "paused"
                     and mission.owner.get(route).json()["runningTasks"] == 0)
    assert len(_tasks_of(mission, made.json()["id"])) == 1


def test_who_can_drive_a_goal():
    from src.workflow.members.mission_drafts import check_goal_agent
    native = {"engine": "vortocode"}
    check_goal_agent(native, {"id": "r1"})
    from src.workflow.staff.roles import _BUILTINS
    reviewer = next(item["grants"] for item in _BUILTINS if item["id"] == "reviewer")
    check_goal_agent({"engine": "claude-code"}, {"id": "harness-specialist-claude-code", "engine": ["claude-code"],
                                                 "grants": reviewer})
    with pytest.raises(ValueError, match="写代码"):
        check_goal_agent(native, {"id": "dev", "project_binding": {"project": "p"}})
    with pytest.raises(ValueError, match="Harness Hub"):
        check_goal_agent({"engine": "codex"}, {"id": "personal-codex"})


async def test_harness_steps_get_goal_tools_and_not_ask_decision(mission):
    """harness 经团队 MCP 拿工具：目标的一步给 goal_*、不给 ask_decision；不是目标的一步没有 goal_*。
    goal_* 记进目标自己的台账，和原生 agent 的同名工具一样。"""
    from src.agents.team_tools import TeamGrant, call_tool
    from src.web import app_team_tools
    app_team_tools.register()
    store = app_missions.runs(mission.root)
    _, task_id = store.start(app_missions._owner(mission.root), mission.mission["id"])
    grant = TeamGrant(root=mission.root, channel_id=mission.channel_id, thread=mission.thread,
                      staff=mission.mission["agentId"], agent_id="", task_id=task_id)
    tools = await app_team_tools.tools_for(grant)
    assert {"goal_plan", "goal_decision", "goal_deliver"} <= tools and "ask_decision" not in tools
    other = TeamGrant(root=mission.root, channel_id=mission.channel_id, thread=mission.thread,
                      staff=mission.mission["agentId"], agent_id="", task_id="task-elsewhere")
    assert not {"goal_plan", "goal_decision", "goal_deliver"} & await app_team_tools.tools_for(other)
    planned = await call_tool(grant, "goal_plan", {"items": PLAN_A})
    assert planned["isError"] is False and "第 1 版" in planned["content"][0]["text"]
    assert store.plan_of(mission.mission["id"])[0]["title"] == "收集资料"
    bad = await call_tool(grant, "goal_plan", {"items": [{"title": "x", "status": "maybe"}]})
    assert bad["isError"] is True
    asked = await call_tool(grant, "goal_decision", {"question": "先做哪个渠道", "options": ["问卷", "客服"]})
    assert asked["isError"] is False and "停下" in asked["content"][0]["text"]
    assert grant.posts == 0                                 # 记台账不占发言次数
    refused = await call_tool(other, "goal_plan", {"items": PLAN_A})
    assert refused["isError"] is True


async def test_running_out_of_quota_pauses_the_goal(mission):
    store = app_missions.runs(mission.root)
    _, task_id = store.start(app_missions._owner(mission.root), mission.mission["id"])
    task = SimpleNamespace(id=task_id, status="failed", result=None, error="额度用完",
                           collaboration={"dispatch": {"mission": mission.mission["id"]},
                                          "quota": {"engine": "claude-code", "name": "Claude Code", "resumeAt": 0}})
    await app_missions.advance(mission.root, task)
    view = mission.owner.get(mission.route).json()
    assert view["status"] == "paused" and view["runningTasks"] == 0
    assert await _note(mission, "额度用完")
    assert store.by_task(task_id)["outcome"] == "quota"


def test_old_missions_are_merged_once(mission):
    from src.utils.state_dir import state_dir
    from src.workflow.members.mission_runs import MissionRuns
    store = app_missions.runs(mission.root)
    mission_id = mission.mission["id"]
    store.start(app_missions._owner(mission.root), mission_id)
    path = state_dir(mission.root) / "members" / "channel-messages.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:          # 模拟合并前的旧家：没做过迁移，还有评论身份和申请
        conn.execute("DELETE FROM mission_merges")
        conn.execute("UPDATE mission_steps SET finished = '2026-12-01T00:00:00Z', outcome = 'done'")
        conn.execute("INSERT INTO mission_participants (mission_id, person, role, created) VALUES (?, ?, 'comment', 'x')",
                     (mission_id, mission.member.member_id))
        conn.execute("CREATE TABLE mission_join_requests (mission_id TEXT, person TEXT, status TEXT, created TEXT)")
        conn.execute("INSERT INTO mission_join_requests (mission_id, person, status, created) VALUES (?, 'p2', 'pending', 'x')",
                     (mission_id,))
    assert isinstance(store, MissionRuns)
    assert store.merge_into_topics() == [mission_id]
    assert store.merge_into_topics() == []                                         # 只做一次
    view = mission.owner.get(mission.route).json()
    assert view["status"] == "paused" and mission.owner.get(mission.route + "/participants").json()["participants"] == []
    with closing(sqlite3.connect(path)) as conn:
        # 加入申请、建议、表态三张表在旧库里迁移时删掉（7d）
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name IN ('mission_join_requests', 'mission_suggestions',"
                            " 'mission_decision_opinions')").fetchone() is None
        assert conn.execute("SELECT pause_reason FROM mission_runs").fetchone()[0] == "merged"


async def test_restart_after_the_merge_tells_the_topic_why_it_stopped(mission):
    from src.utils.state_dir import state_dir
    store = app_missions.runs(mission.root)
    store.start(app_missions._owner(mission.root), mission.mission["id"])
    path = state_dir(mission.root) / "members" / "channel-messages.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DELETE FROM mission_merges")
        conn.execute("DELETE FROM mission_steps")
    await app_missions.sweep(mission.root)
    assert await _note(mission, "并进话题")
    await _settled(mission, "paused")
