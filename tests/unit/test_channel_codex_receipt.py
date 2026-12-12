"""Shared channel responses can contain a task link, never a local native session or its patch."""
from uuid import uuid4

import pytest

from src.web import app_channel_tasks, app_deliveries
from src.workflow.staff import codex_channel_sessions as links
from tests.unit.test_channel_agents_answer import _client, home, team  # noqa: F401
from tests.unit.test_delivery_cards import git, project  # noqa: F401


@pytest.mark.asyncio
async def test_codex_delivery_proof_is_local_scoped_and_independent_of_checked_out_branch(team, project, monkeypatch):
    team.owner.headers.update({"Origin": "http://testserver"})
    parent = git(project, "rev-parse", "HEAD")
    (project / "app.txt").write_text("isolated-patch-text\n")
    git(project, "commit", "-qam", f"个人 Codex 本地交付\n\nVortoOne-Codex-Base: {parent}")
    head = git(project, "rev-parse", "HEAD")
    git(project, "branch", "vorto/team-dev", head)
    (project / "app.txt").write_text("later-unrelated-content\n")
    git(project, "commit", "-qam", "unrelated")
    store = app_deliveries._store(team.root)
    card = store.record(task="task-channel-test", round_number=1, channel=team.channel_id, thread="topic",
                        staff="dev", agent=team.agent, project="Example",
                        delivery={"branch": "vorto/team-dev", "files": ["app.txt"], "head": head,
                                  "verified": False, "verify_cmd": "node --test", "verify_output": "1 failed"})
    store.attach(card["id"], "posted")
    url = f"{team.channel}/delivery-cards/{card['id']}"
    proof = {"taskId": card["task"], "round": 1, "agent": "dev", "project": "Example",
             "channelId": team.channel_id, "thread": "topic", "threadId": str(uuid4()), "head": head,
             "model": "example", "reasoningEffort": "high", "unexpected": "never-show"}
    monkeypatch.setattr(links, "has_channel_session", lambda root, task_id: True)
    monkeypatch.setattr(links, "session_for_task", lambda root, task_id: proof)
    work = {"issueNumber": 7, "issueId": "issue", "revision": 1, "current": True,
            "accepted": False, "state": "in_review"}
    monkeypatch.setattr(app_channel_tasks, "delivery_work", lambda root, card_id: None)
    async with _client(team) as owner, _client(team, team.member) as member:
        assert (await owner.get(url)).json()["awaitingReview"]
        assert (await owner.post(url + "/publish")).status_code == 403
        monkeypatch.setattr(app_channel_tasks, "delivery_work", lambda root, card_id: work)
        for client in (owner, member):
            shared = await client.get(url)
            assert shared.json()["work"] == work and shared.json()["canPublish"] is False
            assert proof["threadId"] not in shared.text and "isolated-patch-text" not in shared.text
        assert (await owner.post(url + "/publish")).status_code == 403
        assert (await member.get(url + "/codex-session")).status_code in (403, 404)
        monkeypatch.setattr("src.web.routers.app_api._common._local_personal_codex_owner", lambda *_: False)
        assert (await owner.get(url + "/codex-session")).status_code == 403
        monkeypatch.setattr("src.web.routers.app_api._common._local_personal_codex_owner", lambda *_: True)
        response = await owner.get(url + "/codex-session")
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["threadId"] == proof["threadId"] and response.json()["base"] == parent
        assert "+isolated-patch-text" in response.json()["patch"] and "later-unrelated-content" not in response.text
        assert response.json()["files"] == ["app.txt"] and response.json()["verified"] is False
        assert response.json()["verifyCommand"] == "node --test" and response.json()["verifyOutput"] == "1 failed"
        assert "never-show" not in response.text
        for key in ("round", "head", "project", "thread", "agent", "channelId", "taskId"):
            original, proof[key] = proof[key], "changed"
            assert (await owner.get(url + "/codex-session")).status_code == 404
            proof[key] = original
        work.update(accepted=True, state="done")
        assert (await owner.get(url)).json()["canPublish"] is True
        work["current"] = False
        assert (await owner.get(url)).json()["canPublish"] is False
