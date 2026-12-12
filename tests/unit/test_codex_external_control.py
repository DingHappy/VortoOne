"""The no-Agent continuation uses the existing controller and exact external thread."""
from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest

from src.agents.codex_app_server import CodexAppServerError
from src.workflow.staff import codex_external_control as external
from src.workflow.staff.codex_external_catalog import ExternalCodexRecord, _source_stamp
from src.workflow.staff.codex_session_control import ControlError
from tests.unit.test_codex_session_controller import THREAD, Peer, cmd, owner, state_when, text


@pytest.fixture
def original(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    home = tmp_path / "codex"
    cwd = tmp_path / "repo"
    rollout = home / "sessions" / "2026" / f"rollout-synthetic-{THREAD}.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text("synthetic history\n")
    cwd.mkdir()
    root = str(tmp_path / "vorto")
    record = ExternalCodexRecord("proof", THREAD, home, cwd, rollout, "source-v1", "account", _source_stamp(home),
                                 "昨天的会话", "repo", None, "cli")
    return root, record


async def test_no_agent_owner_continues_the_original_thread_and_returns_it(original, monkeypatch):
    root, record = original
    peers = []
    occupied = True

    class NativePeer(Peer):
        async def start_thread(self, *, resume_id=None, before_write, **kwargs):
            assert resume_id == record.native_id
            before_write()
            if occupied:
                self.writes.append(("occupied", resume_id))
                raise CodexAppServerError("session_busy")
            return await super().start_thread(resume_id=resume_id, before_write=before_write, **kwargs)

    async def launch(root, source, private_home, cwd, emit, disconnect):
        assert source == record and cwd == source.cwd and private_home != source.source_home
        peer = NativePeer(emit, disconnect)
        peers.append(peer)
        return peer

    monkeypatch.setattr(external, "_launch_original", launch)
    assert external.control_mode(root, record) == "available"
    assert not peers

    async def attach(cid, source=record):
        return await external.continue_session(root, source, command_id=cid, expected_version="source-v1", authorize=owner)

    first_id = uuid4().hex
    busy = await attach(first_id)
    assert (busy["state"], busy["code"]) == ("failed", "session_busy")
    assert peers[0].writes == [("occupied", THREAD)] and not peers[0].alive
    assert external.control_mode(root, record) == "available"
    assert await attach(first_id) == busy
    assert len(peers) == 1

    occupied = False
    cid = uuid4().hex
    attached = await attach(cid)
    assert attached["state"] == "attached"
    assert external.control_mode(root, record) == "controlled"
    assert await attach(cid, replace(record, source_version="source-v2")) == attached
    assert peers[1].writes == [("bind", THREAD)]
    runtime, config = external.session_control(root, record)
    view = await runtime.runtime()
    assert view["controller"] == "human" and view["hold"] == "manual" and view["queue"] == []
    assert view["externalAttached"] and not view["capabilities"]["release"]

    send = cmd("send", view["controlEpoch"], input=text("追加一轮合成文字"))
    receipt = await runtime.command(send, config=config, authorize=owner)
    assert await runtime.command(send, config=config, authorize=owner) == receipt
    assert peers[1].writes == [("bind", THREAD), ("start", text("追加一轮合成文字"))]

    return_id = uuid4().hex
    with pytest.raises(ControlError) as busy_return:
        await external.return_session(root, record, command_id=return_id, authorize=owner)
    assert busy_return.value.code == "session_busy"
    peers[1].terminal(receipt["turnId"])
    await state_when(runtime, status="idle")
    released = await external.return_session(root, record, command_id=return_id, authorize=owner)
    assert released["state"] == "released" and not peers[1].alive
    assert await external.return_session(root, record, command_id=return_id, authorize=owner) == released
    view = await runtime.runtime()
    assert view["status"] == "offline" and not view["externalAttached"]
    with pytest.raises(ControlError) as after_return:
        await runtime.command(cmd("send", view["controlEpoch"], input=text("禁止执行")), config=config, authorize=owner)
    assert after_return.value.code == "external_offline"
    assert len(peers) == 2


async def test_unverified_original_profile_stays_read_only(original, monkeypatch):
    root, record = original

    async def forbidden(*_):
        raise AssertionError("unverified profiles must not start a writer")

    monkeypatch.setattr(external, "_launch_original", forbidden)
    (record.source_home / "config.toml").write_text('model_instructions_file="/private/unsafe.txt"')
    record = replace(record, source_stamp=_source_stamp(record.source_home))
    assert external.control_mode(root, record) == "read-only"
    with pytest.raises(ControlError) as command:
        await external.continue_session(root, record, command_id=uuid4().hex, authorize=owner)
    assert command.value.code == "read_only"


async def test_idle_original_writer_closes_when_owner_authorization_changes(original, monkeypatch):
    root, record = original
    revoked = False
    peers = []

    async def launch(root, source, private_home, cwd, emit, disconnect):
        peer = Peer(emit, disconnect)
        peers.append(peer)
        return peer

    def authorize():
        if revoked:
            raise ControlError("local_owner_required", "授权已撤销", status=403)

    monkeypatch.setattr(external, "_launch_original", launch)
    attached = await external.continue_session(root, record, command_id=uuid4().hex, authorize=authorize)
    assert attached["state"] == "attached"
    controller, _ = external.session_control(root, record)
    try:
        revoked = True
        view = await state_when(controller, status="offline", externalAttached=False)
        assert view["queuePaused"] and not peers[0].alive
        assert peers[0].writes == [("bind", THREAD)]
    finally:
        await controller.shutdown()


async def test_unknown_original_attach_never_retries_the_writer(original, monkeypatch):
    root, record = original
    peers = []

    class LostAck(Peer):
        async def start_thread(self, **options):
            await super().start_thread(**options)
            raise CodexAppServerError("native_timeout", uncertain=True)

    async def launch(root, source, private_home, cwd, emit, disconnect):
        peer = LostAck(emit, disconnect)
        peers.append(peer)
        return peer

    monkeypatch.setattr(external, "_launch_original", launch)
    cid = uuid4().hex
    receipt = await external.continue_session(root, record, command_id=cid, authorize=owner)
    assert receipt["state"] == "unknown"
    assert await external.continue_session(root, record, command_id=cid, authorize=owner) == receipt
    with pytest.raises(ControlError) as retry:
        await external.continue_session(root, record, command_id=uuid4().hex, authorize=owner)
    assert retry.value.code == "reconciling"
    status, _ = external.session_control(root, record)
    assert (await status.runtime())["status"] == "reconciling"
    assert external.control_mode(root, record) == "controlled"
    assert len(peers) == 1 and not peers[0].alive


@pytest.mark.parametrize("failure", [False, True])
async def test_original_isolation_never_stages_or_cleans_files_in_the_checkout(original, tmp_path, monkeypatch, failure):
    from pathlib import Path
    from unittest.mock import AsyncMock, MagicMock
    from src.agents import codex_app_server as app

    root, record = original
    cwd = record.cwd
    git = cwd / ".git"
    # No real socket, subprocess, account or CLI is needed to inspect the probe.
    monkeypatch.setattr(app, "socket", MagicMock())
    monkeypatch.setattr(external, "_select_binary", lambda _: "/test/codex")
    monkeypatch.setattr(external, "native_account_scope", AsyncMock(return_value=record.account_scope))
    launch = AsyncMock()
    monkeypatch.setattr(external.asyncio, "create_subprocess_exec", launch)
    fixtures = []

    class Probe(app.CodexAppServer):
        def __init__(self, process, directory, *args):
            self._cwd = directory

        async def _initialize(self):
            pass

        async def close(self):
            pass

        async def _call(self, method, params):
            if method == "thread/read":
                return {"thread": {"id": record.native_id, "cwd": str(cwd), "path": str(record.rollout_path),
                                   "modelProvider": "openai"}}
            assert method == "command/exec" and params["cwd"] == str(cwd)
            assert not list(cwd.iterdir())
            args = params["command"]
            visible = Path(args[4])
            fixtures.append(visible)
            assert not visible.is_relative_to(cwd) and visible.read_text() == "vortoone\n"
            assert f'"{visible.parent.parent}"="read"' in " ".join(launch.call_args.args)
            assert args[-3:-1] == ["read", str(git)] and '>"$7"' not in args[2]
            # Simulate a Git worktree pointer arriving after the initial path check.
            git.write_text("gitdir: unrelated")
            return {"exitCode": 15 if failure else 0, "stdout": "sandbox-proven"}

    monkeypatch.setattr(external, "CodexAppServer", Probe)
    attempt = external._launch_original(root, record, tmp_path / "private", cwd, None, None)
    if failure:
        with pytest.raises(CodexAppServerError, match="isolation_failed"):
            await attempt
    else:
        await attempt
    assert len(fixtures) == 1 and not fixtures[0].exists()
    assert git.read_text() == "gitdir: unrelated"
