"""Exercise the channel delivery → Board → owner decision path with a local fake model."""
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
        for _ in range(2):
            accepted = await owner.post(f"{url}/review", json={**decision, "taskId": second["taskId"], "revision": 2})
            assert accepted.status_code == 200 and accepted.json()["status"] == "done", accepted.text
        assert app_channel_tasks.delivery_work(team.root, next_card)["accepted"]
        assert (await owner.get(f"{team.channel}/delivery-cards/{next_card}")).json()["canPublish"]
        assert not (await owner.get(delivery_url)).json()["canPublish"]
        assert not app_channel_tasks.delivery_work(team.root, card)["accepted"]
        assert app_channel_tasks.attach_channel_delivery(team.root, second_run, next_card)["accepted"]
        assert TaskLedger(team.root).load(second_run.id).collaboration["review"] != "accepted"
        assert len(alex.calls) == 2 and len(Board(team.root).issues()) == 1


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
        assert not app_channel_tasks.delivery_work(team.root, card)["accepted"]
