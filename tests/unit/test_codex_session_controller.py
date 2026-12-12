"""Durable command behavior after native acknowledgment, races and disconnects."""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from uuid import uuid4

import pytest

from src.agents.codex_app_server import CodexAppServer, CodexAppServerError
from src.utils.async_ops import timeout_scope
from src.workflow.staff.codex_session_control import ControlError, SessionControl, SessionRunConfig, initialize
from src.workflow.staff.personal_codex_sessions import PersonalCodexSessions

THREAD = "01914290-2069-7800-a000-7a997b48d17b"


@dataclass
class Peer:
    emit: object
    disconnect: object
    instance_id: str = field(default_factory=lambda: uuid4().hex)
    pid: int = field(default_factory=os.getpid)
    alive: bool = True
    writes: list = field(default_factory=list)
    writing: asyncio.Event = field(default_factory=asyncio.Event)
    ready: asyncio.Event | None = None
    lose_ack: bool = False

    async def start_thread(self, *, resume_id=None, before_write, **kwargs):
        before_write()
        self.writes.append(("bind", resume_id))
        return THREAD

    async def start_turn(self, thread_id, items, *, before_write, **kwargs):
        self.writing.set()
        if self.ready is not None:
            await self.ready.wait()
        before_write()
        turn = f"turn-{sum(action == 'start' for action, _ in self.writes) + 1}"
        self.writes.append(("start", items))
        if self.lose_ack:
            raise CodexAppServerError("native_timeout", uncertain=True)
        return turn

    async def steer(self, thread_id, turn_id, items, *, before_write):
        before_write()
        self.writes.append(("steer", (turn_id, items)))
        return turn_id

    async def interrupt(self, thread_id, turn_id, *, before_write=None):
        if before_write:
            before_write()
        self.writes.append(("interrupt", turn_id))

    async def answer(self, request_id, answers, *, before_write):
        before_write()
        self.writes.append(("answer", (request_id, answers)))

    async def close(self):
        self.alive = False

    def notify(self, method, *, request_id=None, **params):
        message = {"method": method, "params": {"threadId": THREAD, **params}}
        if request_id is not None:
            message["id"] = request_id
        self.emit(message)

    def terminal(self, turn, status="completed"):
        self.notify("turn/completed", turn={"id": turn, "status": status, "items": []})


@pytest.fixture
def session_fixture(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    sessions = PersonalCodexSessions(str(tmp_path), "alex", {"id": "owner"})
    session = sessions.session(sessions.create("合成用例")["id"])
    peers = []

    async def launch(cwd, *, runtime_dir, write, on_message, on_disconnect):
        assert cwd != runtime_dir
        peer = Peer(on_message, on_disconnect)
        peers.append(peer)
        return peer

    monkeypatch.setattr(CodexAppServer, "launch", staticmethod(launch))
    return session, peers


def cmd(action, epoch=0, **fields):
    return {"commandId": uuid4().hex, "action": action, "expectedControlEpoch": epoch, **fields}


def text(value):
    return [{"type": "text", "text": value}]


async def state_when(control, **fields):
    async with timeout_scope(3):
        while True:
            state = await control.runtime()
            if all(state[key] == value for key, value in fields.items()):
                return state
            await asyncio.sleep(0)


def owner():
    return None


async def test_queued_steer_edit_move_remove_and_duplicate_terminal(session_fixture):
    session, peers = session_fixture
    initialize(session, controller="human", allow_agent=False)
    control = SessionControl(session)
    prepared, collected = [], []

    def prepare(command):
        prepared.append(command["commandId"])
        return command["commandId"]

    def collect(result):
        collected.append(result["turnId"])

    config = SessionRunConfig(prepare=prepare, collect=collect)

    async def command(action, **fields):
        return await control.command(cmd(action, **fields), authorize=owner, config=config)

    try:
        start = cmd("send", input=text("第一轮"))
        receipt = await control.command(start, authorize=owner, config=config)
        assert receipt["status"] == "accepted"
        assert await control.command(start, authorize=owner, config=config) == receipt
        with pytest.raises(ControlError, match="不同内容"):
            await control.command({**start, "input": text("不同文字")}, authorize=owner, config=config)
        turn = receipt["turnId"]
        q1 = await command("enqueue", input=text("待编辑"))
        q2 = await command("enqueue", input=text("待插话"))
        q3 = await command("enqueue", input=text("待删除"))
        view = await control.runtime()
        await command("edit", targetCommandId=q1["commandId"], expectedQueueVersion=view["queueVersion"], input=text("已编辑"))
        with pytest.raises(ControlError) as stale:
            await command("move", targetCommandId=q2["commandId"], expectedQueueVersion=view["queueVersion"], position=0)
        assert stale.value.code == "queue_conflict"
        view = await control.runtime()
        await command("move", targetCommandId=q2["commandId"], expectedQueueVersion=view["queueVersion"], position=0)
        view = await control.runtime()
        assert view["queue"][0]["commandId"] == q2["commandId"]
        steer = await command("steer", targetCommandId=q2["commandId"], expectedTurnId=turn,
                              expectedQueueVersion=view["queueVersion"])
        assert steer["turnId"] == turn
        view = await control.runtime()
        await command("remove", targetCommandId=q3["commandId"], expectedQueueVersion=view["queueVersion"])
        peer, = peers
        peer.terminal(turn)
        peer.terminal(turn)
        await state_when(control, status="running", turnId="turn-2")
        peer.terminal("turn-2")
        await state_when(control, status="idle", turnId=None)
        assert [kind for kind, _ in peer.writes] == ["bind", "start", "steer", "start"]
        assert [items for kind, items in peer.writes if kind == "start"] == [text("第一轮"), text("已编辑")]
        assert prepared == [start["commandId"], q1["commandId"]]
        assert collected == [turn, "turn-2"]
        page = await control.events()
        assert THREAD not in str(page)
        assert len([event for event in page["events"] if event["type"] == "turn/completed"]) == 2
    finally:
        await control.shutdown()


async def test_approval_once_and_explicit_stop_keeps_queue_paused(session_fixture):
    session, peers = session_fixture
    initialize(session, controller="agent")
    control = SessionControl(session)
    try:
        start = await control.command(cmd("send", input=text("等待问题")), authorize=owner)
        turn = start["turnId"]
        active = await control.runtime()
        peer, = peers
        peer.notify("item/tool/requestUserInput", request_id=42, turnId=turn, itemId="q",
                    questions=[{"id": "which", "question": "选一项", "options": [{"label": "A"}]}])
        view = await state_when(control, status="waiting")
        request, = view["requests"]
        answer = cmd("answer", active["controlEpoch"], expectedTurnId=turn,
                     requestId=request["requestId"], answers={"which": ["A"]})
        result = await control.command(answer, authorize=owner)
        assert result["status"] == "accepted"
        assert await control.command(answer, authorize=owner) == result
        ineligible = {**answer, "commandId": uuid4().hex}
        with pytest.raises(ControlError) as stale_request:
            await control.command(ineligible, authorize=owner)
        assert stale_request.value.code == "request_expired"
        queued = await control.command(cmd("enqueue", active["controlEpoch"], input=text("保留待处理")), authorize=owner)
        halt = await control.command(cmd("interrupt", 0, expectedTurnId=turn), authorize=owner)
        assert halt["status"] == "accepted" and (await control.runtime())["status"] == "stopping"
        peer.terminal(turn, "interrupted")
        paused = await state_when(control, status="idle", queuePaused=True)
        assert paused["queue"][0]["commandId"] == queued["commandId"]
        assert paused["controller"] == "human"
        assert [kind for kind, _ in peer.writes] == ["bind", "start", "answer", "interrupt"]
    finally:
        await control.shutdown()


async def test_write_without_receipt_stays_unknown_across_two_restarts(session_fixture, monkeypatch):
    session, peers = session_fixture
    initialize(session, controller="human", allow_agent=False)
    first = SessionControl(session)
    launch = CodexAppServer.launch

    async def without_receipt(*args, **kwargs):
        peer = await launch(*args, **kwargs)
        peer.lose_ack = True
        return peer

    monkeypatch.setattr(CodexAppServer, "launch", staticmethod(without_receipt))
    payload = cmd("send", input=text("唯一尝试"))

    response = await first.command(payload, authorize=owner)
    assert response["status"] == "unknown"
    await first.shutdown()
    for _ in range(2):
        recovered = SessionControl(session)
        view = await recovered.runtime()
        assert view["status"] == "reconciling" and view["queuePaused"]
        assert (await recovered.receipt(payload["commandId"]))["status"] == "unknown"
        assert (await recovered.command(payload, authorize=owner))["status"] == "unknown"
        with pytest.raises(ControlError) as paused:
            await recovered.command(cmd("send", view["controlEpoch"], input=text("禁止再试")), authorize=owner)
        assert paused.value.code == "reconciling"
        assert session.thread_id() == THREAD
    peer, = peers
    assert [kind for kind, _ in peer.writes] == ["bind", "start"]


async def test_takeover_overtakes_agent_waiting_at_the_native_write_fence(session_fixture, monkeypatch):
    session, peers = session_fixture
    initialize(session, controller="agent")
    control = SessionControl(session)
    launch = CodexAppServer.launch
    landed = asyncio.Event()

    async def hold_start(*args, **kwargs):
        peer = await launch(*args, **kwargs)
        peer.ready = asyncio.Event()
        landed.set()
        return peer

    monkeypatch.setattr(CodexAppServer, "launch", staticmethod(hold_start))
    try:
        agent = asyncio.create_task(control.run_agent("不得写出", expected_epoch=0, authorize=owner,
                                                      config=SessionRunConfig(), task_id="pending"))
        await asyncio.wait_for(landed.wait(), 2)
        peer, = peers
        await asyncio.wait_for(peer.writing.wait(), 2)
        takeover = asyncio.create_task(control.command(cmd("takeover"), authorize=owner))
        async with timeout_scope(2):
            while not control._takeovers:
                await asyncio.sleep(0)
        peer.ready.set()
        assert (await asyncio.wait_for(takeover, 2))["status"] == "completed"
        assert (await asyncio.wait_for(agent, 2))["code"] == "control_conflict"
        assert [kind for kind, _ in peer.writes] == ["bind"]
        assert (await control.runtime())["controller"] == "human"
    finally:
        await control.shutdown()


async def test_known_native_terminal_can_reconcile_after_disconnect_without_replaying(session_fixture, monkeypatch):
    session, peers = session_fixture
    initialize(session, controller="human", allow_agent=False)
    control = SessionControl(session)
    ledger = []

    async def native_history(self, thread_id, turn_id):
        assert (thread_id, turn_id) == (THREAD, "turn-1")
        self.writes.append(("read", turn_id))
        return {"id": turn_id, "status": "completed", "items": []}

    monkeypatch.setattr(Peer, "read_turn", native_history, raising=False)

    def recover_task(task_id, result):
        assert result["status"] == "failed" and result["nativeStatus"] == "completed"
        assert result["delivery"] == {"checkpoint": "private"}
        ledger.append(task_id)

    config = SessionRunConfig(prepare=lambda _: "ledger-id", recover_task=recover_task,
                              collect=lambda result: {"checkpoint": "private"})
    try:
        start = cmd("send", input=text("一个已知的一轮"))
        await control.command(start, authorize=owner, config=config)
        old_peer, = peers
        old_peer.disconnect()
        await state_when(control, status="reconciling")
        await control.shutdown()
        recovered = SessionControl(session)
        assert await recovered.reconcile(authorize=owner, config=config)
        assert not await recovered.reconcile(authorize=owner, config=config)
        result = await recovered.receipt(start["commandId"])
        assert result["status"] == "completed"
        assert (await recovered.runtime())["queuePaused"]
        assert ledger == ["ledger-id"]
        assert [peer.writes for peer in peers] == [
            [("bind", None), ("start", text("一个已知的一轮"))], [("read", "turn-1")],
        ]
        assert len([event for event in (await recovered.history())["items"]
                    if event["type"] == "turn/completed"]) == 1
        assert session.thread_id() == THREAD
    finally:
        await control.shutdown()


async def test_native_turn_ends_between_snapshot_and_steer_without_replay(session_fixture, monkeypatch):
    session, peers = session_fixture
    initialize(session, controller="human", allow_agent=False)
    control = SessionControl(session)

    async def already_ended(self, thread_id, turn_id, items, *, before_write):
        before_write()
        assert thread_id == THREAD and items == text("保留草稿")
        self.terminal(turn_id)
        raise CodexAppServerError("turn_ended")

    monkeypatch.setattr(Peer, "steer", already_ended)
    try:
        receipt = await control.command(cmd("send", input=text("先进行原任务")), authorize=owner)
        view = await state_when(control, status="running", turnId=receipt["turnId"])
        attempt = cmd("steer", view["controlEpoch"], expectedTurnId=view["turnId"], input=text("保留草稿"))
        with pytest.raises(ControlError) as ended:
            await control.command(attempt, authorize=owner)
        assert ended.value.code == "turn_ended"
        finished = await state_when(control, status="idle", turnId=None)
        assert finished["queue"] == [] and finished["queuePaused"]
        assert (await control.receipt(attempt["commandId"]))["status"] == "failed"
        peer, = peers
        assert peer.writes == [("bind", None), ("start", text("先进行原任务"))]
    finally:
        await control.shutdown()


async def test_manual_queue_waits_for_original_staff_admission_to_release(session_fixture):
    session, peers = session_fixture
    initialize(session, controller="agent")
    control = SessionControl(session)
    available = False

    def prepare(_):
        assert available, "the original staff job still holds admission"
        return "direct-queued"

    try:
        bot = asyncio.create_task(control.run_agent(
            "Alex 的原任务", expected_epoch=0, authorize=owner, task_id="first-staff",
            config=SessionRunConfig(wait_staff_admission_release=True),
        ))
        active = await state_when(control, status="running", turnId="turn-1")
        await control.command(
            cmd("enqueue", active["controlEpoch"], input=text("下一条人工输入")), authorize=owner,
            config=SessionRunConfig(prepare=prepare),
        )
        peer, = peers
        peer.terminal("turn-1")
        assert (await asyncio.wait_for(bot, 2))["status"] == "completed"
        stopped = await control.runtime()
        assert stopped["status"] == "reconciling"
        assert [name for name, _ in peer.writes] == ["bind", "start"]
        await control.staff_released("wrong-task")
        assert [name for name, _ in peer.writes] == ["bind", "start"]
        available = True
        await control.staff_released("first-staff")
        await state_when(control, status="running", turnId="turn-2")
        assert [name for name, _ in peer.writes] == ["bind", "start", "start"]
        peer.terminal("turn-2")
        await state_when(control, status="idle", turnId=None)
    finally:
        await control.shutdown()


async def test_slot_busy_keeps_the_direct_input_queued_until_confirmed_again(session_fixture):
    session, peers = session_fixture
    initialize(session, controller="human", allow_agent=False)
    control = SessionControl(session)

    def no_capacity(_):
        raise ControlError("slot_busy", "执行名额暂不可用")

    try:
        asked = await control.command(cmd("send", input=text("保留用户原文")), authorize=owner,
                                      config=SessionRunConfig(prepare=no_capacity))
        assert asked["status"] == "queued" and asked["code"] == "slot_busy"
        paused = await state_when(control, queuePaused=True)
        assert [entry["input"] for entry in paused["queue"]] == [text("保留用户原文")]
        peer, = peers
        assert [name for name, _ in peer.writes] == ["bind"]
        await control.command(cmd("resumeQueue", paused["controlEpoch"], expectedQueueVersion=paused["queueVersion"]),
                              authorize=owner)
        await state_when(control, status="running", turnId="turn-1")
        assert [name for name, _ in peer.writes] == ["bind", "start"]
    finally:
        await control.shutdown()
