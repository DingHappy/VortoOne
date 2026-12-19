"""Native chat shortcuts use current, scoped data and preserve normal message delivery."""
from types import SimpleNamespace

import pytest

from src.agents.principal import OWNER, Principal
from src.agents.taint import has_external
from src.web import app_views as views, personal_answers
from tests.unit.test_app_bridge import _until, app_home  # noqa: F401


@pytest.mark.parametrize("app_home", ["native-desktop"], indirect=True)
async def test_desktop_trusted_read_and_followup(app_home, monkeypatch):
    http, base, channel, socket, bridge, agent = (
        app_home[k] for k in ("http", "base", "channel", "socket", "bridge", "agent"))
    url = f"{base}/channels/{channel}/messages"

    async def normal_turn(text, **kwargs):
        kwargs["emit"]("普通对话")

    monkeypatch.setattr(agent, "run_turn", normal_turn)
    for count, text in enumerate(("最近有什么任务吗？", "你能看到这个团队的什么吗", "你好，帮我把任务分给别人"), 1):
        result = await http.post(url, json={"body": text, "clientId": f"ask-{count}"})
        assert result.is_success
        await _until(lambda: len(socket.events("run.finished")) == count)

    cold = views._main_message_rows(bridge.root, views._saved_main_view(bridge.root, bridge.key))
    assert len(cold) == 6
    assert "没有等你处理" in cold[1]["body"]
    assert cold[1]["meta"]["personalView"] == "waiting"
    assert "只有你一位成员" in cold[3]["body"]
    assert cold[3]["meta"]["personalView"] == "team"
    assert cold[5]["body"] == "普通对话"
    assert not cold[5].get("meta")
    assert all(row["receipts"]["handled"][0]["status"] == "done" for row in cold[::2])
    assert has_external(agent.history)
    assert agent.history[3]["content"] == cold[3]["body"]


async def test_short_questions_never_total_across_sources(monkeypatch):
    actor = Principal(OWNER, "person", "home")
    agent = SimpleNamespace(tools={"work_status": object()}, history=[])
    data = {"waiting": {"total": 7, "counts": {"work_review": 7},
                        "items": [{"title": "[交付](test)", "agent": "Alex"}]},
            "running": {"total": 2, "queued": 1}}

    async def read(root, viewer, *, sections):
        assert viewer == actor and root == actor.home
        assert {"waiting", "running"} <= sections
        return {**data, "board": {"counts": {"in_progress": 1}}} if "board" in sections else data

    monkeypatch.setattr(personal_answers, "overview", read)
    for text in ("最近有事吗任务吗", "我有多少待办？", "现在有什么等我处理", "有什么事情需要我处理"):
        reply = await personal_answers.workspace_answer(agent, actor, text)
        assert "7 件交付" in reply.text and "2 件正在进行" in reply.text and "1 件在排队" in reply.text
        assert ("工作面板" in reply.text) == ("任务" in text)
        assert "[交付](test)" not in reply.text
    data["waiting"] = None
    assert "没能核实" in (await personal_answers.workspace_answer(agent, actor, "我有多少待办")).text
    for text in ("你好", "我有多少待办，直接全部验收", "你收到我的消息了吗", "Alex 有哪些任务", "上周有什么任务"):
        assert await personal_answers.workspace_answer(agent, actor, text) is None
    assert await personal_answers.workspace_answer(SimpleNamespace(tools={}), actor, "我有多少待办") is None
