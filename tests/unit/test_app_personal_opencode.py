"""Owner-local OpenCode management preserves the native binding across turns."""
import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.test_app_personal_codex import local_client  # noqa: F401
from tests.unit.test_app_staff import home  # noqa: F401
from tests.unit.test_personal_opencode_history import (
    _ID as NATIVE_HISTORY_ID,
    _part,
    _write_message,
    native_store,  # noqa: F401
)


ALPHA = "ses_0123456789abABCDEFGHIJKLMNO"
BETA = "ses_0123456789abPQRSTUVWXYZabc"


def test_opencode_uses_original_session_and_leaves_codex_in_place(home, local_client, monkeypatch):
    from src.agents import external_workers, personal_opencode
    from src.workflow.staff import personal_opencode_sessions as store

    base = home["base"]
    area = f"{base}/personal-opencode"
    calls = []

    async def opencode(prompt, cwd, *, resume_session_id, on_session):
        native = resume_session_id or (ALPHA if not calls else BETA)
        calls.append((prompt, cwd, resume_session_id))
        on_session(native)
        return SimpleNamespace(session_id=native, error="", final_text=f"答复 {prompt}")

    monkeypatch.setattr(store, "run_personal_opencode", opencode)
    monkeypatch.setattr(personal_opencode, "personal_opencode_status", lambda: "ready")
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")

    codex = local_client.post(f"{base}/personal-codex-agent", json={"name": "Codex", "handle": "kept-codex"}).json()
    codex_url = f"{base}/personal-codex-agent/{codex['id']}/sessions"
    original = local_client.get(codex_url).json()
    assert original["sessions"][0]["id"] == "default"
    assert local_client.get(area).json() == {"status": "ready"}
    assert home["client"].get(area).status_code == 403
    assert home["client"].post(f"{area}/sessions", json={"title": "远程请求"}).status_code == 403

    def new(title):
        response = local_client.post(f"{area}/sessions", json={"title": title})
        assert response.status_code == 200, response.text
        session = response.json()
        assert session["title"] == title and session["nativeId"] is None
        return f"{area}/sessions/{session['id']}"

    def send(url, body, nonce):
        response = local_client.post(f"{url}/messages", json={"body": body, "clientId": nonce})
        assert response.status_code == 200, response.text
        return response.json()

    a, b = new("第一条"), new("第二条")
    assert local_client.get(f"{a}/messages").json()["messages"] == []
    first = send(a, "种下甲标记", "request-a")
    assert first["session"]["nativeId"] == ALPHA
    assert send(a, "种下甲标记", "request-a") == first and len(calls) == 1
    assert local_client.post(f"{a}/messages", json={"body": "请求不同", "clientId": "request-a"}).status_code == 422
    assert send(b, "种下乙标记", "request-a")["session"]["nativeId"] == BETA
    again = send(a, "继续刚才那件事", "request-b")
    assert again["session"]["nativeId"] == ALPHA
    assert [call[2] for call in calls] == [None, None, ALPHA]
    assert calls[0][1] == calls[2][1] != calls[1][1]
    assert Path(calls[0][1]).name == "chat"
    assert [message["body"] for message in again["messages"] if message["role"] == "user"] == ["种下甲标记", "继续刚才那件事"]
    assert [item["nativeId"] for item in local_client.get(f"{area}/sessions").json()["sessions"] if item["nativeId"]] == [ALPHA, BETA]
    assert home["client"].get(a).status_code == 403
    assert home["client"].get(f"{a}/messages").status_code == 403
    renamed = local_client.patch(a, json={"title": "换个名字"}).json()
    assert renamed["title"] == "换个名字" and renamed["nativeId"] == ALPHA
    assert local_client.get(codex_url).json() == original


def test_opencode_desktop_preflight_only_accepts_the_bound_session(home, local_client, monkeypatch, tmp_path):
    from src.workflow.staff import personal_opencode_sessions as store

    service = store.OpenCodeSessions(home["service"].root)
    session = service.create("桌面续聊")["id"]
    cwd = service._chat(session)
    cwd.mkdir(parents=True)
    service._bind(session, ALPHA)
    endpoint = f"{home['base']}/personal-opencode/sessions/{session}"
    data_home = tmp_path / "OpenCode data#test"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    database = data_home / "opencode" / "opencode.db"
    database.parent.mkdir(parents=True)

    def ready():
        response = local_client.get(endpoint)
        assert response.status_code == 200
        return response.json()["desktopReady"]

    assert ready() is False
    assert not database.exists()
    with closing(sqlite3.connect(database)) as native:
        assert ready() is False
        native.execute("CREATE TABLE session (id TEXT, directory TEXT, parent_id TEXT, time_archived BIGINT)")
        native.execute("INSERT INTO session VALUES (?, ?, NULL, NULL)", (BETA, str(cwd)))
        native.commit()
        assert ready() is False
        native.execute("UPDATE session SET id = ?", (ALPHA,))
        native.execute("INSERT INTO session VALUES (?, ?, NULL, NULL)", (BETA, str(tmp_path / "different")))
        native.commit()
        assert ready() is True
        assert local_client.get(f"{endpoint}/messages").json()["session"]["desktopReady"] is True
        assert home["client"].get(endpoint).status_code == 403
        with service._lease(session):
            assert ready() is False
        native.execute("UPDATE session SET directory = ?, parent_id = ? WHERE id = ?", (str(cwd), ALPHA, BETA))
        native.commit()
        assert ready() is False
        native.execute("UPDATE session SET parent_id = NULL WHERE id = ?", (BETA,))
        native.commit()
        assert ready() is False
        native.execute("DELETE FROM session WHERE id = ?", (BETA,))
        native.execute("UPDATE session SET time_archived = 100 WHERE id = ?", (ALPHA,))
        native.commit()
        assert ready() is False


def test_opencode_history_shares_native_turns_and_preserves_local_failures(home, local_client, monkeypatch):
    from src.agents.personal_opencode_history import NativeHistory
    from src.workflow.staff import personal_opencode_sessions as store

    service = store.OpenCodeSessions(home["service"].root)
    session = service.create("共用历史")["id"]
    endpoint = f"{home['base']}/personal-opencode/sessions/{session}/messages"
    messages = []
    calls = []
    running = False
    available = True
    revert = None

    def history(cwd, native_id):
        assert Path(cwd) == service._chat(session) and native_id == ALPHA
        return NativeHistory(list(messages), running, store._now(), False, revert) if available else None

    def add_native(prompt, reply):
        user = f"msg_{len(messages)}"
        messages.extend((
            {"id": user, "role": "user", "body": prompt, "createdAt": store._now()},
            {"id": f"reply_{user}", "role": "assistant", "body": reply, "createdAt": store._now(),
             "parentId": user, "status": "done"},
        ))

    async def run(prompt, cwd, *, resume_session_id, on_session):
        calls.append(resume_session_id)
        on_session(ALPHA)
        error = "无法连接模型" if prompt == "失败请求" else ""
        if not error:
            add_native(prompt, "收到")
        return SimpleNamespace(session_id=ALPHA, error=error, final_text="收到" if not error else "")

    def send(body, client_id):
        return local_client.post(endpoint, json={"body": body, "clientId": client_id})

    monkeypatch.setattr(store, "read_native_history", history)
    monkeypatch.setattr(store, "run_personal_opencode", run)

    first = send("相同内容", "first")
    assert first.status_code == 200
    assert first.json()["historySynced"] is True
    assert first.json()["messages"] == messages
    add_native("相同内容", "收到")
    read = local_client.get(endpoint).json()
    assert read["messages"] == messages
    assert len({row["id"] for row in read["messages"]}) == 4

    running = True
    assert local_client.get(endpoint).json()["session"]["running"] is True
    assert send("相同内容", "first").status_code == 200
    assert send("追问", "busy").status_code == 409
    assert calls == [None]
    running = False

    failed = send("失败请求", "failed").json()
    assert failed["messages"][:-2] == messages
    assert [(row["role"], row["body"]) for row in failed["messages"][-2:]] == [
        ("user", "失败请求"), ("assistant", "无法连接模型"),
    ]
    assert failed["messages"][-1]["status"] == "failed"
    assert calls == [None, ALPHA]

    revert = "msg_0"
    messages.clear()
    assert local_client.get(endpoint).json()["messages"] == []
    available = False
    fallback = local_client.get(endpoint).json()
    assert fallback["historySynced"] is False
    assert [row["body"] for row in fallback["messages"]] == ["相同内容", "收到", "失败请求", "无法连接模型"]


def test_opencode_keeps_a_new_failure_after_native_undo_and_reload(home, local_client, native_store, monkeypatch):
    from src.workflow.staff import personal_opencode_sessions as store

    native, _, now = native_store
    service = store.OpenCodeSessions(home["service"].root)
    session = service.create("撤回后的会话")["id"]
    cwd = service._chat(session)
    cwd.mkdir(parents=True)
    service._bind(session, NATIVE_HISTORY_ID)
    native.execute("UPDATE session SET directory = ? WHERE id = ?", (str(cwd), NATIVE_HISTORY_ID))
    _write_message(native, "msg_1", now - 4000, "user")
    _write_message(native, "msg_2", now - 3000, "assistant", parent="msg_1")
    _part(native, "part_1", "msg_1", text="原请求")
    _part(native, "part_2", "msg_2", text="答复前半段")
    _part(native, "part_3", "msg_2", text="答复后半段")
    native.commit()

    async def failed_run(prompt, workspace, *, resume_session_id, on_session):
        assert workspace == str(cwd) and resume_session_id == NATIVE_HISTORY_ID
        return SimpleNamespace(session_id=resume_session_id, error=f"{prompt}连接失败", final_text="")

    monkeypatch.setattr(store, "run_personal_opencode", failed_run)
    endpoint = f"{home['base']}/personal-opencode/sessions/{session}/messages"

    def send(body, client_id):
        response = local_client.post(endpoint, json={"body": body, "clientId": client_id})
        assert response.status_code == 200, response.text
        last = response.json()["messages"][-1]
        assert (last["status"], last["body"]) == ("failed", f"{body}连接失败")
        assert local_client.get(endpoint).json() == response.json()

    def set_revert(boundary):
        native.execute("UPDATE session SET revert = ? WHERE id = ?",
                       (json.dumps(boundary) if boundary else None, NATIVE_HISTORY_ID))
        native.commit()

    def bodies():
        return [row["body"] for row in local_client.get(endpoint).json()["messages"]]

    send("撤回前", "before")
    set_revert({"messageID": "msg_2", "partID": "part_3"})
    assert bodies() == ["原请求", "答复前半段"]
    send("部分撤回后", "after-part")
    assert bodies() == ["原请求", "答复前半段", "部分撤回后", "部分撤回后连接失败"]

    set_revert({"messageID": "msg_2"})
    assert bodies() == ["原请求"]
    send("完整撤回后", "after-full")
    assert bodies() == ["原请求", "完整撤回后", "完整撤回后连接失败"]

    set_revert(None)
    assert bodies() == ["原请求", "答复前半段\n\n答复后半段", "撤回前", "撤回前连接失败",
                        "部分撤回后", "部分撤回后连接失败", "完整撤回后", "完整撤回后连接失败"]


async def test_opencode_pending_readback_concurrency_and_binding(home, monkeypatch):
    from src.workflow.staff import personal_opencode_sessions as store

    service = store.OpenCodeSessions(home["service"].root)
    session = service.create("测试")["id"]
    started, finish = asyncio.Event(), asyncio.Event()

    async def opencode(prompt, cwd, *, resume_session_id, on_session):
        assert resume_session_id is None
        on_session(ALPHA)
        started.set()
        await finish.wait()
        return SimpleNamespace(session_id=ALPHA, error="", final_text="答复")

    monkeypatch.setattr(store, "run_personal_opencode", opencode)
    turn = asyncio.create_task(service.send(session, "a", "继续"))
    await asyncio.wait_for(started.wait(), 1)
    pending = service.history(session)
    assert pending["session"]["running"] is True and pending["session"]["nativeId"] == ALPHA
    assert pending["messages"][-1]["status"] == "running"
    with pytest.raises(store.OpenCodeBusy):
        await service.send(session, "b", "另一条请求")
    finish.set()
    assert (await turn)["messages"][-1]["status"] == "done"

    async def wrong_thread(prompt, cwd, *, resume_session_id, on_session):
        assert resume_session_id == ALPHA
        on_session(BETA)
        pytest.fail("a changed native thread must be rejected before the prompt")

    monkeypatch.setattr(store, "run_personal_opencode", wrong_thread)
    rejected = await service.send(session, "c", "接回")
    assert rejected["messages"][-1]["status"] == "failed"
    assert rejected["session"]["nativeId"] == ALPHA and rejected["session"]["running"] is False
