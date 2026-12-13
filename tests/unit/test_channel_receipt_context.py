"""The history supplied to a new Codex edit may shorten only its own verified system receipt."""
import pytest

from src.agents import team_delivery
from src.web import app_channel_agents as agents, app_channel_tasks, app_channels
from tests.unit.test_channel_delivery_work import (  # noqa: F401
    _agent_replies, _client, _deliver, _say, _until, alex, home, project, team,
)


async def test_same_work_reuses_only_system_receipt_and_keeps_human_copy(team, alex):
    async with _client(team) as owner:
        first, original, card = await _deliver(owner, team, "请修改 app.txt，保留原始约束")
        work = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        [reply] = _agent_replies(team, team.owner, first["id"])
        body = reply["body"]
        await _say(owner, team, "我引用原文 " + body, threadId=first["id"])
        _, next_run, new_card = await _deliver(owner, team, "请继续修改 app.txt，保留行尾", thread=first["id"])
        latest = await _until(lambda: app_channel_tasks.delivery_work(team.root, new_card))

    assert work["issueId"] == latest["issueId"] and latest["revision"] == 2
    delivery = original.collaboration["delivery"]
    note = "已提交代码"
    short = team_delivery.describe(delivery, "Example", compact=True)
    assert len(short) < len(body) and "上版提交" in short
    assert "改动文件（1）：app.txt" in short and "验证：没跑" in short
    for prompt in (next_run.prompt, alex.calls[-1]):
        assert agents.clean(note + " " + short, 500) in prompt
        assert agents.clean("我引用原文 " + body, 500) in prompt
        assert prompt.count("【交付】分支") == 1
        assert "保留原始约束" in prompt and "保留行尾" in prompt
    assert _agent_replies(team, team.owner, first["id"])[0]["body"] == body == original.result


@pytest.mark.parametrize("verified", [True, False, None])
def test_compact_receipt_keeps_files_verification_and_blockers(verified):
    item = dict(branch="private", base="b" * 40, head="a" * 40, continues="previous", files=["a.py", "b.py"],
                verified=verified, verify_cmd="pytest", verify_output="fixture missing",
                preexisting_failures=4, flaky=1)
    full = team_delivery.describe(item, "Example")
    short = team_delivery.describe(item, "Example", compact=True)
    assert "private" not in short and "previous" not in short
    assert "未推送、未合并" in short and "a" * 12 in short
    assert full[full.index("改动文件"):] == short[short.index("改动文件"):]
    assert ("fixture missing" in short) is (verified is not True)


async def test_quotes_consults_and_unverifiable_receipts_keep_original_history(team, alex, monkeypatch):
    async with _client(team) as owner:
        first, _, card = await _deliver(owner, team, "请修改 app.txt")
        work = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        [reply] = _agent_replies(team, team.owner, first["id"])
        source = await _say(owner, team, "下一轮", threadId=first["id"])
        selected = await _say(owner, team, "引用", threadId=first["id"], replyTo=reply["id"])

    service = app_channels.channels(team.root)

    def render(message=source, *, expected="result", body="@alex 请继续修改 app.txt"):
        return agents._prompt(team.root, service, alex.actor, team.channel_id, {**message, "body": body},
                              first["id"], developer="alex", agent_id=alex.agent, expected=expected)

    original = agents.clean(reply["body"], 500)
    assert "上版提交" in render()
    assert reply["body"] in render(selected, body="@alex 请按这条消息修改 app.txt")
    assert original in render(selected)
    assert original in render(expected="answer", body="@alex 上一版改了什么？")
    assert original in render(expected="open")
    with monkeypatch.context() as patch:
        patch.setattr("src.workflow.board.channel_deliveries.delivery_work", lambda *_: {**work, "current": False})
        assert original in render()
    with monkeypatch.context() as patch:
        patch.setattr("src.workflow.board.channel_deliveries._owner_project", lambda *_, **kw: None)
        assert original in render()

    def history(replacement):
        monkeypatch.setattr(service, "messages", lambda *a, **kw: [first, replacement])
        return render()

    assert original in history({**reply, "body": "不能略过的说明 " + reply["body"]})
    assert original in history({**reply, "id": "wrong-message"})
    assert original in history({**reply, "author": first["author"]})
    assert original in history({**reply, "meta": {}})


async def test_history_budget_never_recovers_a_truncated_or_omitted_receipt(team, alex, monkeypatch):
    from src.web import app_deliveries

    async with _client(team) as owner:
        first, _, card = await _deliver(owner, team, "请修改 app.txt")
        await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        [reply] = _agent_replies(team, team.owner, first["id"])
        source = await _say(owner, team, "下一轮", threadId=first["id"])

    service = app_channels.channels(team.root)
    rows = [first, {**reply, "body": "x" * 500 + reply["body"]}]
    monkeypatch.setattr(service, "messages", lambda *a, **kw: rows)
    monkeypatch.setattr(app_deliveries, "_store", lambda *_: pytest.fail("ineligible receipt read"))

    def render(padding=0):
        request = {**source, "body": "@alex 请继续修改 app.txt " + "y" * padding}
        return agents._prompt(team.root, service, alex.actor, team.channel_id, request, first["id"],
                              developer="alex", agent_id=alex.agent, expected="result")

    truncated = render()
    assert "x" * 500 in truncated and "已提交代码" not in truncated
    rows[1] = reply
    assert "已提交代码" not in render(3650)
    rows.extend({**first, "id": str(i), "body": "z" * 500} for i in range(6))
    long_history = render()
    assert "z" * 500 in long_history and "已提交代码" not in long_history
