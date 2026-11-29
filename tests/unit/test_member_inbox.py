"""成员自己的收件箱（ADR-032 第 3 条）：收件人由代码算，一人一份，别人读不到，移出即删。"""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.scheduling import task_notices
from src.scheduling.recipients import Recipients, task_recipients
from src.utils.state_dir import state_dir
from src.workflow.members import member_inbox
from src.workflow.members.registry import MemberRegistry
from src.workflow.staff.initiators import record
from tests.unit.test_member_agents import ORIGIN, OWNER_P, _join, home  # noqa: F401 - pytest fixture


def _task(status, initiator=None, *, task_id="task-1", **collaboration):
    dispatch = {"member": "staff-x", "delivery": "notify", **collaboration.pop("dispatch", {})}
    if initiator is not None:
        dispatch["initiator"] = initiator if isinstance(initiator, dict) else record(initiator)
    return SimpleNamespace(id=task_id, status=status, prompt="整理本周的会议纪要",
                           collaboration={"round": 1, "dispatch": dispatch, **collaboration})


# ── 收件人规则 ────────────────────────────────────────────────────────────────

def test_recipients_follow_the_recorded_initiator():
    assert task_recipients(_task("done")) == Recipients(True, ())
    assert task_recipients(_task("done", "m_0123456789ab")) == Recipients(False, ("m_0123456789ab",))
    assert task_recipients(_task("failed", "m_0123456789ab")) == Recipients(False, ("m_0123456789ab",))
    # 卡住要所有者处理（批准、额度）：所有者也收到
    assert task_recipients(_task("blocked", "m_0123456789ab")) == Recipients(True, ("m_0123456789ab",))
    # 记录写坏了：说不清是谁，谁的收件箱都不进，也不当成所有者自己的事（做完不推所有者）
    for broken in ({"kind": "member", "id": "../owner"}, {"kind": "owner", "id": "m_0123456789ab"}, {"id": "m_0123456789ab"}):
        assert task_recipients(_task("done", broken)) == Recipients(False, ())
        assert task_recipients(_task("blocked", broken)) == Recipients(True, ())


# ── 记进谁的收件箱 ────────────────────────────────────────────────────────────

def _deliver(root, task):
    sent = []

    async def notify(text):
        sent.append(text)

    async def run():
        task_notices.notify_transition(root, task, notify=notify)
        for _ in range(3):
            await asyncio.sleep(0)
    asyncio.run(run())
    return sent


def test_member_result_reaches_only_the_initiator(home):
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    root, inbox = home["root"], f"{home['base']}/notifications"
    owner_before = home["owner"].get(inbox).json()

    sent = _deliver(root, _task("done", ana.member_id))
    assert sent == []                                         # 做完不推给所有者
    assert home["owner"].get(inbox).json() == owner_before
    assert lee.get(inbox).json()["items"] == []

    item, = ana.get(inbox).json()["items"]
    assert item["latest"]["text"] == "🧩 你交给 agent 的「整理本周的会议纪要」交回了汇报。"
    assert item["readAt"] is None and ana.get(f"{inbox}/count").json()["unread"] == 1
    assert _deliver(root, _task("done", ana.member_id)) == []
    assert len(ana.get(inbox).json()["items"]) == 1           # 同一轮同一状态只记一次
    assert ana.get("/api/app/me/unread").json()["organizations"][0]["unread"] >= 1


def test_blocked_member_task_tells_both_sides(home):
    ana = _join(home)
    task = _task("blocked", ana.member_id, approval={"status": "pending", "payload": {"id": "ap-1"}})
    sent = _deliver(home["root"], task)
    assert len(sent) == 1 and "等待你批准" in sent[0]          # 所有者照旧收到
    item, = ana.get(f"{home['base']}/notifications").json()["items"]
    assert "在等所有者批准" in item["latest"]["text"]


@pytest.mark.parametrize("extra", [{"tainted": True}, {"dispatch": {"channel": {"id": "ch", "thread": "t"}}}])
def test_tainted_or_channel_tasks_carry_no_title(home, extra):
    ana = _join(home)
    _deliver(home["root"], _task("done", ana.member_id, **extra))
    item, = ana.get(f"{home['base']}/notifications").json()["items"]
    assert "会议纪要" not in item["latest"]["text"]
    if "dispatch" in extra:
        assert item["source"] == {}                           # 不留频道入口


def test_members_mark_only_their_own_notices(home):
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    inbox = f"{home['base']}/notifications"
    _deliver(home["root"], _task("done", ana.member_id))
    _deliver(home["root"], _task("failed", lee.member_id, task_id="task-2"))
    ana_item, = ana.get(inbox).json()["items"]
    lee_item, = lee.get(inbox).json()["items"]

    assert lee.post(f"{inbox}/{ana_item['id']}/read", json={"read": True}).status_code == 404
    assert home["owner"].post(f"{inbox}/{ana_item['id']}/read", json={"read": True}).status_code == 404
    assert ana.get(inbox).json()["items"][0]["readAt"] is None

    assert ana.post(f"{inbox}/{ana_item['id']}/done", json={"done": True}).json()["doneAt"]
    assert ana.get(inbox).json()["items"] == []
    assert lee.post(f"{inbox}/read-all", json={}).json() == {"ids": [lee_item["id"]]}
    assert ana.get(inbox, params={"filter": "done"}).json()["items"][0]["id"] == ana_item["id"]
    assert ana.post(f"{inbox}/{ana_item['id']}/read", json={"read": True},
                    headers={"Origin": "https://other.test"}).status_code == 403


def test_removed_member_loses_the_inbox_and_receives_nothing_new(home):
    ana = _join(home)
    root = home["root"]
    _deliver(root, _task("done", ana.member_id))
    path = state_dir(root) / "members" / "inbox" / f"{ana.member_id}.json"
    assert path.exists()
    MemberRegistry(root).remove_member(OWNER_P, ana.member_id)
    assert not path.exists()
    _deliver(root, _task("failed", ana.member_id, task_id="task-2"))
    assert not path.exists()


def test_damaged_inbox_is_reported_not_overwritten(home):
    ana = _join(home)
    path = state_dir(home["root"]) / "members" / "inbox" / f"{ana.member_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[{\"id\": 1}]", encoding="utf-8")
    assert ana.get(f"{home['base']}/notifications").status_code == 409
    _deliver(home["root"], _task("done", ana.member_id))
    assert path.read_text(encoding="utf-8") == "[{\"id\": 1}]"


def test_inbox_rejects_ids_that_are_not_member_ids(tmp_path):
    for bad in ("../owner", "owner", "m_short", ""):
        with pytest.raises(ValueError):
            member_inbox.record(str(tmp_path), bad, key="k", text="t", task="x", agent="a")


# ── 实时通道 ─────────────────────────────────────────────────────────────────

def test_member_session_cannot_open_the_owner_websocket(home):
    """WS 的通知广播发给所有连接（task_events.broadcast_notice），所以成员不能连 /ws；
    哪天要让成员连，必须先把广播改成按人投递（ADR-032 第 3 条）。"""
    ana = _join(home)
    with pytest.raises(WebSocketDisconnect):
        with ana.websocket_connect("/ws", headers=ORIGIN) as socket:
            socket.receive_json()
    anonymous = TestClient(home["app"])
    with pytest.raises(WebSocketDisconnect):
        with anonymous.websocket_connect("/ws") as socket:
            socket.receive_json()
