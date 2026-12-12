"""First delivery can race with the channel's background reconciliation worker."""
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from src.workflow.members.delivery_cards import DeliveryCards
from src.workflow.members.registry import Damaged


def _record(store, task):
    return store.record(task=task, round_number=1, channel="one", thread="topic", staff="dev",
                        agent="alex", project="demo", delivery={"branch": task})


@pytest.mark.parametrize("second", ["another", "first"])
def test_concurrent_first_delivery_keeps_each_task_once(tmp_path, monkeypatch, second):
    store = DeliveryCards(tmp_path)
    barrier = Barrier(2, timeout=10)
    real_open = os.open

    def simultaneous_open(path, flags, *args, **kwargs):
        if path == store.path and flags & os.O_EXCL:
            barrier.wait()
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", simultaneous_open)
    with ThreadPoolExecutor(max_workers=2) as workers:
        cards = list(workers.map(lambda task: _record(DeliveryCards(tmp_path), task), ["first", second]))

    assert (cards[0]["id"] == cards[1]["id"]) == (second == "first")
    assert [store.get(card["id"])["task"] for card in cards] == ["first", second]
    if os.name != "nt":
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


def test_delivery_read_during_first_schema_setup(tmp_path):
    store = DeliveryCards(tmp_path)
    assert store.latest("one", "topic") is None
    assert not store.path.exists()
    store.path.touch(mode=0o600)
    assert store.latest("one", "topic") is None
    assert store.path.stat().st_size == 0
    card = _record(store, "first")
    store.attach(card["id"], "reply")
    assert store.for_message("one", "topic", "reply") == card["id"]


@pytest.mark.skipif(os.name == "nt", reason="Creating symlinks requires Windows developer mode")
def test_first_delivery_rejects_symlink_after_initial_check(tmp_path, monkeypatch):
    store = DeliveryCards(tmp_path)
    target = tmp_path / "unrelated"
    target.touch(mode=0o600)
    real_open = os.open

    def race_open(path, flags, *args, **kwargs):
        if path == store.path and flags & os.O_EXCL:
            store.path.symlink_to(target)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", race_open)
    with pytest.raises(Damaged):
        _record(store, "first")
    assert target.read_bytes() == b""
