"""成员的早晚报（ADR-032 第 6 步）：到点给每个成员一份，只放进他自己的收件箱，只读他看得到的记录。"""
from datetime import datetime

import pytest

from src.scheduling import member_briefs
from src.scheduling.patrols import PatrolContext
from src.web import app_member_assistant, app_member_briefs
from src.workflow.members import member_inbox
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture

MORNING = datetime(2026, 11, 30, 9, 30).astimezone()
EVENING = datetime(2026, 11, 30, 21, 10).astimezone()
NOON = datetime(2026, 11, 30, 12, 0).astimezone()


@pytest.fixture
def times(monkeypatch):
    monkeypatch.setenv("VORTOONE_ASSISTANT_REPORT_TIMES", "09:00,21:00")
    app_member_briefs.register()
    yield
    app_member_briefs.register()


async def _run(home, now, state):
    async def notify(_text):
        raise AssertionError("成员的早晚报不推给所有者")
    await member_briefs.patrol(PatrolContext(root=home["root"], now=now, notify=notify, state=state))


def _briefs(client, home):
    items = client.get(f"{home['base']}/notifications").json()["items"]
    return [item for item in items if item["latest"].get("text", "").startswith("🗒")]


async def test_each_member_gets_their_own_brief_once_per_slot(home, times):
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    member_inbox.record(home["root"], ana.member_id, key="t1:1:done", text="🧩 你交给 agent 的「整理纪要」交回了汇报。",
                        task="t1", agent=home["staff"]["id"])
    state = {}
    await _run(home, MORNING, state)
    await _run(home, MORNING, state)                                   # 同一个时间槽重跑不重复
    brief, = _briefs(ana, home)
    assert "整理纪要" in brief["latest"]["text"] and brief["latest"]["text"].startswith("🗒 早报")
    assert brief["actors"] == [{"type": "agent", "id": app_member_assistant.agent_id(home["root"], ana.member_id)}]
    assert brief["source"] == {"channelId": app_member_assistant.channel_id(home["root"], ana.member_id)}
    quiet, = _briefs(lee, home)
    assert quiet["latest"]["text"] == "🗒 早报：今天没有需要你处理的事。"
    assert "整理纪要" not in str(lee.get(f"{home['base']}/notifications").json())   # 别人的事不进他的
    owner_items = home["owner"].get(f"{home['base']}/notifications").json()["items"]
    assert not any(item["latest"].get("text", "").startswith("🗒 早报：今天没有") for item in owner_items)


async def test_evening_skips_people_with_nothing_and_off_hours_send_nothing(home, times):
    ana = _join(home)
    await _run(home, NOON, {})
    assert _briefs(ana, home) == []
    await _run(home, EVENING, {})
    assert _briefs(ana, home) == []                                     # 晚报没事就不报


async def test_nothing_happens_without_a_registered_composer(home, monkeypatch):
    monkeypatch.setenv("VORTOONE_ASSISTANT_REPORT_TIMES", "09:00,21:00")
    ana = _join(home)
    member_briefs.set_member_brief_composer(None)
    try:
        await _run(home, MORNING, {})
        assert _briefs(ana, home) == []
    finally:
        app_member_briefs.register()


class _LLM:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls, self.sources = reply, error, [], []

    async def chat(self, messages, **kwargs):
        from src.llm.usage_ledger import _source
        self.calls.append(messages)
        self.sources.append(_source.get())
        if self.error:
            raise self.error
        return {"content": self.reply}


def _with_news(home, member_id):
    member_inbox.record(home["root"], member_id, key="t1:1:done", text="🧩 你交给 agent 的「整理纪要」交回了汇报。",
                        task="t1", agent=home["staff"]["id"])


async def test_the_members_own_assistant_writes_it_and_pays_for_it(home):
    ana = _join(home)
    _with_news(home, ana.member_id)
    llm = _LLM(reply="早上好，纪要整理好了，记得去看看。")
    text = await app_member_briefs.compose(home["root"], ana.member_id, "早报", llm=llm)
    assert text == "🗒 早报\n早上好，纪要整理好了，记得去看看。"
    assert "整理纪要" in llm.calls[0][1]["content"] and llm.sources == [f"personal:{ana.member_id}"]


async def test_model_errors_and_the_monthly_limit_fall_back_to_the_facts(home, monkeypatch):
    ana = _join(home)
    _with_news(home, ana.member_id)
    broken = _LLM(error=RuntimeError("relay down"))
    text = await app_member_briefs.compose(home["root"], ana.member_id, "早报", llm=broken)
    assert text.startswith("🗒 早报\n· ") and "整理纪要" in text

    def over(_root, _member):
        raise ValueError("你这个月的用量到上限了")
    monkeypatch.setattr("src.workflow.usage_month.check_member", over)
    idle = _LLM(reply="不该调用")
    assert (await app_member_briefs.compose(home["root"], ana.member_id, "早报", llm=idle)).startswith("🗒 早报\n· ")
    assert idle.calls == []


async def test_quiet_days_do_not_call_the_model(home):
    ana = _join(home)
    idle = _LLM(reply="不该调用")
    assert await app_member_briefs.compose(home["root"], ana.member_id, "早报", llm=idle) == "🗒 早报：今天没有需要你处理的事。"
    assert await app_member_briefs.compose(home["root"], ana.member_id, "晚报", llm=idle) == ""
    assert idle.calls == []
