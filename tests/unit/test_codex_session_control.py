"""Managed Codex through owner routes, staff scheduling and a scripted stdio peer."""
import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from src.agents import external_workers
from src.agents.staff import execute_staff
from src.utils.async_ops import timeout_scope
from tests.unit.test_app_personal_codex import local_client  # noqa: F401
from tests.unit.test_app_staff import _finish, home  # noqa: F401


THREAD = "01914290-2069-7800-a000-7a997b48d17b"
TURN = "01914290-2069-7800-a000-7a997b48d17c"
NEXT = "01914290-2069-7800-a000-7a997b48d17d"

PEER = r'''
import json, os, selectors, sys

log, control, thread, first, second = sys.argv[1:]
count = 0
current = None
peer = selectors.DefaultSelector()
peer.register(sys.stdin.buffer, selectors.EVENT_READ)
peer.register(int(control), selectors.EVENT_READ)

def emit(value):
    print(json.dumps(value), flush=True)

def notify(method, params):
    emit({"method": method, "params": {"threadId": thread, **params}})

while True:
    for key, _ in peer.select():
        if key.fileobj == int(control):
            if not os.read(int(control), 1):
                sys.exit(0)
            item = {"type": "agentMessage", "id": "message-" + current, "text": "合成结果"}
            notify("item/completed", {"turnId": current, "item": item})
            terminal = {"turn": {"id": current, "status": "completed", "items": [item], "error": None}}
            notify("turn/completed", terminal)
            notify("turn/completed", terminal)
            continue
        line = os.read(sys.stdin.fileno(), 1)
        if not line:
            sys.exit(0)
        while not line.endswith(b'\n'):
            byte = os.read(sys.stdin.fileno(), 1)
            if not byte:
                sys.exit(0)
            line += byte
        request = json.loads(line)
        with open(log, "a") as handle:
            handle.write(json.dumps([os.getpid(), os.getcwd(), request]) + "\n")
        method, params = request.get("method"), request.get("params", {})
        if "id" not in request:
            continue
        if method == "initialize":
            result = {"userAgent": "codex-cli/0.172.0", "codexHome": "/synthetic", "platformFamily": "unix", "platformOs": "macos"}
        elif method == "thread/start":
            result = {"thread": {"id": thread, "cwd": os.getcwd(), "turns": []}, "cwd": os.getcwd()}
        elif method == "turn/start":
            count += 1
            current = first if count == 1 else second
            result = {"turn": {"id": current, "status": "inProgress", "items": [], "error": None}}
            notify("turn/started", result)
        elif method == "turn/steer":
            assert params["threadId"] == thread and params["expectedTurnId"] == current
            result = {"turnId": current}
        else:
            raise AssertionError(method)
        emit({"id": request["id"], "result": result})
'''


async def test_takeover_steers_original_turn_and_fences_alex(home, local_client, monkeypatch, tmp_path):
    base, pool, service = (home[key] for key in ("base", "pool", "service"))
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")
    service.execute = lambda task, work, role, member, check: execute_staff(
        service.root, task, work, role, member, check)
    transport = httpx.ASGITransport(app=local_client.app, client=("127.0.0.1", 49152))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1",
                                 headers={"Authorization": local_client.headers["Authorization"]}) as client:
        made = await client.post(f"{base}/personal-codex-agent", json={"name": "Alex", "handle": "alex-runtime"})
        assert made.status_code == 200, made.text
        agent = made.json()["id"]
        listing = f"{base}/personal-codex-agent/{agent}/sessions"
        created = await client.post(listing, json={"title": "退款修复", "managed": True, "controller": "agent"})
        assert created.status_code == 201, created.text

        from src.agents.codex_app_server import CodexAppServer

        sid = created.json()["id"]
        runtime_path = f"{listing}/{sid}"
        opened = await client.post(f"{base}/dms", json={"agentId": agent, "sessionId": sid})
        messages = f"{base}/channels/{opened.json()['channelId']}/messages"
        log = tmp_path / "peer-writes.jsonl"
        control_read, control_write = os.pipe()

        async def launch(cwd, *, runtime_dir, write, on_message, on_disconnect):
            assert not write
            assert not list(Path(cwd).iterdir())
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-u", "-c", PEER, str(log), str(control_read), THREAD, TURN, NEXT,
                cwd=cwd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, pass_fds=(control_read,),
            )
            return await CodexAppServer.from_process(proc, cwd=cwd, on_message=on_message, on_disconnect=on_disconnect)

        monkeypatch.setattr(CodexAppServer, "launch", staticmethod(launch))

        async def state():
            response = await client.get(f"{runtime_path}/runtime")
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "no-store"
            assert THREAD not in response.text
            return response.json()

        async def command(action, epoch, **fields):
            return await client.post(f"{runtime_path}/commands", json={
                "commandId": str(uuid4()), "action": action, "expectedControlEpoch": epoch, **fields,
            })

        async def running():
            async with timeout_scope(4):
                while True:
                    view = await state()
                    if view["turnId"]:
                        return view
                    await asyncio.sleep(0)

        def writes():
            return [json.loads(line) for line in log.read_text().splitlines()]

        tasks = []
        try:
            initial = await client.post(messages, json={"body": "读一下合成退款修复要求", "clientId": "r1"})
            assert initial.status_code == 200, initial.text
            first_id, = pool.jobs
            first = asyncio.create_task(_finish(pool, first_id))
            tasks.append(first)
            active = await running()
            assert active["controller"] == "agent" and active["turnId"] == TURN
            passive = await client.get(f"{runtime_path}/events", params={"after": 0})
            assert passive.status_code == 200 and (await state())["controlEpoch"] == active["controlEpoch"]

            old = await client.post(messages, json={"body": "稍后补发的旧指令", "clientId": "old"})
            assert old.status_code == 200, old.text
            stale_id, = set(pool.jobs) - {first_id}
            taken = await command("takeover", active["controlEpoch"])
            assert taken.status_code == 202, taken.text
            human = await state()
            assert human["controller"] == "human" and human["turnId"] == TURN
            steered = await command("steer", human["controlEpoch"], expectedTurnId=TURN,
                                    input=[{"type": "text", "text": "先补回归测试，不改接口"}])
            assert steered.status_code == 202, steered.text
            native = writes()
            assert [req["method"] for _, _, req in native] == [
                "initialize", "initialized", "thread/start", "turn/start", "turn/steer",
            ]
            assert len({(pid, cwd) for pid, cwd, _ in native}) == 1
            assert native[-1][2]["params"]["expectedTurnId"] == TURN
            assert native[-1][2]["params"]["threadId"] == THREAD

            os.write(control_write, b"x")
            await asyncio.wait_for(first, timeout=4)
            pool.jobs.pop(first_id)
            original = service.collaboration("sid-owner").get(first_id)
            assert original.status == "done"
            submitted = [row for row in original.collaboration["messages"] if row["kind"] == "submitted"]
            assert [row["body"] for row in submitted] == ["合成结果"]
            history = (await client.get(f"{runtime_path}/history")).json()
            assert sum(row["type"] == "turn/completed" and row["turnId"] == TURN for row in history["items"]) == 1
            assert (await client.get(f"/api/tasks/{first_id}")).status_code == 404
            with pytest.raises(ValueError) as stale:
                await _finish(pool, stale_id)
            pool.jobs.pop(stale_id)[1]["on_failure"](stale.value)
            idle = await state()
            assert idle["controller"] == "human" and idle["turnId"] is None
            late = await command("steer", idle["controlEpoch"], expectedTurnId=TURN,
                                 input=[{"type": "text", "text": "保留这段草稿"}])
            assert late.status_code == 409 and writes() == native
            fenced = await client.post(messages, json={"body": "接管后的旧入口", "clientId": "blocked",
                                                       "expectedControlEpoch": active["controlEpoch"]})
            assert fenced.status_code == 409 and not pool.jobs
            released = await command("release", idle["controlEpoch"])
            assert released.status_code == 202, released.text
            assert (await state())["controller"] == "agent" and writes() == native

            confirmed = await client.post(messages, json={"body": "确认继续补测试", "clientId": "confirmed"})
            assert confirmed.status_code == 200, confirmed.text
            next_id, = pool.jobs
            following = asyncio.create_task(_finish(pool, next_id))
            tasks.append(following)
            assert (await running())["turnId"] == NEXT
            assert [req["method"] for _, _, req in writes()] == [
                "initialize", "initialized", "thread/start", "turn/start", "turn/steer", "turn/start",
            ]
            assert writes()[-1][2]["params"]["threadId"] == THREAD
            os.write(control_write, b"x")
            await asyncio.wait_for(following, timeout=4)
        finally:
            from src.workflow.staff.codex_session_control import shutdown

            await shutdown()
            os.close(control_write)
            os.close(control_read)
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def test_managed_project_rebuild_and_incremental_delivery(tmp_path, monkeypatch, isolated_personal_codex_git):
    from src.agents.worktree import personal_git
    from src.workflow.staff.codex_managed_project import ManagedProject
    from src.workflow.staff.personal_codex_sessions import PersonalCodexSessions

    repo = tmp_path / "repository"
    repo.mkdir()
    personal_git(repo, "init")
    personal_git(repo, "config", "user.name", "Fixture")
    personal_git(repo, "config", "user.email", "fixture@example.test")
    (repo / "example.txt").write_text("payment\n")
    personal_git(repo, "add", "example.txt")
    personal_git(repo, "commit", "-m", "Synthetic fixture")
    baseline = personal_git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / ".env").write_text("synthetic file outside copy\n")

    def copy_for():
        sessions = PersonalCodexSessions(str(tmp_path), "alex-fixture", {"owner": "fixture"})
        session = sessions.session(sessions.create("refund fixture")["id"])
        role = {"project": "fixture", "project_binding": {"name": "fixture", "repo_root": str(repo), "port": 8013}}
        return ManagedProject(session, role)

    monkeypatch.setattr("src.workflow.staff.projects.target", lambda name: {"name": name, "repo_root": str(repo), "port": 8013})
    project = copy_for()
    sibling = copy_for()
    project.restore()
    sibling.restore()
    assert sibling.path != project.path and not (project.path / ".env").exists()
    (project.path / "example.txt").write_text("refund\n")
    interrupted = project.collect({"status": "interrupted"})
    assert set(interrupted) == {"checkpoint"}
    assert personal_git(repo, "branch", "--list", "vorto/team-*").stdout == ""
    personal_git(repo, "worktree", "remove", "--force", str(project.path))
    project.restore()
    assert (project.path / "example.txt").read_text() == "refund\n"
    assert (sibling.path / "example.txt").read_text() == "payment\n"
    first_result = {"status": "completed", "taskId": "task-" + "a" * 24}
    first = project.collect(first_result)
    assert first["base"] == baseline and first["files"] == ["example.txt"]
    assert set(project.collect(first_result)) == {"checkpoint"}
    (project.path / "test.txt").write_text("prevent duplicate refund\n")
    second = project.collect({"status": "completed", "taskId": "task-" + "b" * 24})
    assert second["base"] == first["head"] and second["files"] == ["test.txt"]
    assert personal_git(repo, "show", f'{second["head"]}:example.txt').stdout == "refund\n"
    assert personal_git(repo, "rev-parse", "HEAD").stdout.strip() == baseline
    assert (repo / "example.txt").read_text() == "payment\n" and not (repo / "test.txt").exists()
    (project.path / "example.txt").write_text("unverified external edit\n")
    with pytest.raises(ValueError, match="未确认"):
        project.restore()


def test_managed_metadata_moves_out_of_the_legacy_listing(tmp_path, monkeypatch):
    from src.workflow.staff import codex_session_control as controls
    from src.workflow.staff.personal_codex_sessions import PersonalCodexSessions

    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    store = PersonalCodexSessions(str(tmp_path), "alex-fixture", {"owner": "fixture"})
    legacy = store.session(store.create("原旧会话")["id"])
    legacy.remember(THREAD)
    managed = store.session(store.create("新受管会话")["id"])
    controls.initialize(managed, controller="human", allow_agent=False)
    managed.remember(TURN)

    def legacy_rows():
        # Official 0.3.31 only discovers folders with session.json.
        return sorted(entry.name for entry in managed.directory.parent.iterdir() if (entry / "session.json").is_file())

    assert legacy_rows() == [legacy.id]
    assert (legacy.directory / "thread").read_text().strip() == THREAD
    assert (managed.directory / "thread").read_text().strip() != TURN
    assert managed.thread_id() == TURN

    # A prerelease build may still have the old metadata filename with the managed fence.
    (managed.directory / "managed-session.json").replace(managed.directory / "session.json")
    assert set(legacy_rows()) == {legacy.id, managed.id}
    assert {row["id"] for row in store.list()} == {"default", legacy.id, managed.id}
    assert legacy_rows() == [legacy.id]
    renamed = store.rename(managed.id, "更新后仍隐藏")
    assert renamed["managed"] and renamed["title"] == "更新后仍隐藏" and legacy_rows() == [legacy.id]


async def test_restarts_keep_lost_start_acknowledgment_unknown_and_paused(tmp_path, monkeypatch):
    from src.agents.codex_app_server import CodexAppServer
    from src.workflow.staff import codex_session_control as controls
    from src.workflow.staff.codex_session_state import _database, _insert, _put, _read
    from src.workflow.staff.personal_codex_sessions import PersonalCodexSessions

    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    sessions = PersonalCodexSessions(str(tmp_path), "alex", {"systemUser": "fixture-owner"})
    session = sessions.session(sessions.create("Lost native receipt")["id"])
    controls.initialize(session, controller="human", allow_agent=False)
    session.remember(THREAD)
    command = {"commandId": "unknown-start", "action": "send", "expectedControlEpoch": 0,
               "input": [{"type": "text", "text": "synthetic fixture"}]}
    with _database(session) as db:
        state = _read(db)
        state.update(status="sending", pid=8123, activeCommandId=command["commandId"])
        _insert(db, command, "sending")
        _put(db, state)

    async def no_new_process(*args, **kwargs):
        pytest.fail("an unacknowledged start cannot be replayed or reconciled by guessing")

    monkeypatch.setattr(CodexAppServer, "launch", no_new_process)
    former_process_alive = True
    monkeypatch.setattr(controls, "_process_may_be_alive", lambda _: former_process_alive)
    observed = []
    for _ in range(2):
        # A fresh controller has no in-memory turn or authorization to resend.
        reloaded = controls.SessionControl(session)
        assert not await reloaded.reconcile(authorize=lambda: None, config=controls.SessionRunConfig())
        view = await reloaded.runtime()
        assert view["status"] == "reconciling" and view["queuePaused"]
        assert not view["capabilities"]["send"]
        receipt = await reloaded.command(command, authorize=lambda: None)
        assert receipt["status"] == "unknown" and receipt["code"] == "reconciling"
        assert session.thread_id() == THREAD
        observed.append(view["controlEpoch"])
        former_process_alive = False
    assert observed == [0, 1]
    with _database(session) as db:
        persisted = _read(db)
        assert persisted["status"] == "reconciling" and persisted["queuePaused"]
