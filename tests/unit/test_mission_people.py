"""话题目标的拍板人（主人 2026-11-23 定；2026-12-10 Mission 并进话题时收成拍板人三类，ADR-038 第 7 步）。

拍板人是所有者、设目标的成员和被所有者点名的「决定」成员：能开始、暂停、拍板、验收。看得到频道的人都能在话题里说话，
说的话照常作为外部资料交给 agent；不再有加入申请、「评论」身份、表态和待采纳的「建议」。
真实派发、执行池和频道记录，只有模型是假的。
"""
import asyncio

from tests.unit.test_channel_agents_answer import _client, _until, team  # noqa: F401
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_mission_cards import ASK, DELIVER
from tests.unit.test_mission_runs import PLAN_A, PLAN_DONE, _get, _note, _settled, _steps, mission  # noqa: F401
from tests.unit.test_team_channels import _override


def _view(case, browser):
    return browser.get(case.route).json()


def _name_decider(case):
    member = case.member
    added = case.owner.post(case.route + "/participants", json={"userId": member.member_id, "role": "decide"})
    assert added.status_code == 200, added.text
    return member


def test_a_channel_member_takes_part_without_asking_and_the_owner_names_deciders(mission):
    member, owner = mission.member, mission.owner
    view = _view(mission, member)
    assert view["role"] == "none" and view["canAct"] is False and view["canManage"] is False
    assert view["canClose"] is False and "joinRequests" not in view["pending"]
    assert member.post(mission.route + "/start", json={}).status_code == 403          # 不是拍板人：不能开始
    # 加入申请没有了（接口 7d 删了）：看得到频道就能在话题里说话
    assert member.post(mission.route + "/join-requests", json={}).status_code == 403   # 成员白名单里没有它
    assert owner.post(mission.route + "/join-requests", json={}).status_code == 404
    # 只有所有者点名拍板人；身份只有「决定」
    assert member.post(mission.route + "/participants", json={"userId": member.member_id, "role": "decide"}).status_code == 403
    comment = owner.post(mission.route + "/participants", json={"userId": member.member_id, "role": "comment"})
    assert comment.status_code == 422
    _name_decider(mission)
    again = owner.post(mission.route + "/participants", json={"userId": member.member_id, "role": "decide"})
    assert again.status_code == 409                                                   # 已经是拍板人
    people = owner.get(mission.route + "/participants").json()["participants"]
    assert [(p["userId"], p["role"], p["addedBy"]) for p in people] == [(member.member_id, "decide", _get(mission)["ownerId"])]
    assert _view(mission, member)["role"] == "decide" and _view(mission, member)["canAct"] is True


def test_people_outside_the_channel_see_nothing(mission):
    outsider = _join(mission.__dict__, "bo@example.com", "小博")
    for path in ("", "/plan", "/decisions", "/participants"):
        assert outsider.get(mission.route + path).status_code in (403, 404), path
    named = mission.owner.post(mission.route + "/participants", json={"userId": outsider.member_id, "role": "decide"})
    assert named.status_code in (404, 409)
    assert outsider.get(mission.base + "/missions").json()["missions"] == []


async def test_comments_and_opinions_are_gone(mission):
    mission.script.append(([("goal_plan", {"items": PLAN_A}), ASK], "问一下"))
    async with _client(mission) as owner:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        await _note(mission, "拍板")
    [decision] = mission.member.get(mission.route + "/decisions").json()["decisions"]
    for browser, status in ((mission.member, 403), (mission.owner, 404)):   # 表态的接口 7d 删了
        said = browser.post(f"{mission.route}/decisions/{decision['id']}/opinion", json={"option": "问卷"})
        assert said.status_code == status
    assert "opinions" not in decision
    # 不是拍板人：拍不了板、停不了
    for path, body in ((f"/decisions/{decision['id']}/choose", {"option": "问卷"}),
                       ("/decisions/approve-provisional", {}), ("/pause", {}), ("/stop", {}), ("/resume", {})):
        assert mission.member.post(mission.route + path, json=body).status_code == 403, path
    assert mission.owner.get(mission.route + "/decisions").json()["decisions"][0]["status"] == "pending"


async def test_a_decider_can_choose_and_the_agent_carries_on(mission):
    mission.script.extend([([("goal_plan", {"items": PLAN_A}), ASK], "问一下"),
                           ([("goal_plan", {"items": PLAN_DONE}), DELIVER], "做完了")])
    member = _name_decider(mission)
    async with _client(mission) as owner:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        await _note(mission, "拍板")
    [decision] = member.get(mission.route + "/decisions").json()["decisions"]
    async with _client(mission, member) as browser:
        chosen = await browser.post(f"{mission.route}/decisions/{decision['id']}/choose", json={"option": "问卷"})
        assert chosen.status_code == 200, chosen.text
        assert chosen.json()["chosenBy"] == member.member_id
        await _settled(mission, "awaiting_close")
        [delivery] = (await browser.get(mission.route + "/deliveries")).json()
        accepted = await browser.post(f"{mission.route}/deliveries/{delivery['id']}/accept", json={})
        assert accepted.status_code == 200 and accepted.json()["status"] == "done"
    assert _view(mission, member)["canAct"] is False                                  # 收尾以后
    # 「决定」成员不能收尾：那是所有者和设目标的人
    assert member.post(mission.route + "/close", json={"outcome": "canceled"}).status_code == 403
    # 所有者设的目标：每一步照旧以所有者的主要聊天派出、只用团队安全工具（成员拍板不改变谁在派活）
    for task in _steps(mission):
        assert "initiator" not in task.collaboration["dispatch"] and task.collaboration["tainted"] is True


async def test_decide_needs_the_right_to_call_the_agent(mission):
    member, owner = mission.member, mission.owner
    assert _override(owner, mission.channel, "person", member.member_id, deny=["talk_to_agents"]).status_code == 200
    refused = owner.post(mission.route + "/participants", json={"userId": member.member_id, "role": "decide"})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "mission.cannot_decide"
    # 先给了「决定」、后来频道里失去叫 agent 的权限：能让 agent 接着干的动作都拒绝
    assert _override(owner, mission.channel, "person", member.member_id, allow=["talk_to_agents"]).status_code == 200
    _name_decider(mission)
    assert _override(owner, mission.channel, "person", member.member_id, deny=["talk_to_agents"]).status_code == 200
    started = member.post(mission.route + "/start", json={})
    assert started.status_code == 403 and _steps(mission) == []


async def test_what_anyone_says_in_the_topic_reaches_the_agent_as_material(mission):
    """不再有待采纳的建议：不是拍板人说的话也照常进下一步的资料（在数据边界里），建议的接口删了。"""
    mission.seen.release = asyncio.Event()
    mission.script.extend([([("goal_plan", {"items": PLAN_A})], "第一步")] * 3)
    async with _client(mission) as owner:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        await _until(lambda: _get(mission)["runningTasks"] == 1)
        async with _client(mission, mission.member) as browser:
            said = await browser.post(mission.channel + "/messages", json={
                "body": "也看看应用商店的评论", "threadId": mission.thread})
            assert said.status_code == 200, said.text
        assert "missionSuggestion" not in (said.json().get("meta") or {})
        gone = await owner.post(f"{mission.route}/suggestions/{said.json()['id']}/accept", json={})
        assert gone.status_code == 404
        mission.seen.release.set()
        await _until(lambda: len(mission.seen.prompts) >= 2)
        assert (await owner.post(mission.route + "/pause", json={})).status_code == 200
        await _settled(mission, "paused")
    prompt = mission.seen.prompts[1]
    assert "应用商店" in prompt and prompt.index("应用商店") < prompt.rindex("</vortocode_untrusted_memory>")
    assert "suggestions" not in _get(mission)["pending"]


async def test_mentioning_the_driving_agent_feeds_the_goal_instead_of_a_second_job(mission):
    """目标正在推进时 @ 负责的 agent：不另派一件，它下一步读到这条。"""
    mission.seen.release = asyncio.Event()
    mission.script.extend([([("goal_plan", {"items": PLAN_A})], "第一步")] * 3)
    async with _client(mission) as owner:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        await _until(lambda: _get(mission)["runningTasks"] == 1)
        agents = (await owner.get(mission.base + "/missions/eligible-agents")).json()["agents"]
        handle = next(row["handle"] for row in agents if row["agentId"] == mission.agent)
        said = await owner.post(mission.channel + "/messages", json={
            "body": f"@{handle} 记得把差评单独列出来", "threadId": mission.thread})
        assert said.status_code == 200, said.text
        mission.seen.release.set()
        await _until(lambda: len(mission.seen.prompts) >= 2)
        assert (await owner.post(mission.route + "/pause", json={})).status_code == 200
        await _settled(mission, "paused")
    from src.workflow.tasks.tasks import TaskLedger
    channel_jobs = [t for t in TaskLedger(mission.root).list(limit=100)
                    if (t.collaboration or {}).get("dispatch", {}).get("channel_mention_by")]
    assert channel_jobs == []
    # 也不会冒出一句「没能接这件事：我还在做上一件事」：这条就是给正在推进的目标的
    bodies = [row["body"] for row in mission.owner.get(mission.channel + "/messages",
                                                       params={"threadId": mission.thread}).json()["messages"]]
    assert not any(body.startswith("没能接这件事") for body in bodies), bodies
    assert "差评单独列出来" in mission.seen.prompts[1]


def test_removing_a_participant_takes_their_rights_away(mission):
    member = _name_decider(mission)
    assert _view(mission, member)["canAct"] is True
    assert mission.owner.delete(f"{mission.route}/participants/{member.member_id}").status_code == 204
    assert _view(mission, member)["role"] == "none"
    assert member.post(mission.route + "/pause", json={}).status_code == 403
    assert mission.owner.delete(f"{mission.route}/participants/{member.member_id}").status_code == 404


def test_owner_only_actions_are_refused_below_the_routes_too(mission):
    """路由之外的第二道：存储层本身也只让所有者（和设目标的人）收尾、只让所有者管拍板人。"""
    import pytest
    from src.agents.principal import MEMBER, Principal
    from src.web import app_missions
    from src.workflow.members.mission_runs import MissionPeople
    from src.workflow.members.registry import Refused
    member = _name_decider(mission)
    who = Principal(MEMBER, member.member_id, mission.root)
    store = app_missions.runs(mission.root)
    people = MissionPeople(store)
    mission_id = mission.mission["id"]
    store.start(app_missions._owner(mission.root), mission_id)
    for action in (lambda: store.close(who, mission_id, "canceled", None),
                   lambda: store.set_resume_tasks(who, mission_id, True),
                   lambda: people.set_participant(who, mission_id, member.member_id, "decide"),
                   lambda: people.remove_participant(who, mission_id, member.member_id)):
        with pytest.raises(Refused):
            action()
    assert store.pause(who, mission_id)["current_status"] == "paused"           # 「决定」能暂停


async def test_a_decider_without_wiki_rights_cannot_save_to_the_wiki(mission):
    # 「存到 Wiki」要有编辑 Wiki 的权限；没有就整件不做，目标也不收尾（2026-11-24）
    from tests.unit.test_app_board import _drop_from_everyone
    mission.script.extend([([("goal_plan", {"items": PLAN_DONE}), DELIVER], "做完了")])
    member = _name_decider(mission)
    _drop_from_everyone({"owner": mission.owner, "base": mission.base}, "edit_wiki")
    async with _client(mission) as owner:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        await _settled(mission, "awaiting_close")
    [delivery] = member.get(mission.route + "/deliveries").json()
    refused = member.post(f"{mission.route}/deliveries/{delivery['id']}/accept", json={"saveToWiki": True})
    assert refused.status_code == 403
    assert _view(mission, member)["status"] == "awaiting_close"
    assert member.post(f"{mission.route}/deliveries/{delivery['id']}/accept", json={}).json()["status"] == "done"
