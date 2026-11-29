"""Durable decisions only select one successor for a source task."""

from src.agents.principal import OWNER, Principal
from src.web import app_channels
from src.workflow.members.channel_relays import ChannelRelays, relay_task
from tests.unit.test_member_agents import home  # noqa: F401


def test_continuation_decision_is_immutable_and_recoverable(home):
    root = home["root"]
    owner = Principal(OWNER, app_channels.views.owner_id(root), root)
    store = ChannelRelays(app_channels.channels(root))
    origin = {"id": "test-channel", "message": "test-message", "thread": "test-thread"}
    row = store.reserve("task-first", origin, owner, {"identity": 1}, "enabled", "原始请求")
    assert row["stage"] == "deciding" and relay_task(row["next_task"])
    assert store.reserve("task-first", origin, owner, {"identity": 1}, "changed", "后来的请求") == row

    queued = store.decide("task-first", "theo", "整理需求")
    assert queued["next_handle"] == "theo"
    assert store.decide("task-first", "other", "重复回调") == queued
    restored = ChannelRelays(app_channels.channels(root))
    assert restored.pending() == [queued]
    assert restored.get(queued["next_task"], by_next=True) == queued
    restored.finish("task-first", done=True)
    restored.finish("task-first", done=False)
    assert restored.get("task-first")["stage"] == "done"
    assert restored.pending() == []
