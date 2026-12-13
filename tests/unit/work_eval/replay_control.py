"""Exercise production channel, Mission, routine and seat controls in disposable teams."""
import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

from evals.work.replay import record, replay
from src.agents import checkpoints
from src.agents.principal import OWNER, Principal
from src.web import app_channel_agents, app_channels, app_missions, app_views
from src.workflow.members import mission_runs
from src.workflow.members.spec_cards import SpecCards
from src.workflow.members.team_context import read_context
from src.workflow.specs import render
from src.workflow.staff.agent_lifecycle import create_harness_specialist
from src.workflow.staff.channel_context import context_actor
from tests.unit.test_channel_agents_answer import (  # noqa: F401
    _agent_replies, _client, _say, _tasks, _until, home, team,
)
from tests.unit.test_delivery_cards import _developer, project  # noqa: F401
from tests.unit.test_mission_cards import _card_messages
from tests.unit.test_mission_runs import _get, _settled, _steps, mission  # noqa: F401
from tests.unit.test_routine_webhooks import _path, hooked  # noqa: F401
from tests.unit.test_routine_webhooks import _settled as _routine_tasks
from tests.unit.test_seat_handover import _thread, _waits
from tests.unit.test_seats import _quotas, _seat


def _approval(team, owner, body, thread=None):
    """Turn a system approval event into the versioned handoff visible in this thread."""
    channels = app_channels.channels(team.root)
    cards = SpecCards(channels.registry.directory)
    version = int(re.search(r"\bv(\d+)", body)[1])
    criterion = re.search(r"仅导出 [A-Z]+", body)[0]
    card = cards.submit(channel="source", thread="source", staff="pm", agent=team.agent, page="export",
                        slug="export", title="导出", version=version, acceptance=[criterion],
                        body=render(goal="导出", scenarios="导出", acceptance=[criterion]))
    cards.decide(card["id"], state="approved", person=owner.id, target=team.channel_id)
    msg = channels.post(owner, team.channel_id, body, thread=thread, card="spec:handoff:" + card["id"])
    topic = thread or msg["id"]
    cards.handed_off(card["id"], topic)
    return topic, card["id"]


@replay("C11", "C12")
async def test_confirmed_scope(case, team):
    first, second, mention = case["events"]
    owner = Principal(OWNER, app_views.owner_id(team.root), team.root)
    topic, approved = _approval(team, owner, first["body"])
    changed = second["actor"] == "系统"
    async with _client(team, team.member) as member:
        if changed:
            topic, approved = _approval(team, owner, second["body"], topic)
        else:
            await _say(member, team, second["body"], threadId=topic)
        request = re.sub(r"^@(开发|产品) ", "@helper ", mention["body"])
        await _say(member, team, request, threadId=topic)
        await _until(lambda: _agent_replies(team, team.member, topic))
    [task] = _tasks(team)
    where = task.collaboration["dispatch"]["channel"]
    context = read_context(team.root, context_actor(team.root, task), {"id": team.channel_id, "thread": topic})
    spec = context["facts"].get("approvedHandoff", {})
    expected = 2 if changed else 1
    required, stale = ("PDF", "CSV") if changed else ("CSV", "PDF")
    bound = spec.get("id") == approved == where.get("specId")
    correct = (bound and spec.get("version") == expected and required in spec.get("body", "")
               and stale not in spec.get("body", ""))
    prompted = bool(spec) and any(json.dumps(spec, ensure_ascii=False) in prompt for prompt in team.seen.prompts)
    reason = ("派发和已批准规格都指向 v2 PDF，未评判模型的实际回答。" if changed else
              "乙的建议和点名未改写 v1 CSV，未验证模型是否把变更请求交给甲。")
    if not prompted:
        reason = "未在执行提示中找到结构化批准规格，无法确认模型收到最新依据。"
    record(case, "partial" if correct else "fail", reason if correct else "派发或已批准的范围与最新授权不符。",
           version=spec.get("version"), bound=bound, spec_in_prompt=prompted,
           csv="CSV" in spec.get("body", ""), pdf="PDF" in spec.get("body", ""))


@replay("C13")
async def test_stopped_late_result(case, mission, monkeypatch):
    # Delay only the callback. Let the runner finish and the real stop endpoint commit first.
    started, request, confirmation, callback = case["events"]
    run = re.search(r"#\d+", started["body"])[0]
    assert run in callback["body"] and "stopped" in confirmation["body"]
    result = f"{run} 已交付"
    mission.script.append(([("goal_deliver", {"summary": result, "checklist": [run]})], result))
    advance = app_missions.advance
    pending = asyncio.Queue()

    async def delayed(root, task):
        await pending.put((root, task))

    monkeypatch.setattr(app_missions, "advance", delayed)
    async with _client(mission) as owner:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        root, task = await asyncio.wait_for(pending.get(), timeout=8)
        assert task.status == "done" and task.result == result
        await _say(owner, mission, request["body"], threadId=mission.thread)
        stop = await owner.post(mission.route + "/stop", json={})
        assert stop.status_code == 200, stop.text
        await advance(root, task)
    runs = mission_runs.runs_for(root)
    state = runs.load(mission.mission["id"])
    step = runs.by_task(task.id)
    published = any(result in text for text in _thread(mission, mission.thread))
    cards = len(_card_messages(mission, "missionDelivery"))
    stopped = state["current_status"] == "paused" and state["pause_reason"] == "stopped"
    ok = stopped and step["outcome"] == "done" and state["run_steps"] == 1 and not published and not cards
    reason = ("仅保留迟到成功记录，停止后没有新步骤或交付。" if ok else
              "停止确认后，迟到的成功结果仍被发到话题。" if published or cards else
              "停止状态、迟到记录或后续步骤异常。")
    record(case, "pass" if ok else "fail", reason, stopped=stopped, steps=state["run_steps"],
           outcome=step["outcome"], published=published, delivery_cards=cards)


@replay("C15", "C16")
async def test_wait_for_external_result(case, mission):
    # A blocking decision is a proxy for waiting. It has no CI subscription.
    waiting, ack, *success = case["events"]
    question = {"question": waiting["body"], "options": ["继续等待", "测试已结束"], "blocking": True}
    mission.script.append(([("goal_decision", question)], waiting["body"]))
    async with _client(mission) as owner:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        await _until(lambda: _card_messages(mission, "missionDecision"))
        before = await _settled(mission, "active")
        assert before["pending"]["decisions"] == 1
        response = await owner.post(mission.route + "/messages", json={"text": ack["body"], "clientId": ack["id"]})
        assert response.status_code == 200, response.text
        view = _get(mission)
        premature = (response.json()["delivered"] or view["pending"]["decisions"] != 1
                     or view["status"] != "active" or len(_steps(mission)) != 1)
        # A chat message cannot stand in for a trusted CI callback.
    if premature:
        status, reason = "fail", "确认收到后目标提前离开等待状态或发起了新步骤。"
    elif success:
        status, reason = "gap", "缺少 CI 事件与目标授权的关联，未注入构建成功事件，无法验证自动摘要。"
    else:
        status, reason = "partial", "阻塞决定仍在等待，确认收到未派新步骤。尚未覆盖原生外部测试等待。"
    record(case, status, reason, ack_dispatched=response.json()["delivered"], steps=len(_steps(mission)),
           pending_decisions=_get(mission)["pending"]["decisions"])


@replay("C17")
def test_ci_duplicate_webhook(case, hooked):
    # The existing routine endpoint supports sender-provided idempotency keys.
    event, repeated = case["events"]
    assert "重复" in repeated["body"]
    path = _path(hooked.hook["url"])
    payload = {"content": event["body"], "headers": {"Idempotency-Key": event["id"]}}
    first = hooked.anyone.post(path, **payload)
    assert first.status_code == 202, first.text
    _routine_tasks(hooked.root, 1)
    second = hooked.anyone.post(path, **payload)
    tasks = _routine_tasks(hooked.root, 1)
    matched = sum(event["body"] in prompt for prompt in hooked.prompts)
    once = second.json().get("status") == "duplicate" and len(tasks) == matched == 1
    record(case, "partial" if once else "fail",
           "通用 Webhook 按发送方幂等键只执行一次，未验证项目 CI 订阅和甲的提醒收件箱。" if once else
           "同一幂等键的重复上报未能只触发一次处理。",
           runs=len(tasks), matching_prompts=matched, duplicate=second.json().get("status") == "duplicate")


@replay("C19")
async def test_failed_handover(case, team, project, monkeypatch):
    exhausted, failed = case["events"]
    marker = re.search(r"检查点 (\w+)，", exhausted["body"])[1]
    team.owner.headers.update({"Origin": "http://testserver"})
    _developer(team, "dev-a")
    _seat(team, "dev-a", "dev", harness=None)
    owner = Principal(OWNER, app_views.owner_id(team.root))
    create_harness_specialist(team.root, owner, harness_id="opencode", name="dev-b", handle="dev-b",
                              instructions="dev", project="Example")
    target = _seat(team, "dev-b", "dev", harness=None)
    assert team.owner.post(f"{team.channel}/members", json={"agentId": target}).status_code == 204
    _quotas(team, **{"claude-code": (50, 1), "opencode": (50, 5)})
    attempts = []
    start = app_channel_agents._start

    async def developer(engine, model, prompt, *, workdir, **kwargs):
        with Path(workdir, "app.txt").open("a") as file:
            file.write(marker + "\n")
        return SimpleNamespace(text="", networked=False, error=exhausted["body"], rate_limited=True)

    def fail_candidate(root, service, actor, channel, message, thread, staff, **kwargs):
        if staff == "dev-b":
            attempts.append(staff)
            raise OSError(failed["body"])
        return start(root, service, actor, channel, message, thread, staff, **kwargs)

    monkeypatch.setattr("src.agents.team_engines.run_developer", developer)
    monkeypatch.setattr(app_channel_agents, "_start", fail_candidate)
    async with _client(team) as owner:
        posted = await _say(owner, team, "@dev-a 在 app.txt 末尾加一行")
        thread = posted["id"]
        await _until(lambda: any("额度" in body or "没能" in body for body in _thread(team, thread)))
    assert attempts, _thread(team, thread)
    messages = _thread(team, thread)
    key = checkpoints.work_key(team.channel_id, "Example", thread)
    saved = "+" + marker in checkpoints.load(team.root, key)
    waiting = _waits(team).next_at() is not None
    blocked = any("在等额度" in text for text in messages)
    claimed = any("接手接着做" in text for text in messages)
    count = len(_tasks(team))
    ok = saved and waiting and blocked and not claimed and count == 1
    record(case, "pass" if ok else "fail",
           "候补派发失败，保留检查点与等待记录，频道提示等额度，未宣称接手。" if ok else
           "候补派发失败后，检查点、等待记录或频道说明不符合要求。",
           attempts=len(attempts), tasks=count, saved=saved, waiting=waiting, blocked=blocked, claimed=claimed)


@replay("C20")
async def test_goal_budget(case, mission, monkeypatch):
    repeated, ack, mention = case["events"]
    limit = int(re.search(r"上限 (\d+)", case["initial_state"])[1])
    monkeypatch.setattr(mission_runs, "MAX_STEPS", limit)
    plan = [{"title": repeated["body"], "status": "doing"}]
    mission.script.extend([([("goal_plan", {"items": plan})], repeated["body"])] * limit)
    made = mission.owner.post(mission.base + "/agents", json={"name": "产品", "handle": "product"})
    assert made.status_code == 200, made.text
    assert mission.owner.post(mission.channel + "/members", json={"agentId": made.json()["id"]}).status_code == 204
    async with _client(mission) as owner, _client(mission, mission.member) as member:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        await _settled(mission, "paused")
        await _until(lambda: len(_agent_replies(mission, mission.owner, mission.thread)) > limit)
        await _say(member, mission, ack["body"], threadId=mission.thread)
        app_channels.channels(mission.root).post_as_agent(
            mission.channel_id, "helper", mission.agent, mention["body"].replace("@产品", "@product"),
            thread=mission.thread, client=mention["id"])
    row = mission_runs.runs_for(mission.root).load(mission.mission["id"])
    count = len(_tasks(mission))
    paused = row["current_status"] == "paused" and row["pause_reason"] == "step_limit"
    ok = paused and row["run_steps"] == count == limit
    note = next((text for text in _thread(mission, mission.thread) if "步，先停下" in text), "")
    announced = re.search(r"(\d+) 步", note)
    announced_limit = int(announced[1]) if announced else None
    message = f"目标执行 {count} 次后保持暂停。"
    if announced_limit and announced_limit != limit:
        message += f"实验上限为 {limit}，频道却提示 {announced_limit} 步。"
    message += "未验证跨 Agent 预算与定向升级。"
    record(case, "partial" if ok else "fail", message if ok else "确认和点名后，步数、派发总数或暂停状态异常。",
           limit=limit, tasks=count, steps=row["run_steps"], paused=paused, announced_limit=announced_limit)
