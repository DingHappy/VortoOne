"""话题目标的拍板人（主人 2026-11-23 定；2026-12-10 Mission 并进话题时收成拍板人三类，ADR-038 第 7 步）。

拍板人是所有者、设目标的成员和被所有者点名的「决定」成员：能开始、暂停、拍板、验收。看得到频道的人都能在话题里说话，
说的话照常作为外部资料交给 agent；不再有加入申请、「评论」身份、表态和待采纳的「建议」。
真实派发、执行池和频道记录，只有模型是假的。
"""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from tests.unit.test_channel_agents_answer import _client, _until, team  # noqa: F401
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_mission_cards import ASK, DELIVER, SOFT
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


async def test_goal_cards_reach_deciders_and_clear_for_everyone(mission):
    mission.script.extend([([("goal_plan", {"items": PLAN_A}), ASK], "问一下"),
                           ([("goal_plan", {"items": PLAN_DONE}), DELIVER], "做完了")])
    member = _name_decider(mission)
    owner = mission.owner
    ordinary = _join(mission.__dict__, "ordinary@example.com", "普通成员")
    outsider = _join(mission.__dict__, "outsider@example.com", "频道外成员")
    added = owner.post(mission.channel + "/members", json={"userId": ordinary.member_id})
    assert added.status_code in (200, 201, 204), added.text

    def waiting(browser, expected):
        response = browser.get(mission.base + "/notifications?filter=waiting")
        assert response.status_code == 200, response.text
        items = response.json()["items"]
        assert len(items) == expected, items
        count = browser.get(mission.base + "/notifications/count")
        assert count.status_code == 200, count.text
        assert count.json()["waiting"] == expected
        return items

    async with _client(mission) as live_owner, _client(mission, member) as live_member:
        assert (await live_owner.post(mission.route + "/start", json={})).status_code == 200
        await _note(mission, "拍板")
        [decision] = member.get(mission.route + "/decisions").json()["decisions"]
        for browser in (owner, member):
            assert _view(mission, browser)["canAct"] is True
            [item] = waiting(browser, 1)
            assert item["kind"] == "mission_decision"
            assert item["source"]["decisionId"] == decision["id"]
            assert item["source"]["messageId"] == decision["messageId"]
            response = browser.post(f"{mission.base}/notifications/{item['id']}/done", json={"done": True})
            assert response.status_code == 400, response.text
            assert browser.post(mission.base + "/notifications/read-all", json={"filter": "waiting"}).status_code == 200
            assert browser.post(mission.base + "/notifications/done-all", json={"filter": "waiting"}).status_code == 200
            waiting(browser, 1)
        for browser in (ordinary, outsider):
            waiting(browser, 0)
        chosen = await live_member.post(f"{mission.route}/decisions/{decision['id']}/choose", json={"option": "问卷"})
        assert chosen.status_code == 200, chosen.text
        await _settled(mission, "awaiting_close")
        [delivery] = member.get(mission.route + "/deliveries").json()
        for browser in (owner, member):
            [item] = waiting(browser, 1)
            assert item["kind"] == "mission_delivery"
            assert item["source"]["deliveryId"] == delivery["id"]
            assert item["source"]["messageId"] == delivery["messageId"]
        accepted = await live_member.post(f"{mission.route}/deliveries/{delivery['id']}/accept", json={})
        assert accepted.status_code == 200 and accepted.json()["status"] == "done"
        for browser in (owner, member, ordinary, outsider):
            waiting(browser, 0)
    assert len(_steps(mission)) == 2
    assert "问卷" in mission.seen.prompts[1]


async def test_each_blocking_card_waits_independently_and_respects_current_access(mission):
    from src.web.app_member_push import candidates

    member = _name_decider(mission)
    second = (ASK[0], {**ASK[1], "question": "需要哪份材料"})
    mission.script.append(([("goal_plan", {"items": PLAN_A}), ASK, second, SOFT], "请确认"))
    inbox = mission.base + "/notifications"
    async with _client(mission) as owner:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        await _note(mission, "拍板")
        first = member.get(inbox, params={"filter": "waiting", "limit": 1}).json()
        second = member.get(inbox, params={"filter": "waiting", "limit": 1, "cursor": first["nextCursor"]}).json()
        [a], [b] = first["items"], second["items"]
        assert a["id"] != b["id"] and second["counts"]["waiting"] == 2
        assert {row["kind"] for row in (a, b)} == {"mission_decision"}

        def for_card(item):
            return f"{mission.route}/decisions/{item['source']['decisionId']}/choose"

        now = datetime.now(timezone.utc)
        for recipient in (None, member.member_id):
            pushes = await candidates(mission.root, recipient, now)
            work = [item for item in pushes if item["text"] == "有一项工作待决定，打开 VortoOne 查看"]
            assert len(work) == 2 and len({item["group"] for item in work}) == 1
            assert all(item["category"] == "replies" and item["urgent"] is False for item in work)
        assert (await owner.post(for_card(a), json={"option": "问卷"})).status_code == 200
        assert len(_steps(mission)) == 1
        assert _override(mission.owner, mission.channel, "person", member.member_id, deny=["talk_to_agents"]).status_code == 200
        assert member.get(inbox + "/count").json()["waiting"] == 0
        assert all(item["id"] != b["id"] for item in await candidates(mission.root, member.member_id, now))
        assert member.post(for_card(b), json={"option": "问卷"}).status_code == 403
        assert (await owner.post(mission.route + "/pause", json={})).status_code == 200
        assert (await owner.post(f"{mission.base}/threads/{mission.thread}/archive", json={})).status_code == 200
        assert mission.owner.get(inbox + "/count").json()["waiting"] == 0
        assert (await owner.post(for_card(b), json={"option": "问卷"})).status_code == 404
        assert (await owner.post(f"{mission.base}/threads/{mission.thread}/unarchive", json={})).status_code == 200
        assert (await owner.post(for_card(b), json={"option": "问卷"})).status_code == 200
        assert len(_steps(mission)) == 1 and _view(mission, mission.owner)["status"] == "paused"


async def test_unpublished_and_removed_cards_cannot_be_used_from_the_inbox(mission):
    from src.web import app_channels

    member = _name_decider(mission)
    mission.seen.release = asyncio.Event()
    mission.script.append(([("goal_plan", {"items": PLAN_A}), ASK], "请看下一条"))
    inbox = mission.base + "/notifications?filter=waiting"
    async with _client(mission) as owner:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        await _until(lambda: len(mission.seen.results) == 2)
        assert member.get(inbox).json()["items"] == [] and (await owner.get(inbox)).json()["items"] == []
        mission.seen.release.set()
        await _note(mission, "拍板")
        [decision] = member.get(mission.route + "/decisions").json()["decisions"]
        with app_channels.channels(mission.root).history.database(write=True) as conn:
            conn.execute("UPDATE messages SET removed = 1 WHERE id = ?", (decision["messageId"],))
        assert member.get(inbox).json()["items"] == []
        [hint] = (await owner.get(inbox)).json()["items"]
        assert hint["kind"] == "mission_blocked" and hint["source"]["messageId"] == mission.thread
        assert decision["question"] not in hint["latest"]["text"] and hint["allowedActions"] == []
        assert (await owner.post(f"{mission.route}/decisions/{decision['id']}/choose", json={"option": "问卷"})).status_code == 404
        closed = await owner.post(mission.route + "/close", json={"outcome": "canceled"})
        assert closed.status_code == 200 and (await owner.get(inbox)).json()["items"] == []


async def test_confirmed_rule_links_member_choice_goal_continuation_and_peer_review(mission, monkeypatch):
    from src.llm.client import add_usage
    from src.workflow.board.channel_tasks import peer_id
    from src.workflow.tasks.tasks import TaskLedger
    from tests.unit.test_person_mention_drafts import _agreement

    member = _name_decider(mission)
    owner = mission.owner
    finance = owner.post(mission.channel + "/messages", json={"body": "财务规范"}).json()["id"]
    text = "同一笔退款始终原路退回"
    source = _agreement(owner, mission.channel, finance, text, scope="channel")
    reviewer = owner.post(mission.base + "/agents", json={"name": "退款复核", "handle": "refund-review"}).json()["id"]
    assert owner.post(mission.channel + "/members", json={"agentId": reviewer}).status_code == 204
    mission.script.extend([([("goal_plan", {"items": PLAN_A}), ASK], "待选择"),
                           ([("goal_plan", {"items": PLAN_DONE}), DELIVER], "已整理")])
    draft_inputs = []

    async def chat(messages, **_):
        payload = json.loads(messages[1]["content"])
        draft_inputs.append(payload)
        add_usage(12, 4)
        return {"content": "原路凭证已核对"}

    async def close():
        pass

    monkeypatch.setattr("src.llm.background.background_client",
                        lambda: SimpleNamespace(config=SimpleNamespace(), chat=chat, close=close))
    monkeypatch.setenv("VORTOONE_USAGE_DIR", mission.root + "/mock-model-usage")
    monkeypatch.setattr("src.llm.desktop_models.assigned", lambda _: "")
    monkeypatch.setattr("src.llm.providers.chat_target", lambda _: None)
    ledger = TaskLedger(mission.root)
    async with _client(mission) as live_owner, _client(mission, member) as live_member:
        assert (await live_owner.post(mission.route + "/start", json={})).status_code == 200
        await _note(mission, "拍板")
        detail = _view(mission, member)["basis"]
        [rule] = detail["facts"]["agreements"]
        assert rule["text"] == text and rule["revision"] == 1 and rule["source"]["messageId"] == source["id"]
        assert not detail["facts"].get("decisions")
        [decision] = member.get(mission.route + "/decisions").json()["decisions"]
        chosen = await live_member.post(f"{mission.route}/decisions/{decision['id']}/choose", json={"option": "问卷"})
        assert chosen.status_code == 200, chosen.text
        await _settled(mission, "awaiting_close")
        [choice] = _view(mission, member)["basis"]["facts"]["decisions"]
        assert choice["chosen"] == "问卷" and choice["source"]["messageId"] == decision["messageId"]
        assert mission.seen.prompts[1].count(text) == 1 and source["id"] in mission.seen.prompts[1]

        request = await live_member.post(mission.channel + "/messages", json={"body": "复核已生成的退款凭证",
                                                                             "threadId": mission.thread})
        work = await live_member.post(f"{mission.channel}/messages/{request.json()['id']}/task", json={
            "clientId": "refund-review", "title": "退款凭证核对", "assignee": {"type": "agent", "id": mission.agent},
        })
        assert work.status_code == 201, work.text
        issue, task_id = work.json()["issue"], work.json()["dispatch"]["taskId"]
        async def completed(identifier):
            task = await _until(lambda: (record := ledger.load(identifier)) and record.status in
                                ("done", "failed", "interrupted", "cancelled") and record)
            assert task.status == "done", task.error

        await completed(task_id)
        review = f"{mission.base}/issues/{issue['id']}/review"
        target = {"taskId": task_id, "revision": 1}
        invited = await live_member.post(review, json={**target, "action": "peer", "agentId": reviewer})
        assert invited.status_code == 200, invited.text
        await completed(peer_id(task_id, 1))
        accepted = await live_owner.post(review, json={**target, "action": "accept"})
        assert accepted.status_code == 200 and accepted.json()["status"] == "done"
        [delivery] = (await live_member.get(mission.route + "/deliveries")).json()
        accepted = await live_member.post(f"{mission.route}/deliveries/{delivery['id']}/accept", json={})
        assert accepted.status_code == 200 and accepted.json()["status"] == "done"
        for browser in (live_owner, live_member):
            assert (await browser.get(mission.base + "/notifications/count")).json()["waiting"] == 0
    assert len(draft_inputs) == 2
    for payload in draft_inputs:
        assert payload["sharedContext"].count(text) == 1 and source["id"] in payload["sharedContext"]
    assert draft_inputs[1]["version"] == 1 and draft_inputs[1]["submission"] == "原路凭证已核对"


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
