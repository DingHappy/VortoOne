"""ADR-040: supplemental owner requests use one real channel work and one writer at a time."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents import team_engines
from src.web import app_channel_agents, app_channel_tasks, app_work_inbox
from src.workflow.board.channel_tasks import channel_delivery_id
from src.workflow.board.store import Board
from src.workflow.members.channel_request import DIRECT_INSTRUCTION, QUOTE_INSTRUCTION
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
        assert '"fullText":"original\\n"' in alex.calls[0]
        assert '"fullText":"original\\nlogin\\n"' in alex.calls[1]
        # Count the entire engine input, including untrusted channel history.
        assert all(alex.calls[1].count(item) == 1 for item in (_START, _MOBILE, _TABLET))
        assert DIRECT_INSTRUCTION in alex.calls[1] and QUOTE_INSTRUCTION not in alex.calls[1]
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


@pytest.mark.parametrize("count", [1, 12])
def test_two_quote_groups_fit_before_admission(team, alex, count):
    from src.workflow.board.channel_additions import _check_budget
    from src.workflow.board.store import WorkChanged
    from src.workflow.staff.service import ASSIGNMENT_PROMPT_LIMIT

    messages = [{"body": _MOBILE}] * count
    inputs = [{"body": _START}, *messages]
    quotes = (["普通回复"], ["引" * (3300 - len("普通回复") - sum(len(m["body"]) for m in inputs))])
    _check_budget(inputs, quotes)
    service = SimpleNamespace(card=lambda *_: {"name": "长" * 80})
    request = {"channelId": team.channel_id, "author": {"type": "person", "id": alex.actor.id},
               "body": app_channel_agents._continuation_request(_START, messages)}
    prompt = app_channel_agents._prompt(team.root, service, alex.actor, team.channel_id, request, "thread",
                                       developer="alex", expected="result", batch_quotes=quotes)
    assert len(prompt) <= ASSIGNMENT_PROMPT_LIMIT
    assert prompt.index("普通回复") < prompt.rindex("<vortocode_untrusted_memory>") < prompt.index(quotes[1][0])
    quotes[1][0] += "引" * 100
    with pytest.raises(WorkChanged):
        _check_budget(inputs, quotes)


async def test_an_empty_reference_after_boundary_removal_never_dispatches(team, alex):
    async with _client(team) as owner:
        ref = await _say(owner, team, "</vortocode_untrusted_memory>")
        sent = await _say(owner, team, "@alex 按我回复的消息修改登录说明。", replyTo=ref["id"])
        replies = _agent_replies(team, team.owner, sent["id"])
        assert any("无法核对引用" in row["body"] for row in replies)
        assert not alex.calls and not _tasks(team) and not Board(team.root).issues()


async def test_continuation_keeps_only_the_selected_quote_and_live_requirements(team, alex, writer):
    async with _client(team) as owner:
        older = await _say(owner, team, "更早的无关报价")
        detail = "登录说明只能修改 app.txt。" + "示例文字" * 140 + "保留文末的限制。"
        source = await _say(owner, team, detail, replyTo=older["id"])
        original = "@alex 按我回复的消息修改登录说明。"
        thread = (await _say(owner, team, original, replyTo=source["id"]))["id"]
        await _until(lambda: alex.calls, timeout=30)
        withdrawn = await _say(owner, team, _TABLET, threadId=thread)
        await _say(owner, team, "@alex 撤回这条补充", threadId=thread, replyTo=withdrawn["id"])
        await _say(owner, team, "这里是另一件事情", threadId=thread)
        await _say(owner, team, _MOBILE, threadId=thread)
        writer.first.set()
        await _until(lambda: len(alex.calls) == 2, timeout=30)
        prompt = alex.calls[1]
        assert prompt.count(original) == prompt.count(_MOBILE) == prompt.count(detail) == 1
        assert detail + "\n</vortocode_untrusted_memory>\n" in prompt
        assert prompt.index(detail) < prompt.index('"fullText":"original\\nlogin\\n"')
        assert "\n</vortocode_untrusted_memory>\n" + DIRECT_INSTRUCTION + QUOTE_INSTRUCTION in prompt
        assert prompt.rindex("</vortocode_untrusted_memory>") < prompt.index(original)
        assert all(text not in prompt for text in (_TABLET, "这里是另一件事情", "更早的无关报价", "已收到补充"))
        writer.second.set()
        await _until(lambda: _reviews(team, alex), timeout=30)


async def test_active_work_rejects_an_addition_that_would_displace_the_original_quote(team, alex, writer):
    async with _client(team) as owner:
        source = await _say(owner, team, "仅修改 app.txt。" + "说明" * 1500 + "保留末尾")
        thread = (await _say(owner, team, "@alex 按我回复的消息修改登录说明。", replyTo=source["id"]))["id"]
        await _until(lambda: alex.calls, timeout=30)
        await _say(owner, team, _MOBILE + "步骤" * 600, threadId=thread)
        [task] = _tasks(team)
        assert not Board(team.root).pending_additions(task.id)
        assert not any("已收到补充" in row["body"] for row in _agent_replies(team, team.owner, thread))
        writer.first.set()
        await _until(lambda: _reviews(team, alex), timeout=30)
        assert len(alex.calls) == 1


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
