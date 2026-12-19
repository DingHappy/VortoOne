"""Private assistant turns stay correlated across HTTP, WebSocket, and cold history."""
import asyncio

import pytest

from src.web import app_member_assistant as assistant
from src.web import app_views as views
from src.web.assistant_stream import update_preview
from tests.unit.test_app_bridge import _Socket, _until, app_home  # noqa: F401
from tests.unit.test_member_assistant_ui import _join, home, scripted  # noqa: F401


def _receipt(message):
    entry, = message["receipts"]["handled"]
    return entry


def test_history_requires_a_real_reply_for_the_same_run():
    users = [{"role": "user", "rid": rid} for rid in ("old", "other", "no-result", "partial", "stopped")]
    users[2]["outcome"] = {"status": "done"}
    users[3]["outcome"] = {"status": "failed"}
    users[4]["outcome"] = {"status": "canceled"}
    rows = users + [{"role": "assistant", "rid": rid, "text": "ok"} for rid in ("old", "partial", "stopped")]
    receipts = views.assistant_receipts("a", rows, {"waiting": "queued", "busy": "running"})
    assert views.message_id("other", "user") not in receipts
    assert {r["runId"]: r["status"] for item in receipts.values() for r in item["handled"]} == {
        "old": "done", "partial": "failed", "stopped": "canceled", "no-result": "failed",
        "waiting": "queued", "busy": "running",
    }


def test_preview_accepts_only_cumulative_answer_prefixes():
    run = {}
    for unsafe in ("<think>hidden", '{"tool":"secret"}', '```json\n{"private":1}', "[tool_call]"):
        assert not update_preview(run, unsafe)
    assert not run
    assert update_preview(run, "公开")
    for text in ("公开", "公", "另一个回答", "公开<think>secret", "公开{\"tool\":1}"):
        assert not update_preview(run, text)
    assert run["replyPreview"] == {"seq": 1, "text": "公开"}


async def test_owner_queue_preview_reconnect_and_one_committed_answer_per_question(app_home, monkeypatch):
    http, base, channel, socket, agent, bridge = (
        app_home[k] for k in ("http", "base", "channel", "socket", "agent", "bridge"))
    url = f"{base}/channels/{channel}"
    resume = asyncio.Event()

    async def turn(text, mode, say, emit, stream_cb, **kwargs):
        if text.startswith("first"):
            say("private phase")
            stream_cb("visible")
            await resume.wait()
            stream_cb("visible answer")
            emit("visible answer")
        else:
            emit("second answer")

    monkeypatch.setattr(agent, "run_turn", turn)
    first = (await http.post(f"{url}/messages", json={"body": "first", "clientId": "01"})).json()
    await _until(lambda: socket.events("agent.delta"))
    delta, = socket.events("agent.delta")
    assert delta["assistantPreview"] and delta["text"] == "visible"
    assert delta["threadId"] == first["id"]
    assert "private phase" not in str(socket.frames)
    active = await http.get(f"{url}/active-runs")
    assert "no-store" in active.headers["cache-control"]
    assert active.json()["runs"][0]["replyPreview"] == {"seq": delta["seq"], "text": "visible"}
    assert "visible" not in str(bridge.active_runs())
    assert "visible" not in (await http.get(f"{base}/active-runs")).text
    second = (await http.post(f"{url}/messages", json={"body": "second", "clientId": "02"})).json()
    assert _receipt(second)["status"] == "queued"
    before = (await http.get(f"{url}/messages")).json()["messages"]
    assert [_receipt(m)["status"] for m in before] == ["running", "queued"]
    resume.set()
    await _until(lambda: len(socket.events("run.finished")) == 2)
    assert [event["status"] for event in socket.events("run.finished")] == ["done", "done"]
    created = [event["message"] for event in socket.events("message.created")]
    assert [m["body"] for m in created if m["author"]["type"] == "agent"] == ["visible answer", "second answer"]
    assert len({m["id"] for m in created}) == len(created) == 4
    cold_rows = views._main_message_rows(bridge.root, views._saved_main_view(bridge.root, bridge.key))
    answers = {m["agentRunId"]: m["body"] for m in cold_rows if m["author"]["type"] == "agent"}
    questions = {m["id"]: _receipt(m) for m in cold_rows if m["author"]["type"] == "person"}
    assert {item["status"] for item in questions.values()} == {"done"}
    assert answers[questions[first["id"]]["runId"]] == "visible answer"
    assert answers[questions[second["id"]]["runId"]] == "second answer"
    assert not (await http.get(f"{url}/active-runs")).json()["runs"]


@pytest.mark.parametrize(("text", "status"), [("慢", "canceled"), ("回复后失败", "failed")])
async def test_owner_failure_or_stop_survives_reload(app_home, text, status):
    http, base, channel, socket = (app_home[k] for k in ("http", "base", "channel", "socket"))
    url = f"{base}/channels/{channel}/messages"
    await http.post(url, json={"body": text})
    await _until(lambda: socket.events("agent.run"))
    if status == "canceled":
        run_id = socket.events("agent.run")[0]["runId"]
        assert (await http.post(f"{base}/runs/{run_id}/cancel", json={})).status_code == 204
    await _until(lambda: socket.events("run.finished"))
    assert socket.events("run.finished")[0]["status"] == status
    assert _receipt((await http.get(url)).json()["messages"][0])["status"] == status


async def test_member_frames_link_preview_and_receipts_to_separate_turns(scripted, monkeypatch):
    root, member = scripted["root"], _join(scripted).member_id
    socket = _Socket()
    resume = asyncio.Event()
    sess = assistant._session(root, member)

    async def turn(text, *, mode, stream_cb):
        if text == "first":
            stream_cb("visible")
            await resume.wait()
            return "visible answer"
        raise RuntimeError("internal tool arguments")

    monkeypatch.setattr(sess["agent"], "run_turn", turn)
    watcher = asyncio.create_task(assistant.watch(socket, root, member, interval=0.01))
    try:
        first = await assistant.post(root, member, "first", "c1")
        await _until(lambda: socket.events("agent.delta"))
        assert socket.events("agent.run")[0]["triggerMessageId"] == first["id"]
        assert socket.events("agent.delta")[0]["text"] == "visible"
        assert (await assistant.post(root, member, "first", "c1"))["id"] == first["id"]
        with pytest.raises(assistant.Unavailable):
            await assistant.post(root, member, "different text", "c1")
        assert assistant.runs(root, member)[0]["replyPreview"]["text"] == "visible"
        second = await assistant.post(root, member, "second", "c2")
        assert _receipt(second)["status"] == "queued"
        await _until(lambda: len(socket.events("message.created")) == 2)
        resume.set()
        await _until(lambda: len(socket.events("run.finished")) == 2)
        assert {e["threadId"]: e["status"] for e in socket.events("run.finished")} == {
            first["id"]: "done", second["id"]: "failed",
        }
        assert "internal tool arguments" not in str(socket.frames)
        assert len(socket.events("message.created")) == 4
        await _until(lambda: not assistant._TASKS)
        assistant.reset()
        assert (await assistant.post(root, member, "first", "c1"))["id"] == first["id"]
        assert not assistant._TASKS
        reloaded = assistant.messages(root, member)
        assert [_receipt(m)["status"] for m in reloaded if m["author"]["type"] == "person"] == ["done", "failed"]
    finally:
        resume.set()
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


async def test_member_cannot_acknowledge_unsaved_input_or_answer(scripted, monkeypatch):
    root, member = scripted["root"], _join(scripted).member_id
    sess = assistant._session(root, member)
    original = assistant._TABLE.persist

    async def turn(text, *, mode, stream_cb):
        monkeypatch.setattr(assistant._TABLE, "persist", lambda *a, **kw: False)
        return "never delivered"

    monkeypatch.setattr(sess["agent"], "run_turn", turn)
    monkeypatch.setattr(assistant._TABLE, "persist", lambda *a, **kw: False)
    with pytest.raises(assistant.Unavailable):
        await assistant.post(root, member, "retry send", "c1")
    assert not assistant.messages(root, member) and not assistant._TASKS
    monkeypatch.setattr(assistant._TABLE, "persist", original)
    await assistant.post(root, member, "retry send", "c1")
    await _until(lambda: not assistant._TASKS)
    question, = assistant.messages(root, member)
    assert _receipt(question)["status"] == "failed"
