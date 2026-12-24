"""通过真实工作台路由验证长连接跨回合事件，运行器不使用外部模型。"""

import asyncio
import time

from fastapi.testclient import TestClient

from src.web import app_views, server
from src.workflow.workbench_space import WorkbenchService


def test_workbench_stream_survives_writes_and_concurrent_turns(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VORTOONE_API_TOKEN", raising=False)
    owner = app_views.owner_id(str(tmp_path))

    async def reply(ctx):
        if ctx.prompt == "edit":
            await ctx.on_event({"event_type": "tool_result", "payload": {"tool": "edit", "mutatesFiles": True}})
        await asyncio.sleep(0)
        return {"text": "ok", "usage": {"input_tokens": 4, "output_tokens": 1}}

    svc = WorkbenchService(tmp_path, builtin_runner=reply)
    monkeypatch.setattr(server.app.state, "workbench_services", {str(tmp_path.resolve()): svc}, raising=False)
    desk = svc.create_desk(owner_subject=owner, title="test", kind="general")
    ids = [
        asyncio.run(svc.create_session(owner_subject=owner, desk_id=desk.id, tool_id="builtin")).id
        for _ in range(2)
    ]
    subscribe = {"op": "subscribe", "deskId": desk.id}
    turns = set()
    with TestClient(server.app).websocket_connect("/ws/workbench") as ws:
        ws.send_json(subscribe)
        assert ws.receive_json()["event"] == "subscribed"
        for prompt in ("edit", "hello"):
            for sid in ids:
                ws.send_json({"op": "session.prompt", "sessionId": sid, "text": prompt})

            # 重复订阅是幂等的。使用确认帧作为读取边界，转发任务意外退出时测试也能及时失败。
            frames = []
            deadline = time.monotonic() + 5
            while sum(frame.get("state") == "finished" for frame in frames) < len(ids):
                assert time.monotonic() < deadline, frames
                ws.send_json(subscribe)
                while True:
                    frame = ws.receive_json()
                    if frame["event"] == "subscribed":
                        break
                    assert frame["event"] != "error", frame
                    frames.append(frame)
                time.sleep(0.005)

            for sid in ids:
                events = [frame for frame in frames if frame["sessionId"] == sid]
                accepted, = [f for f in events if f["event"] == "prompt.accepted"]
                assert accepted["turnId"] not in turns
                turns.add(accepted["turnId"])
                assert all(f["turnId"] == accepted["turnId"] for f in events if f["event"].startswith("session."))
                states = [f for f in events if f["event"] == "session.state"]
                assert [f["state"] for f in states] == ["running", "finished"]
                assert states[-1]["usage"]["input_tokens"] == 4
                assert any(f.get("eventType") == "assistant_text" for f in events)
                invalidations = [f for f in events if f["event"] == "diff.dirty"]
                assert invalidations == (
                    [{"event": "diff.dirty", "deskId": desk.id, "sessionId": sid}] if prompt == "edit" else []
                )
