"""Synthetic desktop pairings only. No live account or workspace is needed."""

from __future__ import annotations

import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest

from src.gateway import desktop_outbox
from src.gateway.desktop_outbox import Outbox, OutboxError
from src.gateway.mobile_session_store import NativeSessionStore
from src.utils.state_dir import state_dir

ORIGIN = "https://account.example.test"
ROUTE = "a" * 32
DEVICE = {
    "account": "local-test-member",
    "host": "paired-host-test",
    "key": "local-test-device-key",
    "cookie": "local-test-session",
    "permit": "c" * 64,
}
POST = {"op": "send", "channelId": "shared", "clientId": "local-1", "text": "pending test message"}
DM = {**POST, "op": "dm_send", "clientId": "local-2", "memberId": "peer", "text": "待发送私信"}
EMPTY = {"channels": [], "members": {}, "items": []}


def folder(root):
    return state_dir(root) / "desktop-workspaces"


def remember(box):
    box.remember(
        ROUTE,
        DEVICE,
        {"op": "channels"},
        {
            "channels": [
                {"id": "shared", "name": "private group", "lastMessage": "hidden history"}
            ],
            "messages": [{"text": "not a draft"}],
        },
    )
    box.remember(
        ROUTE,
        DEVICE,
        {"op": "members", "channelId": "shared"},
        {
            "members": [
                {
                    "id": "peer",
                    "name": "example peer",
                    "unread": 99,
                    "mine": False,
                    "email": "private@example.test",
                    "body": "also hidden",
                }
            ],
        },
    )


def test_restart_restores_only_unsent_text_and_minimal_encrypted_roster(tmp_path):
    box = Outbox(tmp_path, ORIGIN)
    remember(box)
    first = box.enqueue(ROUTE, DEVICE, POST)
    second = box.enqueue(ROUTE, DEVICE, DM)
    assert datetime.fromisoformat(first["createdAt"]).utcoffset() == timedelta()
    for name in ("messages", "dm_messages", "read", "send", "dm_send"):
        box.remember(ROUTE, DEVICE, {"op": name}, {"messages": [{"text": "never persist this"}]})
    restored = Outbox(tmp_path, ORIGIN)
    assert restored.snapshot(ROUTE, {**DEVICE, "cookie": "new session"}) == {
        "channels": [{"id": "shared", "name": "private group"}],
        "members": {"shared": [{"id": "peer", "name": "example peer", "mine": False}]},
        "items": [first, second],
    }
    files = list(folder(tmp_path).glob("outbox-*"))
    assert {p.suffix for p in files} == {".bin", ".key"}
    for path in files:
        if os.name == "posix":
            assert path.stat().st_mode & 0o077 == 0
        for text in (
            *DEVICE.values(),
            ROUTE,
            POST["text"],
            DM["text"],
            "private group",
            "example peer",
        ):
            assert text.encode() not in path.read_bytes() and text not in path.name
    assert restored.remove(ROUTE, DEVICE, first["clientId"])
    assert not restored.remove(ROUTE, DEVICE, first["clientId"])
    restored.remember(ROUTE, DEVICE, {"op": "channels"}, {"channels": []})
    # A stale roster response cannot resurrect revoked choices or remove a pending draft.
    restored.remember(
        ROUTE,
        DEVICE,
        {"op": "members", "channelId": "shared"},
        {"members": [{"id": "peer", "name": "stale"}]},
    )
    assert Outbox(tmp_path, ORIGIN).snapshot(ROUTE, DEVICE) == {**EMPTY, "items": [second]}
    restored.clear(ROUTE, DEVICE)
    assert not list(folder(tmp_path).glob("outbox-*"))
    assert restored.snapshot(ROUTE, DEVICE) == EMPTY


@pytest.mark.parametrize("field", ["origin", "route", "host", "account", "key"])
def test_pairing_scope_isolated_even_if_both_files_move(tmp_path, field):
    box = Outbox(tmp_path, ORIGIN)
    remember(box)
    original = box.enqueue(ROUTE, DEVICE, POST)
    before = set(folder(tmp_path).glob("outbox-*"))
    other = Outbox(tmp_path, "http://127.0.0.1:12345" if field == "origin" else ORIGIN)
    route = "b" * 32 if field == "route" else ROUTE
    record = {**DEVICE, field: "another"} if field in DEVICE else DEVICE
    assert other.snapshot(route, record) == EMPTY
    other.enqueue(route, record, {**POST, "text": "separate pairing"})
    copies = set(folder(tmp_path).glob("outbox-*")) - before
    assert len(copies) == 2
    for target in copies:
        shutil.copyfile(next(p for p in before if p.suffix == target.suffix), target)
    with pytest.raises(OutboxError, match="^storage$"):
        other.snapshot(route, record)
    other.clear(route, record)
    assert box.snapshot(ROUTE, DEVICE)["items"] == [original]


def test_idempotent_retries_and_capacity_preserve_pending_items(tmp_path, monkeypatch):
    box = Outbox(tmp_path, ORIGIN)
    monkeypatch.setattr(desktop_outbox, "MAX_ITEMS", 2)
    first = box.enqueue(ROUTE, DEVICE, {**POST, "text": "  " + POST["text"] + "  "})
    second = box.enqueue(ROUTE, DEVICE, DM)
    assert box.enqueue(ROUTE, DEVICE, POST) == first
    assert box.fail(ROUTE, DEVICE, DM["clientId"])
    assert box.enqueue(ROUTE, DEVICE, DM) == {**second, "failed": True}
    for variation in (
        {"text": "another"},
        {"channelId": "other"},
        {"memberId": "other"},
        {"op": "send", "memberId": None},
    ):
        changed = {k: v for k, v in {**DM, **variation}.items() if v is not None}
        with pytest.raises(OutboxError, match="^conflict$"):
            box.enqueue(ROUTE, DEVICE, changed)
    with pytest.raises(OutboxError, match="^full$"):
        box.enqueue(ROUTE, DEVICE, {**POST, "clientId": "new"})
    restored = Outbox(tmp_path, ORIGIN)
    assert restored.snapshot(ROUTE, DEVICE)["items"] == [first, {**second, "failed": True}]
    assert restored.fail(ROUTE, DEVICE, DM["clientId"], False)
    assert restored.snapshot(ROUTE, DEVICE)["items"] == [first, second]


@pytest.mark.parametrize(
    "fields",
    [
        {"op": "messages"},
        {"op": "dm_send"},
        {"channelId": ""},
        {"channelId": " "},
        {"clientId": "not valid"},
        {"clientId": "x" * 101},
        {"clientId": None},
        {"text": ""},
        {"text": " "},
        {"text": "x" * 2001},
        {"text": "@someone"},
        {"text": "＠someone"},
        {"text": "/run"},
        {"text": "https://example.invalid"},
        {"text": "password=example"},
        {"attachments": []},
        {"failed": True},
    ],
)
def test_invalid_or_unsafe_requests_never_enter_the_queue(tmp_path, fields):
    box = Outbox(tmp_path, ORIGIN)
    with pytest.raises(OutboxError, match="^invalid$"):
        box.enqueue(ROUTE, DEVICE, {**POST, **fields})
    assert box.snapshot(ROUTE, DEVICE) == EMPTY


@pytest.mark.parametrize("field", ["host", "account", "key"])
def test_unpaired_or_incomplete_identity_cannot_queue(tmp_path, field):
    with pytest.raises(OutboxError, match="^invalid$"):
        Outbox(tmp_path, ORIGIN).enqueue(ROUTE, {**DEVICE, field: ""}, POST)


@pytest.mark.parametrize("fault", ["corrupt", "missing-key", "wrong-key", "oversize"])
def test_damaged_outbox_cannot_be_overwritten_as_empty(tmp_path, fault):
    box = Outbox(tmp_path, ORIGIN)
    box.enqueue(ROUTE, DEVICE, POST)
    blob = next(folder(tmp_path).glob("*.bin"))
    key = next(folder(tmp_path).glob("*.key"))
    if fault == "corrupt":
        blob.write_bytes(b"bad ciphertext")
    elif fault == "missing-key":
        key.unlink()
    elif fault == "wrong-key":
        key.write_bytes(b"x" * 32)
    else:
        with blob.open("ab") as file:
            file.truncate(desktop_outbox._MAX_FILE + 1)
    previous = blob.read_bytes()
    with pytest.raises(OutboxError, match="^storage$"):
        box.snapshot(ROUTE, DEVICE)
    with pytest.raises(OutboxError, match="^storage$"):
        box.enqueue(ROUTE, DEVICE, DM)
    assert blob.read_bytes() == previous
    box.clear(ROUTE, DEVICE)
    assert box.snapshot(ROUTE, DEVICE) == EMPTY


@pytest.mark.parametrize("fault", ["replace", "fsync", "noop", "unavailable"])
def test_atomic_failures_never_report_success_or_lose_old_draft(tmp_path, monkeypatch, fault):
    box = Outbox(tmp_path, ORIGIN)
    item = box.enqueue(ROUTE, DEVICE, POST)

    def failure(*args):
        raise OSError("private simulated disk failure")

    with monkeypatch.context() as patch:
        if fault == "noop":
            patch.setattr(NativeSessionStore, "_write", lambda *_: None)
        elif fault == "unavailable":
            patch.setattr(NativeSessionStore, "available", staticmethod(lambda: False))
        else:
            patch.setattr(os, fault, failure)
        for method, arg in (
            (box.enqueue, DM),
            (box.remove, POST["clientId"]),
            (box.fail, POST["clientId"]),
        ):
            with pytest.raises(OutboxError, match="^storage$"):
                method(ROUTE, DEVICE, arg)
    assert not list(folder(tmp_path).glob(".native-sessions-*"))
    assert Outbox(tmp_path, ORIGIN).snapshot(ROUTE, DEVICE)["items"] == [item]


@pytest.mark.skipif(os.name == "nt", reason="symlinks require Windows developer mode")
def test_symlink_failure_is_lazy_and_does_not_touch_its_target(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    directory = folder(tmp_path)
    directory.parent.mkdir(parents=True, exist_ok=True)
    directory.symlink_to(target, target_is_directory=True)
    box = Outbox(tmp_path, ORIGIN)
    with pytest.raises(OutboxError, match="^storage$"):
        box.enqueue(ROUTE, DEVICE, POST)
    assert not list(target.iterdir())


def test_independent_managers_serialize_read_modify_write(tmp_path):
    def enqueue(i):
        box = Outbox(tmp_path, ORIGIN)
        return box.enqueue(ROUTE, DEVICE, {**POST, "clientId": f"client-{i % 8}"})

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(enqueue, range(16)))
    assert results[:8] == results[8:]
    items = Outbox(tmp_path, ORIGIN).snapshot(ROUTE, DEVICE)["items"]
    assert len(items) == 8
    assert {row["clientId"] for row in items} == {row["clientId"] for row in results}


@pytest.mark.parametrize("field", ["items", "members", "channels", "duplicate"])
def test_invalid_decrypted_shape_cannot_trigger_replay(tmp_path, field):
    box = Outbox(tmp_path, ORIGIN)
    remember(box)
    box.enqueue(ROUTE, DEVICE, POST)
    store = desktop_outbox._Store(tmp_path, desktop_outbox._scope(ORIGIN, ROUTE, DEVICE))
    data = store._read()
    if field == "duplicate":
        data["items"] *= 2
    elif field == "members":
        data["members"]["shared"][0]["unread"] = 9
    elif field == "channels":
        data["channels"].append(None)
    else:
        del data["items"][0]["clientId"]
    store._write(data)
    with pytest.raises(OutboxError, match="^storage$"):
        box.snapshot(ROUTE, DEVICE)


def test_directory_limits_do_not_discard_pending_messages(tmp_path, monkeypatch):
    box = Outbox(tmp_path, ORIGIN)
    remember(box)
    box.enqueue(ROUTE, DEVICE, DM)
    saved = box.snapshot(ROUTE, DEVICE)
    monkeypatch.setattr(desktop_outbox, "_MAX_ROSTER", 50)
    with pytest.raises(OutboxError, match="^full$"):
        box.remember(
            ROUTE,
            DEVICE,
            {"op": "members", "channelId": "shared"},
            {"members": [{"id": "other", "name": "b" * 100}]},
        )
    assert box.snapshot(ROUTE, DEVICE) == saved
