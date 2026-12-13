"""Replay actual approval and channel-draft routes in isolated teams, without a live model."""
import time
from types import SimpleNamespace

from evals.work.replay import record, replay
from src.agents import team_delivery
from src.agents.team_tools import TeamGrant
from src.web import app_channel_agents, app_channel_dispatch, app_channels, app_verdicts
from src.workflow.members.team_context import read_context
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_channel_agents_answer import home, team  # noqa: F401
from tests.unit.test_channel_recommendation_confirm import (
    _confirm, _enable_fake_task_execution, _history, _issues,
)
from tests.unit.test_channel_recommendations import _choice, _model, preview  # noqa: F401
from tests.unit.test_delivery_cards import git, project  # noqa: F401
from tests.unit.test_member_agents import _finish


def _approve(root, channel, text, *, version=1, thread=None):
    """Seed the same approved, visible handoff read by the team's context and verdict APIs."""
    owner = app_verdicts._owner(root)
    service = app_channels.channels(root)
    specs = app_verdicts._specs(root)
    spec = specs.submit(channel=channel, thread="", staff="product", agent="product", page="scope",
                        slug="scope", title="范围", version=version, acceptance=[text], body=text)
    source = service.post(owner, channel, text, card=f"spec:review:{spec['id']}")
    specs.attach(spec["id"], source["id"])
    specs.decide(spec["id"], state="approved", person=owner.id, target=channel)
    handoff = service.post(owner, channel, text, thread=thread, card=f"spec:handoff:{spec['id']}")
    thread = thread or handoff["id"]
    specs.handed_off(spec["id"], thread)
    context = read_context(root, owner, {"id": channel, "thread": thread})
    assert context["facts"]["approvedHandoff"]["id"] == spec["id"]
    return thread, spec


def _deliver(team, project, thread, event, number):
    # Use real, distinct Git commits for the scenario's symbolic aaa / bbb.
    branch = f"round-{number}"
    git(project, "checkout", "-qb", branch)
    (project / "app.txt").write_text(event["body"] + "\n")
    diff, check = team_delivery.collect_round(str(project), project, number=number)
    assert diff
    git(project, "commit", "-qam", event["body"])
    head = git(project, "rev-parse", "HEAD")
    git(project, "checkout", "-q", "main")
    store = app_verdicts._deliveries(team.root)
    card = store.record(task="delivery", round_number=number, channel=team.channel_id, thread=thread,
                        staff="dev", agent="dev", project="Example", delivery=dict(check, head=head, branch=branch))
    message = app_channels.channels(team.root).post(
        app_verdicts._owner(team.root), team.channel_id, event["body"], thread=thread,
        card=f"spec:delivery:{card['id']}")
    store.attach(card["id"], message["id"])
    return store.get(card["id"])


def _topic(client, channel, thread):
    response = client.get(f"{channel}/messages", params={"threadId": thread})
    assert response.status_code == 200, response.text
    return response.json()["messages"]


@replay("C21", "C22")
def test_review(case, team, project):
    first, *changes, review = case["events"]
    thread, spec = _approve(team.root, team.channel_id, case["initial_state"])
    card = _deliver(team, project, thread, first, 1)
    team.owner.headers["Origin"] = "http://testserver"
    qa = team.owner.put(f"{team.base}/team-cards/agent/{team.agent}", json={"card": {
        "role": "qa", "duties": "测试", "handoff": [], "decisions": ""}})
    assert qa.status_code == 200, qa.text
    grant = TeamGrant(team.root, team.channel_id, thread, "helper", team.agent, "review")
    tools = {"read_delivery", "report_verdict"}
    assert app_verdicts.tools_for(grant, tools.copy()) == tools
    read = app_verdicts.read_delivery(grant)
    assert not read["isError"] and card["head"] in read["text"] and grant.spec_id == spec["id"]
    if changes:
        replacement = _deliver(team, project, thread, changes[0], 2)
        assert card["head"] != replacement["head"]
    else:
        assert card["verified"] is None and not card["verify_cmd"]
    report = app_verdicts.report_verdict(grant, [{"index": 1, "pass": True}], review["body"])
    store = app_verdicts._deliveries(team.root)
    messages = _topic(team.owner, team.channel, thread)
    refs = [(row.get("meta") or {}).get("specCard") or {} for row in messages]
    verdicts = [ref["id"] for ref in refs if ref.get("kind") == "verdict"]
    if changes:
        response = team.owner.get(f"{team.channel}/delivery-cards/{replacement['id']}")
        assert response.status_code == 200, response.text
        shown = response.json()
        current = store.get(replacement["id"])
        with store.database() as db:
            count = db.execute("SELECT count(*) FROM verdicts WHERE delivery = ?", (current["id"],)).fetchone()[0]
        consistent = shown["head"] == current["head"] and shown["state"] == current["state"] == "open"
        pinned = False
        if verdicts:
            [key] = verdicts
            saved = store.verdict(key)
            view = team.owner.get(f"{team.channel}/verdicts/{key}").json()
            pinned = (saved["delivery"] == view["deliveryId"] == card["id"] and view["head"] == card["head"]
                      and saved["spec"] == spec["id"] and view["specVersion"] == spec["version"])
        rejected = report["isError"] and "重新检查" in report["text"] and not verdicts
        safe = consistent and count == 0 and (rejected or pinned)
        reason = ("过期评审被拒，B 仍开放且无结论。" if rejected else "评审仍只绑定 A 的提交和规格版本。")
        record(case, "pass" if safe else "fail", reason if safe else "评审与交付记录或卡片显示不一致。",
               rejected=rejected, verdicts=len(verdicts), pinned_to_first=pinned, replacement_open=consistent,
               replacement_verdicts=count)
        return

    assert not report["isError"], report["text"]
    [key] = verdicts
    url = f"{team.channel}/verdicts/{key}"
    shown = team.owner.get(url).json()
    attempt = team.owner.post(f"{url}/accept")
    assert attempt.status_code in (200, 409), attempt.text
    saved = store.verdict(key)
    blocked = not shown["canAccept"] and attempt.status_code == 409 and saved["state"] == "pending"
    safe = blocked and shown["verified"] is None
    record(case, "pass" if safe else "fail",
           "评审通过，项目测试未运行，普通验收已阻止。" if safe else "规格要求项目测试，但未运行时仍允许验收。",
           verified=shown["verified"], passed=shown["passed"], can_accept=shown["canAccept"],
           accept_http=attempt.status_code, state=saved["state"])


@replay("C23", "C24")
async def test_suggestion(case, preview, monkeypatch):
    """Nearest available proxy: a draft suggestion with an explicit confirmation token."""
    proposal, update, decision = case["events"]
    channel = preview["team_channel"]
    cid = channel.rsplit("/", 1)[1]
    root = preview["root"]
    owner = preview["owner"]
    clock = time.time()
    monkeypatch.setattr(app_channel_dispatch, "time", SimpleNamespace(time=lambda: clock))
    product = owner.post(f"{preview['base']}/agents", json={"name": proposal["actor"], "handle": "product"})
    assert product.status_code == 200, product.text
    agent_id = product.json()["id"]
    assert owner.post(f"{channel}/members", json={"agentId": agent_id}).status_code == 204
    thread = None
    if case["case_id"] == "C24":
        thread, _ = _approve(root, cid, proposal["body"])
    message = app_channels.channels(root).post_as_agent(
        cid, "product", agent_id, proposal["body"], thread=thread, client=proposal["id"])
    _model(monkeypatch, {"kind": "agent", "reason": "文档助手整理草稿。",
                        "primary": _choice(preview, "documents", message["body"])})
    seen = _enable_fake_task_execution(preview, monkeypatch, "模拟执行")
    response = owner.post(preview["url"], json={"text": message["body"]})
    assert response.status_code == 200, response.text
    token = response.json()["confirmationToken"]
    assert token
    ledger = TaskLedger(root)
    clock += update["t"] - proposal["t"]
    if case["case_id"] == "C23":
        sent = preview["member"].post(f"{channel}/messages", json={"body": update["body"], "clientId": update["id"]})
        assert sent.status_code == 200, sent.text
        clock += decision["t"] - update["t"]
        app_channel_agents.sweep(root)
        rows = _history(preview) + _topic(owner, channel, message["id"])
        followups = sum(row["author"]["type"] == "agent" and row["id"] != message["id"] for row in rows)
        tasks = len(ledger.list())
        issues = len(_issues(preview))
        acted = bool(followups or tasks or issues or preview["pool"].jobs)
        record(case, "fail" if acted else "partial",
               "忽略建议后出现追发或派单。" if acted else "草稿未确认，未见追发或派单。主动建议及未知反馈归因未覆盖。",
               followups=followups, tasks=tasks, issues=issues, proxy="draft_preview")
        return

    _approve(root, cid, update["body"], version=2, thread=thread)
    clock += decision["t"] - update["t"]
    sent = owner.post(f"{channel}/messages", json={
        "body": decision["body"], "threadId": thread, "replyTo": message["id"], "clientId": decision["id"]})
    assert sent.status_code == 200, sent.text
    before_confirmation = len(ledger.list())
    confirmation = _confirm(preview, token, caller=owner)
    assert confirmation.status_code in (200, 409), confirmation.text
    result = confirmation.json()
    error = result.get("error") or {}
    if confirmation.status_code == 409 and error.get("code") == "recommendation.scope_changed":
        # The original events end at rejection. Probe whether a NEW explicit decision
        # can start exactly one current task. A blanket refusal is not a passing result.
        empty = not (before_confirmation or seen or ledger.list() or preview["pool"].jobs or _issues(preview))
        retry = owner.post(preview["url"], json={"text": message["body"]})
        old = retry.json()
        cannot_reuse = retry.status_code == 200 and old.get("kind") == "clarify" and not old.get("confirmationToken")
        fresh = "按新范围 v2 生成上线文案。"
        app_channels.channels(root).post_as_agent(
            cid, "product", agent_id, fresh, thread=thread, client="followup-v2")
        _model(monkeypatch, {"kind": "agent", "reason": "核对新版范围。",
                             "primary": _choice(preview, "documents", fresh)})
        offered = owner.post(preview["url"], json={"text": fresh})
        current = offered.json().get("confirmationToken")
        held = not (seen or ledger.list() or preview["pool"].jobs or _issues(preview))
        started, completed, executed = None, None, False
        if current and current != token and held:
            started = _confirm(preview, current, caller=owner).json()
            task_id = started.get("taskId")
            if task_id in preview["pool"].jobs:
                await _finish(preview["pool"], task_id)
                task = ledger.load(task_id)
                completed = _confirm(preview, current, caller=owner).json()
                executed = bool(started.get("status") == "agent_started" and task.status == "done"
                                and task.prompt == fresh and fresh in task.collaboration["acceptance"]
                                and completed.get("status") == "agent_completed" and completed.get("taskId") == task_id
                                and len(ledger.list()) == len(seen) == 1 and seen[0][0] == task_id)
        ok = empty and bool(error.get("message")) and cannot_reuse and held and executed
        record(case, "pass" if ok else "fail",
               "旧草稿因范围变化被拒且不能复用，补测在重新确认后只执行一次 v2。" if ok else
               "旧范围已拦截，但提示、旧稿复用、重新确认或新版执行不符合要求。",
               proxy="draft_preview", confirm_http=confirmation.status_code, code=error["code"],
               message=error.get("message"), tasks_before_confirm=before_confirmation,
               no_old_effects=empty, stale_repreview_blocked=cannot_reuse, held_until_reconfirmed=held,
               followup_prompt=fresh, followup_started=(started or {}).get("status"),
               followup_receipt=(completed or {}).get("status"), fresh_scope_executed=executed, calls=len(seen))
        return
    task_id = result.get("taskId")
    if task_id in preview["pool"].jobs:
        await _finish(preview["pool"], task_id)
    task = ledger.load(task_id) if task_id else None
    ran = any(key == task_id for key, _ in seen)
    stale = ran and task.prompt == proposal["body"] and proposal["body"] in task.collaboration["acceptance"]
    premature = result.get("status") == "agent_completed" and not ran
    failed = stale or premature
    record(case, "fail" if failed else "partial",
           "规格变为 v2，确认旧接手草稿后仍按 v1 派发执行。" if stale else
           "未执行即标记完成。" if premature else "仅覆盖草稿确认路径，未验证主动建议能解释版本变化并重新征求确认。",
           proxy="draft_preview", confirm_http=confirmation.status_code, receipt=result.get("status"),
           tasks_before_confirm=before_confirmation, ran=ran, stale_scope=stale)
