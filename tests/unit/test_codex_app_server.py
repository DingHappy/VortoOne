"""App Server transport and owner-visible event boundaries."""

import asyncio
import json
import sys

import pytest

from src.agents.codex_app_server import CodexAppServer, CodexAppServerError

THREAD = "01914290-2069-7800-a000-7a997b48d17b"
TURN = "turn-1"

PEER = r'''
import json, os, sys

thread, turn, log = sys.argv[1:]


def send(message):
    data = (json.dumps(message) + '\n').encode()
    middle = len(data) // 2
    os.write(sys.stdout.fileno(), data[:middle])
    os.write(sys.stdout.fileno(), data[middle:])


def event(method, **params):
    send({'method': method, 'params': {'threadId': thread, 'turnId': turn, **params}})


def request(identifier, method, **params):
    send({'id': identifier, 'method': method, 'params': {'threadId': thread, 'turnId': turn, 'itemId': 'item-1', **params}})


pending = None
for line in sys.stdin:
    req = json.loads(line)
    with open(log,'a',encoding='utf8') as fd:
        fd.write(json.dumps(req) + '\n')
    method = req.get('method')
    ident = req.get('id')
    params = req.get('params', {})
    if method == 'initialize':
        result = {}
    elif method == 'thread/start':
        result = {'thread': {'id': thread}}
    elif method == 'turn/start':
        result = {'turn': {'id': turn, 'status': 'inProgress', 'items': []}}
        event('item/agentMessage/delta', itemId='item-1', delta='key=sk-pro')
        event('item/agentMessage/delta', itemId='item-1', delta='j-1234567890123456\nvisible\n')
        event('item/agentMessage/delta', threadId='foreign', itemId='item-2', delta='foreign-private\n')
        event('item/completed', item={'type': 'reasoning', 'id': 'think', 'content': ['raw chain']})
        question = {'id': 'q1', 'question': 'Select a fixture', 'header': 'Choice', 'options': [
            {'label': 'one', 'description': 'First fixture'}, {'label': 'two', 'description': 'Second fixture'}]}
        request(31, 'item/tool/requestUserInput', questions=[question])
        request(32, 'item/commandExecution/requestApproval', command='unsandboxed', secret='hidden')
        request(33, 'unknown/future')
        request(31, 'item/tool/requestUserInput', questions=[question])
    elif method == 'turn/steer':
        send({'id': ident, 'error': {'code': -32602, 'message': 'no active turn'}})
        continue
    elif method == 'thread/turns/list':
        if pending is None:
            pending = ident
            continue
        result = {'data':[{'id': 'newer', 'status': 'completed', 'items': []}], 'nextCursor': 'second'}
        send({'id': ident, 'result': result})
        send({'id': pending, 'result': {'data': [{'id': 'older', 'status': 'interrupted', 'items': []}]}})
        continue
    elif method == 'thread/items/list':
        result = {'data': [
            {'turnId': turn, 'item': {'type': 'agentMessage', 'id': 'history-1', 'text': 'final'}},
            {'turnId': 'another-turn', 'item': {'type': 'agentMessage', 'id': 'bad', 'text': 'wrong turn'}},
        ]}
    elif method is None and ident == 33:
        event('serverRequest/resolved', requestId=31)
        continue
    elif method is None or method == 'initialized':
        continue
    else:
        raise AssertionError(method)
    send({'id': ident, 'result': result})
'''


async def test_bidirectional_app_server_fences_and_private_events(tmp_path):
    log = tmp_path / "requests.jsonl"
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-u", "-c", PEER, THREAD, TURN, str(log), cwd=tmp_path,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    events = []
    expired = asyncio.Event()

    def event(value):
        events.append(value)
        if value["method"] == "serverRequest/resolved":
            expired.set()

    app = await CodexAppServer.from_process(child, tmp_path, event, lambda: None)
    try:
        assert await app.start_thread() == THREAD

        def revoked():
            raise PermissionError("owner revoked")

        with pytest.raises(PermissionError):
            await app.start_turn(THREAD, [{"type": "text", "text": "do not write"}], before_write=revoked)
        assert await app.start_turn(THREAD, [{"type": "text", "text": "fixture"}]) == TURN
        await asyncio.wait_for(expired.wait(), timeout=3)
        with pytest.raises(CodexAppServerError, match="request_expired"):
            await app.answer(31, {"q1": ["one"]})
        with pytest.raises(CodexAppServerError, match="turn_ended"):
            await app.steer(THREAD, TURN, [{"type": "text", "text": "never turn/start"}])
        old, new = await asyncio.gather(app.list_turns(THREAD), app.list_turns(THREAD))
        assert old["data"][0]["id"] == "older" and new["data"][0]["id"] == "newer"
        items = await app.list_items(THREAD, turn_id=TURN)
        assert items["data"] == [{"id": "history-1", "turnId": TURN, "type": "agentMessage", "text": "final"}]
        visible = json.dumps(events)
        assert all(value not in visible for value in ("1234567890123456", "foreign-private", "raw chain", "unsandboxed", "hidden"))
        assert "visible" in visible
        assert sum(e["method"] == "item/tool/requestUserInput" for e in events) == 1
        observed = [json.loads(line) for line in log.read_text().splitlines()]
        assert [row["method"] for row in observed if row.get("method") == "turn/start"] == ["turn/start"]
        assert {"id": 32, "result": {"decision": "decline"}} in observed
        assert {"id": 33, "error": {"code": -32601, "message": "Unsupported request"}} in observed
    finally:
        await app.close()
    assert not app.alive


def test_native_namespace_remembers_account_without_storing_identity(tmp_path):
    from src.agents.codex_app_server import _ACCOUNT_MARKER, _remember_account

    account = {"type": "chatgpt", "email": "fixture-owner@example.invalid"}
    selected = {"activeSessionId": "fixture-login", "sessions": [{"sessionId": "fixture-login", "userId": "fixture-1",
                                                                 "selectedWorkspaceAccountId": "synthetic-workspace"}]}
    _remember_account(tmp_path, account, selected)
    marker = tmp_path / _ACCOUNT_MARKER
    original = marker.read_bytes()
    assert len(original) == 64 and marker.stat().st_mode & 0o077 == 0
    assert b"fixture" not in original and b"example.invalid" not in original
    _remember_account(tmp_path, {**account, "email": "updated@example.invalid"}, selected)
    with pytest.raises(CodexAppServerError, match="account_changed"):
        _remember_account(tmp_path, account, {**selected, "sessions": [{**selected["sessions"][0], "userId": "fixture-2"}]})
    assert marker.read_bytes() == original

    fallback = tmp_path / "fallback"
    fallback.mkdir()
    _remember_account(fallback, account, {})
    _remember_account(fallback, {**account, "email": "Fixture-Owner@Example.Invalid"}, {})
    with pytest.raises(CodexAppServerError, match="account_changed"):
        _remember_account(fallback, {**account, "email": "someone-else@example.invalid"}, {})
