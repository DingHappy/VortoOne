"""A normal channel task can continue on its original topic after delivery."""
import asyncio

import pytest

from src.web import app_channel_relay_decision, app_channel_relays, app_channels
from src.workflow.members.channel_relays import ChannelRelays
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_channel_agents_answer import _client, _say, _until, team  # noqa: F401
from tests.unit.test_member_agents import home  # noqa: F401


@pytest.mark.parametrize("mode", ["handoff", "complete", "disabled", "permission_changed", "unavailable"])
async def test_channel_continuation_starts_from_normal_mention(team, monkeypatch, mode):
    from src.agents import staff
    from src.agents.agent_loop import MainAgent

    progress = []
    note_suggestions = []
    finished_decision = asyncio.Event()
    build_staff_member = staff.build_staff_member

    def build_member(*args, **kwargs):
        note_suggestions.append(kwargs.get("allow_note_suggestions", True))
        return build_staff_member(*args, **kwargs)

    async def model(self, prompt, **_kwargs):
        progress.append(prompt)
        if len(progress) == 1:
            return "调研交付：会议室需要预约和取消。"
        return "需求交付：用户可预约并取消会议室。"

    async def decide(request, first, result, candidates):
        assert "请先调研，再整理需求" in request
        assert first["id"] == team.agent and result == "调研交付：会议室需要预约和取消。"
        assert [entry["id"] for entry in candidates] == [second]
        assert candidates[0]["role"] == "产品经理"
        if mode == "permission_changed":
            assert team.owner.patch(team.channel, json={"autoContinue": False}).status_code == 200
        finished_decision.set()
        if mode == "unavailable":
            raise app_channel_relay_decision.DecisionUnavailable()
        if mode == "complete":
            return None
        return {"agentId": second, "instruction": "根据调研整理正式需求"}

    monkeypatch.setattr(MainAgent, "run_turn", model)
    monkeypatch.setattr(staff, "build_staff_member", build_member)
    monkeypatch.setattr(app_channel_relay_decision, "choose_next", decide)
    created = team.owner.post(f"{team.base}/agents", json={"name": "Theo", "handle": "relay-theo", "role": "产品经理"})
    assert created.status_code == 200, created.text
    second = created.json()["id"]
    assert team.owner.post(f"{team.channel}/members", json={"agentId": second}).status_code == 204
    if mode != "disabled":
        assert team.owner.patch(team.channel, json={"autoContinue": True}).status_code == 200

    async with _client(team) as client:
        topic = await _say(client, team, "需求讨论")
        source = await _say(client, team, "@helper 请先调研，再整理需求。只做会议室预约和取消。",
                            threadId=topic["id"])
        ledger = TaskLedger(team.root)
        store = ChannelRelays(app_channels.channels(team.root))

        def tasks():
            return [task for task in ledger.list() if (task.collaboration or {}).get("dispatch", {}).get(
                "channel", {}).get("message") == source["id"]]
        first_task = await _until(lambda: next((task for task in tasks() if task.status == "done"
                                                and task.collaboration["dispatch"]["member"] == "helper"), None))
        if mode == "disabled":
            await app_channel_relays.consider(team.root, first_task)
            assert store.get(first_task.id) is None
        else:
            await asyncio.wait_for(finished_decision.wait(), 3)
            stage = "done" if mode == "handoff" else "stopped"
            await _until(lambda: store.get(first_task.id) and store.get(first_task.id)["stage"] == stage)

        if mode == "handoff":
            assert len(tasks()) == 2 and len(progress) == 2
            assert note_suggestions == [True, False]
            assert "请先调研，再整理需求" in progress[1]
            assert "调研交付：会议室需要预约和取消。" in progress[1]
            assert "根据调研整理正式需求" in progress[1]
            rows = (await client.get(f"{team.channel}/messages", params={"threadId": topic["id"]})).json()["messages"]
            assert [row["body"] for row in rows][-4:] == [
                "调研交付：会议室需要预约和取消。",
                "自动接续 · Theo（产品经理）已接手\n根据调研整理正式需求",
                "需求交付：用户可预约并取消会议室。",
                "自动接续完成 · 已交付",
            ]
            assert rows[-2]["author"] == {"type": "agent", "id": second}
        else:
            assert len(tasks()) == len(progress) == 1
            if mode == "unavailable":
                rows = (await client.get(f"{team.channel}/messages", params={"threadId": topic["id"]})).json()["messages"]
                assert rows[-1]["body"] == "自动接续未开始 · 暂时无法判断下一步"
        await app_channel_relays.sweep(team.root)
        await app_channel_relays.consider(team.root, first_task)
        assert len(tasks()) == (2 if mode == "handoff" else 1)
