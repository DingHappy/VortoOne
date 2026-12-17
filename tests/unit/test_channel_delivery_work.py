"""Exercise the channel delivery → Board → owner decision path with a local fake model."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents.principal import OWNER, Principal
from src.web import app_channel_tasks, app_views, app_work_inbox
from src.workflow.board.store import Board
from src.workflow.staff.agent_lifecycle import create_personal_codex
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_channel_agents_answer import (  # noqa: F401
    _agent_replies, _client, _say, _tasks, _until, home, team,
)
from tests.unit.test_delivery_cards import project  # noqa: F401


@pytest.fixture
def alex(team, project, monkeypatch, isolated_personal_codex_git):
    isolated_personal_codex_git.write_text("[user]\n\tname = fixture\n\temail = fixture@example.invalid\n")
    monkeypatch.setattr("src.agents.external_workers.personal_codex_status", lambda: "ready")
    monkeypatch.setattr("src.agents.team_delivery._verify_command", lambda *_: None)
    team.owner.headers.update({"Origin": "http://testserver"})
    actor = Principal(OWNER, app_views.owner_id(team.root), team.root)
    handle = create_personal_codex(team.root, actor, name="Alex", handle="alex", project="Example")
    agent = app_views.member_agent_id(team.root, handle)
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent}).status_code == 204
    calls = []

    async def developer(engine, model, prompt, *, workdir, **kwargs):
        calls.append(prompt)
        path = Path(workdir, "app.txt")
        path.write_text(path.read_text() + f"round {len(calls)}\n")
        return SimpleNamespace(text="已提交代码", networked=False, error="")

    monkeypatch.setattr("src.agents.team_engines.run_developer", developer)
    return SimpleNamespace(actor=actor, agent=agent, calls=calls)


async def _deliver(client, team, text, *, thread=None):
    request = await _say(client, team, f"@alex {text}", **({"threadId": thread} if thread else {}))

    def reply():
        for row in _agent_replies(team, team.owner, thread or request["id"]):
            meta = row.get("meta") or {}
            if meta.get("replyTo") == request["id"] and meta.get("specCard"):
                return meta["specCard"]["id"]
    delivery_id = await _until(reply)
    task = next(t for t in _tasks(team) if t.collaboration["dispatch"].get("source") == "staff"
                and t.collaboration["dispatch"]["channel"]["message"] == request["id"])
    return request, task, delivery_id


async def test_channel_delivery_owner_review_is_versioned_and_never_executes_again(team, alex):
    async with _client(team) as owner, _client(team, team.member) as member:
        first, run, card = await _deliver(owner, team, "第一版")
        work = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        assert work and work["current"] and not work["accepted"] and work["state"] == "in_review"
        assert app_channel_tasks.attach_channel_delivery(team.root, run, card) == work
        url = f"{team.base}/issues/{work['issueId']}"
        detail = f"{team.base}/issues/by-number/{work['issueNumber']}"
        issue = (await owner.get(detail)).json()
        assert issue["assignee"] == {"type": "agent", "id": alex.agent}
        assert work["title"] == issue["title"]
        assert issue["audience"] == {"mode": "people", "userIds": [], "channelId": team.channel_id}
        assert issue["source"]["messageId"] == first["id"]
        dispatch = issue["channelDispatch"]
        assert dispatch["taskId"] != run.id and dispatch["channelDeliveryId"] == card
        assert dispatch["canAccept"] is True and dispatch["canRequestChanges"] is False
        assert dispatch["revision"] == work["revision"] == 1
        delivery_url = f"{team.channel}/delivery-cards/{card}"
        assert (await owner.get(delivery_url)).json()["work"] == work
        assert (await owner.post(f"{delivery_url}/publish")).status_code == 403
        decision = {"action": "accept", "taskId": dispatch["taskId"], "revision": 1}
        assert (await member.post(f"{url}/review", json=decision)).status_code == 403
        assert (await owner.patch(url, json={"status": "done"})).status_code == 400
        assert (await owner.post(f"{url}/review", json={**decision, "action": "rework", "note": "改动"})).status_code == 403

        _, second_run, next_card = await _deliver(owner, team, "第二版", thread=first["id"])
        latest = await _until(lambda: app_channel_tasks.delivery_work(team.root, next_card))
        assert latest["issueId"] == work["issueId"] and latest["revision"] == 2
        assert not app_channel_tasks.delivery_work(team.root, card)["current"]
        assert (await owner.post(f"{url}/review", json=decision)).status_code == 409
        second = (await owner.get(detail)).json()["channelDispatch"]
        assert second["revision"] == 2 and second["channelDeliveryId"] == next_card and second["canAccept"]
        assert second["history"][0]["channelDeliveryId"] == card
        [pending] = [i for i in app_work_inbox.items(team.root, alex.actor) if i["kind"] == "work_review"]
        assert pending["source"]["revision"] == 2 and pending["allowedActions"] == ["accept"]
        [listed] = (await owner.get(f"{team.channel}/board")).json()["items"]
        assert listed["issueId"] == work["issueId"] and listed["state"] == "in_review"
        assert listed["deliveryRevision"] == 2 and listed["reviewHint"] == "yours"
        [visible] = (await member.get(f"{team.channel}/board")).json()["items"]
        assert visible["deliveryRevision"] == 2 and "reviewHint" not in visible
        for _ in range(2):
            accepted = await owner.post(f"{url}/review", json={**decision, "taskId": second["taskId"], "revision": 2})
            assert accepted.status_code == 200 and accepted.json()["status"] == "done", accepted.text
        assert app_channel_tasks.delivery_work(team.root, next_card)["accepted"]
        [closed] = (await owner.get(f"{team.channel}/board")).json()["items"]
        assert "deliveryRevision" not in closed and "reviewHint" not in closed
        assert (await owner.get(f"{team.channel}/delivery-cards/{next_card}")).json()["canPublish"]
        assert not (await owner.get(delivery_url)).json()["canPublish"]
        assert not app_channel_tasks.delivery_work(team.root, card)["accepted"]
        assert app_channel_tasks.attach_channel_delivery(team.root, second_run, next_card)["accepted"]
        assert TaskLedger(team.root).load(second_run.id).collaboration["review"] != "accepted"
        assert len(alex.calls) == 2 and len(Board(team.root).issues()) == 1


async def test_board_hint_waits_for_supplements_without_exposing_review_details(team, alex, monkeypatch):
    from tests.unit.test_channel_addition_recovery import _pause_after_delivery

    # The helper keeps additions held through later completion callbacks while both viewers' boards are read.
    async with _client(team) as owner, _client(team, team.member) as member:
        _, _, _, issue, _ = await _pause_after_delivery(team, owner, monkeypatch)
        detail = f"{team.base}/issues/by-number/{issue['number']}"
        review = (await owner.get(detail)).json()["channelDispatch"]
        assert review.get("pendingAdditions") and not review.get("canAccept")
        [row] = (await owner.get(f"{team.channel}/board")).json()["items"]
        assert row["deliveryRevision"] == review["revision"] and row["reviewHint"] == "updating"
        assert "canAccept" not in row and "taskId" not in row and "channelDeliveryId" not in row
        [other] = (await member.get(f"{team.channel}/board")).json()["items"]
        assert "reviewHint" not in other


async def test_unavailable_review_basis_keeps_channel_board_neutral(team, alex, monkeypatch):
    async with _client(team) as owner, _client(team, team.member) as member:
        _, _, card = await _deliver(owner, team, "第一版")
        await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        checked = []

        def unavailable(*args):
            checked.append(True)
            raise OSError("private diagnostic")

        monkeypatch.setattr("src.workflow.board.channel_tasks.require_review_basis", unavailable)
        for client in member, owner:
            [row] = (await client.get(f"{team.channel}/board")).json()["items"]
            assert row["deliveryRevision"] == 1 and "reviewHint" not in row
            assert "private diagnostic" not in str(row)
        assert checked == [True]  # Only the actual reviewer needs the evidence lookup.


async def test_channel_delivery_replay_and_independent_topics(team, alex, monkeypatch):
    async with _client(team) as owner:
        with monkeypatch.context() as patch:
            # A pre-upgrade run never created a native session directory. Model it at
            # launch so a late delivery callback cannot see a different lookup result.
            patch.setattr("src.workflow.staff.codex_channel_sessions.ChannelCodexSession", lambda *_: None)
            _, run, card = await _deliver(owner, team, "旧任务")
            assert app_channel_tasks.attach_channel_delivery(team.root, run, card) is None
            assert not Board(team.root).issues()
        _, other, new = await _deliver(owner, team, "独立任务")
        assert app_channel_tasks.attach_channel_delivery(team.root, other, card) is None
        created = await _until(lambda: app_channel_tasks.delivery_work(team.root, new))
        assert created and created["revision"] == 1
        assert (await owner.delete(f"{team.base}/issues/{created['issueId']}")).status_code == 204
        assert app_channel_tasks.attach_channel_delivery(team.root, other, new) is None
        assert not Board(team.root).issues() and len(alex.calls) == 2


async def test_interrupted_channel_review_recovers_once_and_rechecks_authority(team, alex, monkeypatch):
    from src.memory import team_memory
    from src.web import app_channel_agents

    failed = []

    def interrupt(*args):
        failed.append(True)
        raise OSError("interrupted after saving the review task")

    async with _client(team) as owner:
        with monkeypatch.context() as patch:
            patch.setattr(Board, "attach_channel_review", interrupt)
            _, run, card = await _deliver(owner, team, "改动")
            await _until(lambda: failed)
            assert not Board(team.root).issues()
        app_channel_agents.deliver(team.root, run)
        work = app_channel_tasks.delivery_work(team.root, card)
        assert work and work["revision"] == 1 and len(alex.calls) == 1
        assert len(_tasks(team)) == 2  # exactly one execution and one non-executable review
        detail = f"{team.base}/issues/by-number/{work['issueNumber']}"
        review = f"{team.base}/issues/{work['issueId']}/review"
        task_id = (await owner.get(detail)).json()["channelDispatch"]["taskId"]
        team_memory.share(team.root, "product", "已更新的团队依据", "owner")
        decision = {"action": "accept", "revision": 1, "taskId": task_id}
        assert (await owner.post(review, json=decision)).status_code == 409
        assert (await owner.get(detail)).json()["channelDispatch"]["basisChanged"]
        [listed] = (await owner.get(f"{team.channel}/board")).json()["items"]
        assert listed["deliveryRevision"] == 1 and listed["reviewHint"] == "changed"
        assert not app_channel_tasks.delivery_work(team.root, card)["accepted"]


async def test_owner_development_request_is_visible_during_execution_and_reuses_the_review(team, alex, monkeypatch):
    from src.agents import team_engines
    from src.web import app_channel_agents, app_channels
    from src.workflow.board.channel_deliveries import intake_work, register_intake

    board = Board(team.root)
    developer = team_engines.run_developer
    release = asyncio.Event()

    async def wait(*args, **kwargs):
        await asyncio.wait_for(release.wait(), timeout=15)
        return await developer(*args, **kwargs)

    monkeypatch.setattr(team_engines, "run_developer", wait)
    async with _client(team) as owner:
        first = await _say(owner, team, "@alex 请补一条切换 Codex 模型的回归测试。只改 app.txt")
        [issue] = board.issues()
        assert issue["status"] == "in_progress" and issue["title"] == "补一条切换 Codex 模型的回归测试"
        assert issue["source"]["messageId"] == first["id"] and "只改 app.txt" in issue["description"]
        detail = f"{team.base}/issues/by-number/{issue['number']}"
        url = f"{team.base}/issues/{issue['id']}"
        state = (await owner.get(detail)).json()["channelDispatch"]
        [run] = _tasks(team)
        assert state["taskId"] == run.id and state["state"] == "in_progress" and not state.get("canAccept")
        assert (await owner.patch(url, json={"status": "done"})).status_code == 400
        assert state["projectWork"]["issueNumber"] == issue["number"]
        [live] = (await owner.get(f"{team.channel}/active-runs")).json()["runs"]
        assert live["projectWork"]["issueNumber"] == issue["number"]
        assert live["projectWork"]["phase"] in {"queued", "preparing", "working"}
        from src.web.app_channel_board import private_work_signals
        row = {**issue, **issue["source"]}
        [visible] = private_work_signals(team.root, alex.actor, alex.agent, [row])
        assert visible["phase"] in {"queued", "preparing", "working"} and "review" not in visible
        assert "phase" not in row
        assert private_work_signals(team.root, alex.actor, "someone-else", [row]) == [row]
        changed = {**row, "messageId": "different-source"}
        assert private_work_signals(team.root, alex.actor, alex.agent, [changed]) == [changed]
        pointer = intake_work(team.root, run.id, team.channel_id)
        assert pointer["issueId"] == issue["id"] and pointer["issueNumber"] == issue["number"]
        assert intake_work(team.root, run.id, "other") is None
        assert register_intake(team.root, run.id, actor=alex.actor, service=app_channels.channels(team.root),
                               agent_id=app_views.member_agent_id,
                               mentions=app_channel_agents._MENTION.findall) == pointer
        [listed] = (await owner.get(f"{team.channel}/board")).json()["items"]
        assert listed["issueId"] == issue["id"] and listed["state"] == "in_progress"
        release.set()
        await _until(lambda: board.issue(issue["id"])["status"] == "in_review", timeout=30)
        v1 = (await owner.get(detail)).json()["channelDispatch"]
        assert v1["canAccept"] and v1["revision"] == 1 and v1["taskId"] != run.id

        release.clear()
        await _say(owner, team, "@alex Please add one more case.", threadId=first["id"])
        [second] = board.issues()
        assert second["id"] == issue["id"] and second["status"] == "in_progress"
        assert not app_channel_tasks.delivery_work(team.root, v1["channelDeliveryId"])["current"]
        assert not any(
            item["kind"] == "work_review" for item in app_work_inbox.items(team.root, alex.actor))
        stale = {"action": "accept", "taskId": v1["taskId"], "revision": 1}
        assert (await owner.post(f"{url}/review", json=stale)).status_code == 409
        app_channel_agents.deliver(team.root, TaskLedger(team.root).load(run.id))
        assert board.issue(issue["id"])["status"] == "in_progress"
        release.set()
        await _until(lambda: board.issue(issue["id"])["status"] == "in_review", timeout=30)
        v2 = (await owner.get(detail)).json()["channelDispatch"]
        assert v2["canAccept"] and v2["revision"] == 2
        assert v2["history"][0]["channelDeliveryId"] == v1["channelDeliveryId"]
        assert len(board.issues()) == 1 and len(alex.calls) == 2


async def test_consultations_stay_in_chat_and_failed_work_can_continue_without_duplicates(team, alex, monkeypatch):
    from src.agents import team_engines
    from src.workflow.board.channel_deliveries import intake_work

    board = Board(team.root)
    developer = team_engines.run_developer

    async def no_patch(*args, **kwargs):
        return SimpleNamespace(text="目前无法定位到该处。", networked=False, error="")

    monkeypatch.setattr(team_engines, "run_developer", no_patch)
    async with _client(team) as owner:
        question = await _say(owner, team, "@alex 修改测试应该怎么做？只分析，不改代码。")
        await _until(lambda: _agent_replies(team, team.owner, question["id"]), timeout=30)
        assert not board.issues()
        assert not app_work_inbox.items(team.root, alex.actor)
        first = await _say(owner, team, "@alex 修复切换问题")
        [issue] = board.issues()
        run = board.message_task(issue["id"])["task_id"]
        await _until(lambda: intake_work(team.root, run, team.channel_id)["state"] == "failed", timeout=30)
        from src.web.app_channel_board import private_work_signals
        failed = board.issue(issue["id"])
        [visible] = private_work_signals(team.root, alex.actor, alex.agent, [{**failed, **failed["source"]}])
        assert visible["phase"] in {"unchanged", "failed"} and "review" not in visible
        assert board.issue(issue["id"])["status"] == "todo"
        assert board.message_task(issue["id"])["state"] == "failed"
        [stop] = app_work_inbox.items(team.root, alex.actor)
        [answer] = _agent_replies(team, team.owner, first["id"])
        assert stop["kind"] == "work_blocked" and stop["waiting"] and not stop["allowedActions"]
        assert stop["source"] == {"channelId": team.channel_id, "threadId": first["id"], "messageId": answer["id"],
                                  "issueId": issue["id"], "issueNumber": issue["number"], "allowResume": True}
        assert "没有文件改动" in stop["latest"]["text"] and "无法定位" not in str(stop)
        assert app_work_inbox.items(team.root, alex.actor) == [stop]
        monkeypatch.setattr(team_engines, "run_developer", developer)
        _, _, card = await _deliver(owner, team, "请修改 app.txt", thread=first["id"])
        latest = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        assert latest["issueId"] == issue["id"] and latest["revision"] == 1
        assert not board.blocked_intakes(alex.actor.id)
        assert [n["kind"] for n in app_work_inbox.items(team.root, alex.actor)] == ["work_review"]
        monkeypatch.setattr(team_engines, "run_developer", no_patch)
        await _say(owner, team, "@alex 新增一个用例", threadId=first["id"])
        await _until(lambda: app_channel_tasks.delivery_work(team.root, card)["current"], timeout=30)
        assert board.issue(issue["id"])["status"] == "in_review"
        assert len(board.issues()) == 1 and len(alex.calls) == 1
        assert not app_channel_tasks.delivery_work(team.root, card)["accepted"]
        assert len(board.channel_delivery_history(issue["id"], 10)) == 1
        [revision] = app_work_inbox.items(team.root, alex.actor)
        assert revision["kind"] == "work_blocked" and revision["id"] != stop["id"]
        assert "上一版" in revision["latest"]["text"] and revision["source"]["messageId"] != answer["id"]
        restored = board.issue(issue["id"])
        [visible] = private_work_signals(team.root, alex.actor, alex.agent, [{**restored, **restored["source"]}])
        assert visible["phase"] == "unchanged" and "review" not in visible
        assert (await owner.post(f"{team.base}/threads/{first['id']}/archive", json={})).status_code == 200
        assert not app_work_inbox.items(team.root, alex.actor)


@pytest.mark.parametrize(("request_text", "early"), [
    ("@alex 请补充频道任务进度的回归测试。只改 frontend/tests/channel-project-progress.test.ts，不要改其他文件。", True),
    ("@alex 在 app.txt 末尾加一行，其他不变", True),
    ("@alex 修改测试应该怎么做？", False),
    ("@alex 新增这个功能，先不要改代码，只讨论", False),
    ("@alex 解释一下为什么失败。", False),
    ("@alex Please add a test. Do not modify other files.", True),
    ("@alex Add a test? Let's discuss this first.", False),
])
def test_only_clear_development_requests_get_early_work(request_text, early):
    from src.workflow.board.channel_deliveries import _asks_for_change

    assert _asks_for_change(request_text) is early


async def test_deleted_running_work_cannot_be_recreated_by_a_late_delivery(team, alex, monkeypatch):
    from src.agents import team_engines
    from src.workflow.board.channel_deliveries import intake_work

    release = asyncio.Event()
    developer = team_engines.run_developer

    async def wait(*args, **kwargs):
        await asyncio.wait_for(release.wait(), timeout=15)
        return await developer(*args, **kwargs)

    monkeypatch.setattr(team_engines, "run_developer", wait)
    async with _client(team) as owner:
        message = await _say(owner, team, "@alex 修改 app.txt")
        board = Board(team.root)
        [issue] = board.issues()
        try:
            assert (await owner.delete(f"{team.base}/issues/{issue['id']}")).status_code == 204
        finally:
            release.set()
        [reply] = await _until(lambda: _agent_replies(team, team.owner, message["id"]), timeout=30)
        card = reply["meta"]["specCard"]["id"]
        [run] = _tasks(team)
        assert app_channel_tasks.attach_channel_delivery(team.root, run, card) is None
        assert not Board(team.root).issues() and not intake_work(team.root, run.id, team.channel_id)
        assert not (await owner.get(f"{team.channel}/delivery-cards/{card}")).json()["canPublish"]


async def test_channel_quota_resume_reopens_only_the_original_work(team, alex, monkeypatch):
    import time

    from src.agents import team_engines
    from src.web import app_seat_handover
    from tests.unit.test_seat_handover import _recovered, _waits

    board = Board(team.root)
    developer = team_engines.run_developer

    async def limited(*args, **kwargs):
        return SimpleNamespace(text="", networked=False, error="usage limit reached", rate_limited=True)

    async with _client(team) as owner:
        monkeypatch.setattr(team_engines, "run_developer", limited)
        await _say(owner, team, "@alex 修改 app.txt")
        [issue] = board.issues()
        await _until(lambda: _waits(team).next_at(), timeout=30)
        assert board.message_task(issue["id"])["state"] == "failed"
        assert not app_work_inbox.items(team.root, alex.actor)  # Seat handover already owns this wait.
        monkeypatch.setattr(team_engines, "run_developer", developer)
        _recovered(team)
        app_seat_handover.wake(team.root, now=time.time() + 4000)
        assert board.message_task(issue["id"])["state"] == "in_progress"
        await _until(lambda: board.issue(issue["id"])["status"] == "in_review", timeout=30)
        assert len(board.issues()) == 1 and len(alex.calls) == 1


async def test_quota_recovery_preserves_the_previous_revision_and_checkpoint(team, alex, project, monkeypatch):
    import time

    from src.agents import team_engines
    from src.web import app_seat_handover
    from tests.unit.test_delivery_cards import git
    from tests.unit.test_seat_handover import _recovered, _waits

    developer = team_engines.run_developer
    board = Board(team.root)

    async def limited(*args, workdir, **kwargs):
        path = Path(workdir, "app.txt")
        path.write_text(path.read_text() + "partial\n")
        return SimpleNamespace(text="", networked=False, error="usage limit reached", rate_limited=True)

    async with _client(team) as owner:
        first, _, card = await _deliver(owner, team, "请修改 app.txt")
        v1 = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        monkeypatch.setattr(team_engines, "run_developer", limited)
        await _say(owner, team, "@alex 请再添加一行", threadId=first["id"])
        await _until(lambda: _waits(team).next_at(), timeout=30)
        assert app_channel_tasks.delivery_work(team.root, card)["current"]
        monkeypatch.setattr(team_engines, "run_developer", developer)
        _recovered(team)
        app_seat_handover.wake(team.root, now=time.time() + 4000)
        assert board.issue(v1["issueId"])["status"] == "in_progress"
        await _until(lambda: board.issue(v1["issueId"])["status"] == "in_review", timeout=30)
        assert len(board.issues()) == 1 and board.message_task(v1["issueId"])["revision"] == 2
        row = next(t for t in _tasks(team) if t.collaboration["round"] == 2)
        head = row.collaboration["delivery"]["head"]
        assert git(project, "show", f"{head}:app.txt") == "original\nround 1\npartial\nround 2"
