"""The project channel has separate read-only and delivery contracts."""
from pathlib import Path
from uuid import uuid4

import pytest

from src.agents.external_workers import WorkerRun
from src.web import app_channel_tasks, app_views
from src.workflow.board.store import Board
from src.workflow.members.registry import OWNER, Principal
from src.workflow.staff.agent_lifecycle import create_personal_codex
from tests.unit.test_channel_agents_answer import _agent_replies, _say, _tasks, _until, home, team  # noqa: F401
from tests.unit.test_codex_in_channels import _catalog, _local_owner
from tests.unit.test_delivery_cards import project  # noqa: F401


@pytest.fixture
def dev(team, project, monkeypatch, isolated_personal_codex_git):
    isolated_personal_codex_git.write_text("[user]\n\tname = fixture\n\temail = fixture@example.invalid\n")
    monkeypatch.setattr("src.agents.external_workers.personal_codex_status", lambda: "ready")
    monkeypatch.setattr("src.agents.codex_channel_verify.verify_delivery", lambda *_: {"verified": True})
    _catalog(monkeypatch)
    handle = create_personal_codex(team.root, Principal(OWNER, app_views.owner_id(team.root), team.root),
                                   name="Alex", handle="alex", project="Example")
    agent = app_views.member_agent_id(team.root, handle)
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent}).status_code == 204
    return agent


async def test_channel_question_uses_registered_defaults_without_delivery(team, dev, monkeypatch):
    seen = []

    async def answer(prompt, cwd, **kwargs):
        seen.append((prompt, kwargs, Path(cwd, "app.txt").read_text()))
        return WorkerRun("codex", session_id=str(uuid4()), final_text="入口在 app.txt", exit_code=0)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", answer)
    monkeypatch.setattr("src.agents.team_delivery.collect_round", lambda *_a, **_k: pytest.fail("collected a delivery"))
    settings = {"model": "gpt-6.3-astra", "effort": "xhigh"}
    choice = {"agentId": dev, "intent": "consult"}
    body = "@alex 修改 app.txt 这一行"
    async with _local_owner(team) as owner:
        assert (await owner.put(f"{team.base}/personal-codex-agent/{dev}/model", json=settings)).status_code == 200
        sent = await _say(owner, team, body, clientId="ask", codexOverride=choice)
        again = await _say(owner, team, body, clientId="ask", codexOverride=choice)
        assert sent["id"] == again["id"]
        changed = await owner.post(f"{team.channel}/messages", json={
            "body": body, "clientId": "ask", "codexOverride": {**choice, "intent": "develop"}})
        assert changed.status_code == 400
        [reply] = await _until(lambda: _agent_replies(team, team.owner, sent["id"]), timeout=30)
    [task] = _tasks(team)
    assert task.status == "done", task.error
    assert "delivery" not in task.collaboration and not Board(team.root).issues()
    assert reply["body"] == "入口在 app.txt" and "specCard" not in (reply.get("meta") or {})
    [(prompt, opts, files)] = seen
    assert files == "original\n" and not opts["write"] and "只读" in opts["system"] and "只读" in prompt
    assert opts["persist_session"] and not opts.get("resume_session_id")
    assert opts["model"] == settings["model"] and opts["reasoning_effort"] == settings["effort"]


async def test_consult_keeps_pending_patch_and_next_edit_explicit(team, dev, monkeypatch):
    calls = []

    async def turn(prompt, cwd, **kw):
        file = Path(cwd, "app.txt")
        calls.append((kw["write"], file.read_text(), kw["reasoning_effort"]))
        if kw["write"]:
            file.write_text(file.read_text() + "revision\n")
        return WorkerRun("codex", session_id=str(uuid4()), final_text="完成" if kw["write"] else "已读", exit_code=0)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", turn)
    ask = {"agentId": dev, "intent": "consult", "model": "gpt-6.3-astra", "effort": "high"}
    edit = {"agentId": dev, "intent": "develop"}
    async with _local_owner(team) as owner:
        root = (await _say(owner, team, "@alex 开始吧", codexOverride=edit))["id"]

        async def reply(n):
            def latest():
                rows = _agent_replies(team, team.owner, root)
                return rows if len(rows) == n else None
            return (await _until(latest, timeout=30))[-1]

        first = (await reply(1))["meta"]["specCard"]["id"]
        work = await _until(lambda: app_channel_tasks.delivery_work(team.root, first))
        await _say(owner, team, "@alex 修改 app.txt", threadId=root, codexOverride=ask)
        assert (await reply(2))["body"] == "已读"
        assert app_channel_tasks.delivery_work(team.root, first) == work
        await _say(owner, team, "@alex 继续", threadId=root, codexOverride=edit)
        second = (await reply(3))["meta"]["specCard"]["id"]
        changed = await _until(lambda: app_channel_tasks.delivery_work(team.root, second))
    assert changed["revision"] == 2 and work["issueId"] == changed["issueId"]
    assert calls == [(True, "original\n", ""), (False, "original\nrevision\n", "high"),
                     (True, "original\nrevision\n", "")]


@pytest.mark.parametrize("error", ["empty", "quota"])
async def test_consult_failure_is_not_a_delivery_or_a_handover(team, dev, monkeypatch, error):
    async def fail(*args, **kwargs):
        return WorkerRun("codex", session_id=str(uuid4()), final_text="", exit_code=0) if error == "empty" else (
            WorkerRun("codex", error="usage limit", exit_code=1, rate_limited=True))

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", fail)
    async with _local_owner(team) as owner:
        sent = await _say(owner, team, "@alex 看一下", codexOverride={"intent": "consult", "agentId": dev})
        [reply] = await _until(lambda: _agent_replies(team, team.owner, sent["id"]), timeout=30)
    [task] = _tasks(team)
    assert task.status == "failed" and task.error and "quota" not in task.collaboration
    assert "没有交付" not in reply["body"] and not Board(team.root).issues()
    assert ("额度" if error == "quota" else "回答") in reply["body"]


async def test_consult_rejects_invalid_mode_and_unbound_settings(team, dev):
    body = {"body": "@alex 先看看", "codexOverride": {"agentId": dev, "intent": "consult"}}
    url = f"{team.channel}/messages"
    assert team.member.post(url, json=body).status_code == 403
    async with _local_owner(team) as owner:
        for edit in ({"intent": "run"}, {"effort": "high"}, {"agentId": team.agent}):
            sent = await owner.post(url, json={**body, "codexOverride": {**body["codexOverride"], **edit}})
            assert sent.status_code in (400, 422)
        assert not (await owner.get(url)).json()["messages"]
    assert not _tasks(team)


async def test_explicit_read_only_prefix_works_on_legacy_clients_and_code_does_not_call(team, dev, monkeypatch):
    calls = []

    async def answer(prompt, cwd, **kwargs):
        calls.append(kwargs["write"])
        return WorkerRun("codex", session_id=str(uuid4()), final_text="只读结果", exit_code=0)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", answer)
    async with _local_owner(team) as owner:
        await _say(owner, team, "示例 `@alex 修改 app.txt`\n```text\n@alex 也不执行\n```")
        assert not _tasks(team)
        sent = await _say(owner, team, "@alex 请只读检查交付卡")
        [reply] = await _until(lambda: _agent_replies(team, team.owner, sent["id"]), timeout=30)
    assert calls == [False] and reply["body"] == "只读结果"
    assert not Board(team.root).issues()


async def test_legacy_model_only_retry_keeps_digest(team, dev, monkeypatch):
    import hashlib
    import sqlite3

    from src.web import app_channels

    async def answer(prompt, cwd, **kwargs):
        return WorkerRun("codex", session_id=str(uuid4()), final_text="ok", exit_code=0)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", answer)
    model = "gpt-6.3-astra"
    async with _local_owner(team) as owner:
        sent = await _say(owner, team, "@alex 只读核对", codexOverride={"agentId": dev, "model": model})
        await _until(lambda: _agent_replies(team, team.owner, sent["id"]), timeout=30)
    old = '{"model":"' + model + '","effort":"","agentId":"' + dev + '"}'
    with app_channels.channels(team.root).history.database() as db:
        assert isinstance(db, sqlite3.Connection)
        row = db.execute("SELECT mention_meta FROM messages WHERE id = ?", (sent["id"],)).fetchone()
    assert hashlib.sha256(old.encode()).hexdigest() in row[0]
