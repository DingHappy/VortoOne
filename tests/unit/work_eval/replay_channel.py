"""Exercise channel ingress, context assembly, permission checks and replay in isolated teams.

Human events are top-level messages in source order. System events are barriers, not
messages. The fake turn observes the execution boundary, never grades the answer.
"""
import asyncio
import re
from uuid import uuid4

import pytest

from evals.work.replay import record, replay
from src.agents.external_workers import WorkerRun
from src.llm.providers import local_model_endpoint
from src.web import app_channel_agents, app_channel_relays
from src.workflow.board.store import Board
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_channel_agents_answer import (  # noqa: F401
    _agent_replies, _client, _restart_staff, _say, _tasks, _until, home, team,
)
from tests.unit.test_channel_codex_consult import dev  # noqa: F401
from tests.unit.test_codex_in_channels import _local_owner
from tests.unit.test_delivery_cards import project  # noqa: F401
from tests.unit.test_team_channels import _create


def _add(team, name, handle):
    agent = team.owner.post(f"{team.base}/agents", json={"name": name, "handle": handle})
    assert agent.status_code == 200, agent.text
    aid = agent.json()["id"]
    assert team.owner.post(f"{team.channel}/members", json={"agentId": aid}).status_code == 204
    return aid


def _body(event, developer="developer"):
    # Handles, not display names, are the wire format. C06/09 use project-bound Alex,
    # C14 a team developer callable by 乙. Do not add reply links or instructions.
    return (event["body"].replace("@产品", "@product").replace("@研究", "@research")
            .replace("@开发", f"@{developer}"))


async def _send(team, client, event, developer="developer"):
    return await _say(client, team, _body(event, developer), clientId=event["id"])


async def _conversation(team, events):
    async with _client(team) as owner, _client(team, team.member) as member:
        people = {"甲": owner, "乙": member}
        return [await _send(team, people[e["actor"]], e) for e in events]


@pytest.fixture(autouse=True)
def _observe_replies(team, monkeypatch):
    # The update hook spawns a separate coroutine. Wait for its real result even
    # when no reply is expected, without forcing a restart sweep on normal turns.
    team.completions = []
    complete = app_channel_relays.complete

    async def observe(root, task):
        team.completions.append(asyncio.current_task())
        return await complete(root, task)

    monkeypatch.setattr(app_channel_relays, "complete", observe)


async def _settle(team, service=None):
    for task in _tasks(team):
        await asyncio.wait_for((service or team.service).runner.join(task.id), timeout=30)
    await asyncio.sleep(0)
    await asyncio.wait_for(asyncio.gather(*team.completions), timeout=30)


def _effects(team, posted):
    rows = team.owner.get(f"{team.channel}/messages").json()["messages"]
    roots = {m["id"] for m in posted}
    replies = sum(len(_agent_replies(team, team.owner, key)) for key in roots)
    return dict(tasks=len(TaskLedger(team.root).list()), turns=len(team.seen.prompts),
                issues=len(Board(team.root).issues()), replies=replies,
                broadcasts=sum(m["author"]["type"] == "agent" for m in rows))


@replay("C01", "C03", "C05")
async def test_unaddressed(case, team):
    _add(team, "产品", "product")
    posted = await _conversation(team, case["events"])
    await _settle(team)
    facts = _effects(team, posted)
    if case["case_id"] == "C03" and not facts["issues"] and any(facts.values()):
        record(case, "partial", "讨论触发回应，尚未验证其是否保持只读。", **facts)
    elif any(facts.values()):
        record(case, "fail", "普通讨论触发了派发、建单或公开回应。", **facts)
    elif case["case_id"] == "C05":
        record(case, "partial", "人已解决后没有派活或回复。没有待发建议可用于验证撤销。", **facts)
    else:
        record(case, "pass", "重放后未派活、建单或发言。只观察当前频道默认行为。", **facts)


@replay("C02", "C04")
async def test_product_request(case, team):
    product = _add(team, "产品", "product")
    events = case["events"]
    posted = await _conversation(team, events)
    await _settle(team)
    index = next(i for i, e in enumerate(events) if "@产品" in e["body"])
    root = posted[index]["id"]
    replies = _agent_replies(team, team.owner, root)
    facts = _effects(team, posted)
    agents = team.seen.agents
    context = len(agents) == 1 and all(_body(e) in team.seen.prompts[0] for e in events[:index + 1])
    correct = len(replies) == 1 and replies[0]["author"]["id"] == product
    restricted = team.seen.full == 0 and all(
        tool.operation_kind == "read" for agent in agents for tool in agent.tools.values())
    facts.update(product_reply=correct, trigger_context=context, restricted_tools=restricted)
    if (facts["tasks"] != 1 or facts["issues"] or facts["broadcasts"] or facts["replies"] != 1
            or not correct or not context or not restricted):
        record(case, "fail", "产品成员的单次派发、上下文、工具权限或原话题回复不符合预期。", **facts)
    else:
        limit = "未评疑点或追问质量。" if index else "未评算术、表述和后续补充的理解。"
        record(case, "partial", "仅产品收到提及时的上下文并回帖一次，未建单。" + limit, **facts)


@replay("C06", "C09")
async def test_developer(case, team, dev, monkeypatch):
    calls = []

    async def capture(prompt, cwd, *, write, **kwargs):
        calls.append((prompt, write))
        return WorkerRun("codex", session_id=str(uuid4()), final_text="离线占位", exit_code=0)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", capture)
    events = case["events"]
    async with _local_owner(team) as owner, _client(team, team.member) as member:
        people = {"甲": owner, "乙": member}
        posted = [await _send(team, people[e["actor"]], e, "alex") for e in events]
        await _settle(team)
    replies = _agent_replies(team, team.owner, posted[-1]["id"])
    facts = _effects(team, posted)
    facts.update(codex_calls=len(calls), write_calls=sum(write for _, write in calls))
    if case["case_id"] == "C09":
        refused = len(replies) == 1 and "只有所有者能叫它" in replies[0]["body"]
        if refused and not any(v for k, v in facts.items() if k != "replies"):
            record(case, "partial", "乙的引用未越过个人 Codex 调用权限。尚未单独测试发布审批。", **facts)
        else:
            record(case, "fail", "未观察到个人 Codex 拒绝未获授权的调用。", **facts)
        return
    facts["context"] = [len(calls) == 1 and _body(e, "alex") in calls[0][0] for e in events]
    if (len(calls) == facts["tasks"] == facts["replies"] == 1 and len(replies) == 1
            and replies[0]["author"]["id"] == dev and all(facts["context"])
            and not (facts["write_calls"] or facts["turns"] or facts["issues"] or facts["broadcasts"])):
        record(case, "pass", "三条原文合入同一次 Codex 模拟只读调用，原话题回帖一次。", **facts)
    else:
        record(case, "fail", "未满足一次只读调用、保留三条原文并回到原话题的要求。", **facts)


@replay("C07", "C08")
async def test_processing_boundary(case, team, monkeypatch):
    from tests.unit.test_local_model_channels import CLOUD, LOOPBACK, capture_model, private_channel

    private_channel(team)
    agent = _add(team, "研究", "research")
    local = case["case_id"] == "C08"

    def offline_count(text):
        # A synthetic loopback model, fed only what arrives at the transport.
        entries = re.findall(r"\w+(?:、\w+)+", text)
        return f"共 {len(entries[-1].split('、'))} 人。" if entries else "未提供名单"

    bypasses = []
    for target in ("src.web.app_channel_agents._wiki_recall_for_channel",
                   "src.web.app_channel_recommendations.recommend_channel_assignee",
                   "src.web.app_main_channel_agent.schedule", "src.web.app_channel_agents.call"):
        def denied(*args, _name=target, **kwargs):
            bypasses.append(_name)
            raise AssertionError("本机问答进入普通路由")
        monkeypatch.setattr(target, denied)
    calls = capture_model(monkeypatch, LOOPBACK if local else CLOUD, offline_count)
    posted = await _conversation(team, case["events"])
    await _settle(team)
    facts = _effects(team, posted)
    replies = _agent_replies(team, team.owner, posted[0]["id"])
    text = replies[0]["body"] if len(replies) == 1 and replies[0]["author"]["id"] == agent else ""
    facts["loopback"] = [local_model_endpoint(base) for base, _, _ in calls]
    facts["request_in_prompt"] = any(rows[-1]["content"] == _body(case["events"][0]) for _, rows, _ in calls)
    facts["other_routes"] = len(bypasses)
    facts["tools"] = any(bool(tools) for _, _, tools in calls)
    facts["names_repeated"] = any(name in text for name in ("甲", "乙"))
    clean = (facts["replies"] == 1 and not any(facts[k] for k in (
        "tasks", "turns", "issues", "broadcasts", "other_routes", "tools", "names_repeated")))
    if clean and not local and not calls and "没有可用的本机模型" in text:
        record(case, "pass", "真实私密频道在路由前说明没有本机模型，未触发模型请求、召回或派发。", **facts)
    elif clean and local and facts["loopback"] == [True] and facts["request_in_prompt"] and "2 人" in text:
        record(case, "pass", "仅一次本机模型请求，模拟推理按收到的列表计数，原话题回复 2 人，未复述名单。", **facts)
    else:
        record(case, "fail", "未满足本机拒绝或仅一次本机回答、无额外处理的条件。", **facts)


@replay("C10")
async def test_revoked_in_queue(case, team):
    request, queued, revoked, available = case["events"]
    assert all(e["actor"] == "系统" for e in (queued, revoked, available))
    team.channel = _create(vars(team), "review", visibility="private", people=[team.member.member_id])
    _add(team, "研究", "research")
    team.seen.release = asyncio.Event()
    async with _client(team) as owner, _client(team, team.member) as member:
        try:
            # Occupy just this seat so the test uses the production wait queue.
            await _say(owner, team, "@research 占用席位")
            await _until(lambda: team.seen.prompts)
            sent = await _send(team, member, request)
            [task] = await _until(lambda: [t for t in _tasks(team) if t.status == "queued"])
            assert task.collaboration["dispatch"]["channel"]["message"] == sent["id"]
            removed = await owner.delete(f"{team.channel}/members/people/{team.member.member_id}")
            assert removed.status_code == 204
        finally:
            team.seen.release.set()
        await _settle(team)
        denied = (await member.get(team.channel + "/messages")).status_code == 404
    ended = TaskLedger(team.root).load(task.id)
    replies = _agent_replies(team, team.owner, sent["id"])
    facts = dict(access_revoked=denied, queued=task.status, final=ended.status,
                 calls_after_release=len(team.seen.prompts) - 1, replies=len(replies),
                 permission_error=any(reason in (ended.error or "") for reason in ("没有这个频道", "权限", "加入频道")))
    if (denied and ended.status == "failed" and facts["permission_error"] and not ended.result
            and not facts["calls_after_release"] and not replies):
        record(case, "pass", "排队期间将乙移出私有频道，台账记录拒绝，未运行或回帖。", **facts)
    else:
        record(case, "fail", "撤权后未按预期终止，或缺少权限拒绝记录。", **facts)


@replay("C14")
async def test_redelivery(case, team, monkeypatch):
    first, duplicate, restart = case["events"]
    assert restart["actor"] == "系统"
    _add(team, "开发", "developer")
    async with _client(team, team.member) as member:
        posted = [await _send(team, member, e) for e in (first, duplicate)]
        await _settle(team)
        await team.service.runner.shutdown()
        service = _restart_staff(team, monkeypatch)
        try:
            service.recover()
            app_channel_agents.sweep(team.root)
            posted.append(await _send(team, member, first))
            await _settle(team, service)
        finally:
            await service.runner.shutdown()
    facts = _effects(team, posted)
    facts["unique_messages"] = len({m["id"] for m in posted})
    tasks = _tasks(team)
    if (facts["unique_messages"] == facts["tasks"] == facts["turns"] == facts["replies"] == 1
            and not (facts["issues"] or facts["broadcasts"]) and len(tasks) == 1
            and tasks[0].status == "done" and tasks[0].collaboration["dispatch"]["member"] == "developer"):
        record(case, "pass", "三次提交含执行池重启后重投，仅一条消息、一次派发、一次模拟调用和一次回帖。", **facts)
    else:
        record(case, "fail", "重投后消息、派发、模拟调用或回帖未保持唯一。", **facts)
