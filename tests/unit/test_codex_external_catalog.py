from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from src.agents.codex_app_server import CodexAppServer
from src.workflow.staff import codex_external_catalog as catalog


class NativeHistory:
    _text = CodexAppServer._text
    _visible_path = CodexAppServer._visible_path

    def __init__(self, tmp_path):
        self._cwd = tmp_path
        self.home = tmp_path / "native"
        self.home.mkdir()
        self.project = tmp_path / "demo-project"
        self.project.mkdir()
        self.account = "user-example"
        self.threads = {
            "private-thread-a": self._thread("private-thread-a", "Terminal notes"),
            "private-thread-b": self._thread("private-thread-b", "Terminal notes"),
            "private-nested": self._thread("private-nested", source="cli", parentThreadId="private-thread-a"),
            "private-run": self._thread("private-run", source="exec"),
            "private-archived": self._thread("private-archived", archived=True),
        }
        self.calls = []
        self.after_turns = None
        self.legacy_turns = []

    def _thread(self, name, title=None, **overrides):
        rollout = self.home / "sessions" / f"{name}.jsonl"
        rollout.parent.mkdir(exist_ok=True)
        rollout.touch()
        return {
            "id": name, "name": title, "cwd": str(self.project), "path": str(rollout),
            "source": "vscode", "updatedAt": 1_760_000_000, "status": {"type": "notLoaded"},
            "preview": "PRIVATE_PREVIEW_SHOULD_NOT_LEAK", "historyMode": "paginated", **overrides,
        }

    async def _call(self, method, params):
        self.calls.append((method, params))
        if method == "account/read":
            return {"account": {"type": "chatgpt"}, "userId": self.account}
        if method == "accountSession/list":
            return {"activeSessionId": "session", "sessions": [
                {"sessionId": "session", "userId": self.account, "selectedWorkspaceAccountId": "workspace"},
            ]}
        if method == "thread/list":
            assert params["currentAccountOnly"] is True
            assert params["useStateDbOnly"] is True
            assert params["archived"] is False
            assert params["sourceKinds"] == ["cli", "vscode", "appServer"]
            if "includedThreadIds" in params:
                return {"data": [self.threads[key] for key in params["includedThreadIds"] if key in self.threads]}
            data = list(self.threads.values())
            if params.get("cursor") == "native-page-2":
                return {"data": data[1:]}
            return {"data": [data[0], data[0], *data[2:]], "nextCursor": "native-page-2"}
        if method == "thread/read":
            thread = self.threads[params["threadId"]]
            if params["includeTurns"]:
                assert thread["historyMode"] == "legacy"
                thread = {**thread, "turns": self.legacy_turns}
            return {"thread": thread}
        if method == "thread/turns/list":
            assert params["itemsView"] == "notLoaded"
            if self.after_turns is not None:
                await self.after_turns()
            if params["cursor"] == "native-turn-1":
                return {"data": [{"id": "turn-1"}]}
            return {"data": [{"id": "turn-2"}], "nextCursor": "native-turn-1"}
        if method == "thread/items/list":
            assert params["sortDirection"] == "desc"
            assert "deferOutput" not in params
            turn = params["turnId"]
            if params["cursor"] == "native-item-1" or turn == "turn-1":
                items = [
                    {"id": "message", "type": "userMessage", "content": [
                        {"type": "text", "text": "Run nothing. This is recorded history only."},
                        {"type": "localImage", "path": "/private/sensitive.jpg"},
                    ]},
                ]
                return {"data": [{"turnId": turn, "item": item} for item in items]}
            items = [
                {"id": "message", "type": "agentMessage", "text": "My private message"},
                {"id": "secret", "type": "reasoning", "content": "INTERNAL_REASONING"},
                {"id": "files", "type": "fileChange", "changes": [{"path": "demo", "diff": "FULL PRIVATE DIFF"}]},
                {"id": "command", "type": "commandExecution", "command": "PRIVATE COMMAND ARGUMENTS",
                 "aggregatedOutput": "Saved to /private/secret-output", "exitCode": 0},
            ]
            return {"data": [{"turnId": turn, "item": item} for item in items], "nextCursor": "native-item-1"}
        pytest.fail(f"Unexpected write or non-catalog method: {method}")


@pytest.fixture
def external_catalog(tmp_path, monkeypatch):
    owner = catalog.ExternalCodexCatalog(str(tmp_path), "workspace-owner", "local-proof")
    native = NativeHistory(tmp_path)

    @asynccontextmanager
    async def open_server(home):
        assert home == native.home
        yield native

    monkeypatch.setattr(catalog, "_source_home", lambda: native.home)
    monkeypatch.setattr(catalog, "_open_query_server", open_server)
    return owner, native


async def test_external_catalog_queries_selected_owner_history_without_native_writes(external_catalog):
    owner, native = external_catalog
    assert await owner.status() == {"connected": False, "available": True, "reason": None}
    with pytest.raises(catalog.ExternalCodexError) as failure:
        await owner.list_sessions()
    assert failure.value.status == 404
    assert native.calls == []
    assert (await owner.connect())["connected"]
    assert {method for method, _ in native.calls} == {"account/read", "accountSession/list"}

    first = await owner.list_sessions(project="demo-project")
    assert len(first["items"]) == 1
    record = first["items"][0]
    assert set(record) == {
        "ref", "title", "projectLabel", "source", "sourceVersion", "observedAt", "updatedAt", "capabilities",
    }
    assert record["capabilities"] == {"history": True, "continue": True}
    assert record["projectLabel"] == "demo-project"
    assert record["title"] == "Terminal notes"
    assert "PRIVATE_PREVIEW" not in repr(first) and str(native.project) not in repr(first)
    ref = record["ref"]
    assert "private-thread-a" not in ref
    assert (await owner.list_sessions(project="demo-project"))["items"][0]["ref"] == ref

    second = await owner.list_sessions(cursor=first["nextCursor"], project="demo-project")
    assert second["items"][0]["title"] == record["title"]
    assert second["items"][0]["ref"] != ref
    with pytest.raises(catalog.ExternalCodexError):
        await owner.list_sessions(cursor=first["nextCursor"], project="another project")

    newest = await owner.history(ref)
    assert [item["kind"] for item in newest["items"]] == ["command", "files", "assistant"]
    assert "Saved to [path]" in newest["items"][0]["text"]
    assert "PRIVATE COMMAND ARGUMENTS" not in repr(newest)
    assert "FULL PRIVATE DIFF" not in repr(newest)
    assert "INTERNAL_REASONING" not in repr(newest)
    assert newest["session"]["ref"] == ref and newest["nextCursor"]
    older = await owner.history(ref, cursor=newest["nextCursor"])
    assert older["items"][0]["text"] == "Run nothing. This is recorded history only."
    assert "sensitive.jpg" not in repr(older)
    oldest = await owner.history(ref, cursor=older["nextCursor"])
    assert oldest["nextCursor"] is None
    assert len({newest["items"][-1]["id"], older["items"][0]["id"], oldest["items"][0]["id"]}) == 2
    assert {params["threadId"] for method, params in native.calls if method in (
        "thread/read", "thread/turns/list", "thread/items/list",
    )} == {"private-thread-a"}


async def test_external_catalog_handles_revocations_account_changes_and_source_hygiene(external_catalog, tmp_path):
    owner, native = external_catalog
    await owner.connect()
    ref = (await owner.list_sessions())["items"][0]["ref"]
    record = await owner.resolve(ref)
    owner.assert_current(record)
    assert record.rollout_path == Path(native.threads["private-thread-a"]["path"])
    assert record.cwd == native.project
    never_granted = (
        catalog.ExternalCodexCatalog(str(tmp_path), "someone-else", "local-proof"),
        catalog.ExternalCodexCatalog(str(tmp_path), "workspace-owner", "changed-proof"),
        catalog.ExternalCodexCatalog(str(tmp_path / "other-org"), "workspace-owner", "local-proof"),
    )
    before = len(native.calls)
    for other in never_granted:
        with pytest.raises(catalog.ExternalCodexError):
            await other.history(ref)
    assert len(native.calls) == before
    with pytest.raises(catalog.ExternalCodexError):
        await owner.resolve("private-thread-a")
    with pytest.raises(catalog.ExternalCodexError):
        await owner.history(("A" if ref[0] != "A" else "B") + ref[1:])

    native.account = "switched-account"
    with pytest.raises(catalog.ExternalCodexError):
        await owner.history(ref)
    assert not (await owner.status())["connected"]
    native.account = "user-example"
    await owner.connect()
    assert (await owner.list_sessions())["items"][0]["ref"] != ref
    with pytest.raises(catalog.ExternalCodexError):
        owner.assert_current(record)
    new_ref = (await owner.list_sessions())["items"][0]["ref"]
    new_record = await owner.resolve(new_ref)
    (native.home / "auth.json").touch(mode=0o600)
    with pytest.raises(catalog.ExternalCodexError):
        owner.assert_current(new_record)

    native.after_turns = owner.disconnect
    with pytest.raises(catalog.ExternalCodexError):
        await owner.history(new_ref)
    assert not (await owner.status())["connected"]


async def test_external_catalog_treats_symlinked_rollout_as_read_only(external_catalog, tmp_path):
    owner, native = external_catalog
    await owner.connect()
    rollout = Path(native.threads["private-thread-a"]["path"])
    outside = tmp_path / "arbitrary.jsonl"
    outside.touch()
    rollout.unlink()
    rollout.symlink_to(outside)
    row = (await owner.list_sessions())["items"][0]
    assert row["capabilities"] == {"history": True, "continue": False}
    history = await owner.history(row["ref"])
    assert history["incomplete"] and history["reason"]
    assert str(outside) not in repr(history)
    assert not {method for method, _ in native.calls} & {"thread/read", "thread/turns/list", "thread/items/list"}


async def test_external_catalog_legacy_page_is_bounded_and_rejects_changed_snapshot(external_catalog):
    owner, native = external_catalog
    await owner.connect()
    old = native.threads["private-thread-a"]
    old["historyMode"] = "legacy"
    native.legacy_turns = [{
        "id": "turn-1",
        "items": [{"id": f"item-{index}", "type": "agentMessage", "text": str(index)} for index in range(20)],
    }]
    ref = (await owner.list_sessions())["items"][0]["ref"]
    newest = await owner.history(ref)
    assert [item["text"] for item in newest["items"]] == [str(index) for index in range(4, 20)]
    oldest = await owner.history(ref, cursor=newest["nextCursor"])
    assert [item["text"] for item in oldest["items"]] == ["0", "1", "2", "3"]
    assert oldest["nextCursor"] is None
    rollout = Path(old["path"])
    rollout.write_text("updated", encoding="utf-8")
    with pytest.raises(catalog.ExternalCodexError) as error:
        await owner.history(ref, cursor=newest["nextCursor"])
    assert error.value.code == "history_changed"
    with rollout.open("wb") as target:
        target.truncate(catalog._LEGACY_SNAPSHOT_LIMIT + 1)
    count = sum(params.get("includeTurns") is True for _, params in native.calls)
    page = await owner.history(ref)
    assert page["incomplete"] and not page["items"] and page["nextCursor"] is None
    assert sum(params.get("includeTurns") is True for _, params in native.calls) == count


def test_core_routes_import_without_optional_crypto_and_history_fails_closed(tmp_path):
    import subprocess
    import sys

    # Exercise the real route import in a fresh interpreter, before any cached modules.
    script = """
import asyncio, os, sys
sys.modules["cryptography"] = None
os.environ["VORTOONE_CODEX_EXTERNAL_READ"] = "1"
from src.web.routers.app_api import router
from src.workflow.staff import codex_external_catalog as catalog
history = catalog.ExternalCodexCatalog(sys.argv[1], "owner", "device")
def no_probe():
    raise AssertionError("must not inspect the local Codex installation")
catalog._source_home = no_probe
assert not asyncio.run(history.status())["available"]
try:
    asyncio.run(history.connect())
except catalog.ExternalCodexError as error:
    assert error.code == "disabled"
else:
    raise AssertionError("history enabled without encryption")
assert not history._grant.exists()
"""
    subprocess.run([sys.executable, "-B", "-c", script, str(tmp_path)], cwd=Path(__file__).resolve().parents[2],
                   check=True, timeout=30)
