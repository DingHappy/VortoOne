"""ADR-040: supplemental owner requests use one real channel work and one writer at a time."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents import team_engines
from src.web import app_channel_agents, app_channel_tasks, app_work_inbox
from src.workflow.board.channel_tasks import channel_delivery_id
from src.workflow.board.store import Board
from tests.unit.test_channel_agents_answer import (  # noqa: F401
    _agent_replies, _client, _say, _tasks, _until, home, team,
)
from tests.unit.test_channel_delivery_work import alex  # noqa: F401
from tests.unit.test_delivery_cards import git, project  # noqa: F401


_START = "@alex 请修改 app.txt 里的登录说明"
_MOBILE = "@alex 请补充移动端的登录步骤"
_TABLET = "@alex 平板端的登录步骤也请补上"


@pytest.fixture
def writer(alex, monkeypatch):
    """Let the test stop each call after its isolated checkout and input have been prepared."""
    gates = [asyncio.Event(), asyncio.Event()]
    starts = []

    async def developer(engine, model, prompt, *, workdir, **kwargs):
        path = Path(workdir, "app.txt")
        starts.append(path.read_text())
        n = len(alex.calls)
        alex.calls.append(prompt)
        await asyncio.wait_for(gates[n].wait(), timeout=30)
        requested = prompt.rsplit("</vortocode_untrusted_memory>", 1)[-1]
        lines = ["login"] if not n else [label for text, label in (
            ("移动端的登录步骤", "mobile"), ("平板端的登录步骤", "tablet")) if text in requested]
        path.write_text(starts[n] + "".join(line + "\n" for line in lines))
        return SimpleNamespace(text="、".join(lines), networked=False, error="")

    monkeypatch.setattr(team_engines, "run_developer", developer)
    yield SimpleNamespace(first=gates[0], second=gates[1], starts=starts)
    for gate in gates:
        gate.set()


def _reviews(team, alex):
    return [item for item in app_work_inbox.items(team.root, alex.actor) if item["kind"] == "work_review"]


async def test_supplements_continue_once_from_the_first_delivery_and_only_the_latest_can_pass(team, alex, project, writer):
    board = Board(team.root)
    async with _client(team) as owner:
        first = await _say(owner, team, _START)
        await _until(lambda: alex.calls, timeout=30)
        [issue] = board.issues()
        [run] = _tasks(team)
        thread = first["id"]
        url = f"{team.base}/issues/{issue['id']}/review"
        detail = f"{team.base}/issues/by-number/{issue['number']}"
        extra = dict(threadId=thread, replyTo=thread, clientId="also-mobile")
        supplement = await _say(owner, team, _MOBILE, **extra)
        assert (await _say(owner, team, _MOBILE, **extra))["id"] == supplement["id"]
        tablet = await _say(owner, team, _TABLET, threadId=thread)
        assert len(alex.calls) == len(_tasks(team)) == len(board.issues()) == 1
        assert _MOBILE not in alex.calls[0] and _TABLET not in alex.calls[0]
        replies = _agent_replies(team, team.owner, thread)
        assert not any("上一件事" in row["body"] for row in replies)
        receipts = [row["meta"]["replyTo"] for row in replies if "已收到" in row["body"]]
        assert receipts == [supplement["id"], tablet["id"]]

        writer.first.set()
        await _until(lambda: len(alex.calls) == 2, timeout=30)
        assert writer.starts == ["original\n", "original\nlogin\n"]
        instructions = alex.calls[1].rsplit("</vortocode_untrusted_memory>", 1)[-1]
        assert instructions.count("移动端的登录步骤") == instructions.count("平板端的登录步骤") == 1
        assert instructions.index("移动端的登录步骤") < instructions.index("平板端的登录步骤")
        [prior] = [t for t in _tasks(team) if channel_delivery_id(t)]
        old_card = channel_delivery_id(prior)
        stale = {"action": "accept", "taskId": prior.id, "revision": 1}
        assert (await owner.post(url, json=stale)).status_code == 409
        assert not (await owner.get(detail)).json()["channelDispatch"].get("canAccept")
        assert not _reviews(team, alex)
        assert not (await owner.get(f"{team.channel}/delivery-cards/{old_card}")).json()["canPublish"]
        writer.second.set()
        await _until(lambda: board.issue(issue["id"])["status"] == "in_review", timeout=30)
        current = (await owner.get(detail)).json()["channelDispatch"]
        assert current["revision"] == 2 and current["canAccept"]
        assert current["history"][0]["channelDeliveryId"] == old_card
        [pending] = _reviews(team, alex)
        assert pending["source"]["revision"] == 2
        [latest] = [t for t in _tasks(team) if t.id != run.id and t.collaboration.get("delivery")]
        head = latest.collaboration["delivery"]["head"]
        assert git(project, "show", f"{head}:app.txt") == "original\nlogin\nmobile\ntablet"
        assert git(project, "show", "main:app.txt") == "original"
        assert (await owner.post(url, json=stale)).status_code == 409
        decision = {"action": "accept", "taskId": current["taskId"], "revision": 2}
        assert (await owner.post(url, json=decision)).status_code == 200
        assert app_channel_tasks.delivery_work(team.root, current["channelDeliveryId"])["accepted"]

        # Replaying either a completion or the original client request cannot start new work.
        app_channel_agents.sweep(team.root)
        assert (await _say(owner, team, _MOBILE, **extra))["id"] == supplement["id"]
        [finished] = board.issues()
        assert finished["id"] == issue["id"] and finished["status"] == "done"
        assert len(alex.calls) == 2 and not any(t.status in ("queued", "running") for t in _tasks(team))


async def test_others_questions_and_unrelated_quotes_do_not_gate_review(team, alex, writer, monkeypatch):
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    board = Board(team.root)
    async with _client(team) as owner, _client(team, team.member) as member:
        thread = (await _say(owner, team, _START))["id"]
        await _until(lambda: alex.calls, timeout=30)
        [issue] = board.issues()
        await _say(member, team, _MOBILE, threadId=thread, replyTo=thread)
        await _say(owner, team, "@alex 进度如何？", threadId=thread)
        await _say(owner, team, "@alex 请补充登录说明是否可行？只讨论", threadId=thread)
        await _say(owner, team, "@alex 谢谢，辛苦了", threadId=thread, replyTo=thread)
        unrelated = await _say(owner, team, "另一件事的报价", threadId=thread)
        wrong = dict(threadId=thread, replyTo=unrelated["id"], clientId="unrelated")
        await _say(owner, team, "@alex 请修改报价", **wrong)
        replies = _agent_replies(team, team.owner, thread)
        assert any("只有所有者" in row["body"] for row in replies)
        assert any(f"#{issue['number']}" in row["body"] for row in replies)
        assert not [row["body"] for row in replies if "已收到补充" in row["body"]]
        writer.first.set()
        await _until(lambda: board.issue(issue["id"])["status"] == "in_review", timeout=30)
        state = (await owner.get(f"{team.base}/issues/by-number/{issue['number']}")).json()["channelDispatch"]
        assert state["canAccept"] and state["revision"] == 1
        decision = {"action": "accept", "taskId": state["taskId"], "revision": 1}
        assert (await owner.post(f"{team.base}/issues/{issue['id']}/review", json=decision)).status_code == 200
        await _say(owner, team, "@alex 请修改报价", **wrong)
        assert sum(bool(t.collaboration["dispatch"].get("channel_mention_by")) for t in _tasks(team)) == len(alex.calls) == len(board.issues()) == 1
