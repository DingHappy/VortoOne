"""Concurrent claims and recovery of channel supplements against an isolated Board."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from src.workflow.board.store import Board, WorkChanged

OWNER = {"type": "person", "id": "owner"}
SOURCE = {"type": "message", "channelId": "c", "threadId": "th", "messageId": "m"}
WORK = {"title": "Login copy", "assignee": {"type": "agent", "id": "agent-id"}}
CARD = {"id": "dlv1", "task": "orig", "branch": "branch1", "round": 1, "staff": "alex",
        "agent": "agent-id", "project": "Example", "channel": "c", "thread": "th", "state": "open", "continues": None}


def _review(board, card, revision):
    with board.channel_delivery_write(card, OWNER, WORK, SOURCE) as (conn, issue, previous):
        board.attach_channel_review(conn, card, issue, f"review-{revision}", revision, OWNER["id"], "Summary")


@pytest.fixture
def pending(tmp_path):
    board = Board(str(tmp_path))
    board.begin_intake("orig", OWNER, WORK, SOURCE, "Example", None)
    [issue] = board.issues()
    for seq in (2, 1):
        message = dict(task_id="orig", number=1, channel="c", thread="th", project="Example", actor_id="owner",
                       agent_id="agent-id", staff="alex", message_id=f"m{seq}", sequence=seq, reply_to="m", digest="sha")
        assert board.record_addition(**message)
        assert not board.record_addition(**message)
    assert not board.pending_addition_tasks()
    _review(board, CARD, 1)
    assert board.pending_addition_tasks() == ["orig"]
    return board, issue["id"]


def test_reserve_claims_the_whole_ordered_batch_for_only_one_writer(pending):
    board, issue_id = pending
    batch = ["m1", "m2"]
    assert [r["message_id"] for r in board.pending_additions("orig")] == batch
    for messages, card, version in [(batch[:1], CARD, 1), (batch, CARD, 2), (batch, {**CARD, "branch": "other"}, 1)]:
        with pytest.raises(WorkChanged):
            board.reserve_additions("orig", messages, "wrong", card, version)
    ready = Barrier(2)

    def claim(writer):
        ready.wait(timeout=10)
        try:
            Board(board.root).reserve_additions("orig", batch, writer, CARD, 1)
            return writer
        except WorkChanged:
            return None

    with ThreadPoolExecutor(2) as pool:
        [writer] = [name for name in pool.map(claim, ["first", "second"]) if name]
    board.reserve_additions("orig", batch, writer, CARD, 1)  # restart before the runner got the claim
    assert {r["next_task"] for r in board.pending_additions("orig")} == {writer}
    card = {**CARD, "id": "dlv2", "task": writer, "branch": "branch2", "continues": CARD["branch"]}
    with pytest.raises(WorkChanged):
        _review(board, {**card, "continues": "wrong"}, 2)
    assert board.additions_pending(issue_id)
    assert board.message_task(issue_id)["task_id"] == writer
    _review(board, card, 2)
    assert not board.additions_pending(issue_id)
    assert board.message_task(issue_id)["revision"] == 2
    assert len(board.issues()) == 1
    board.delete(issue_id)
    assert board.has_addition("c", "alex", "m1")


def test_withdrawal_is_scoped_and_cannot_change_running_inputs(pending):
    board, issue_id = pending

    def withdraw(message_id, actor_id="owner"):
        return board.withdraw_addition(channel="c", thread="th", staff="alex", actor_id=actor_id, message_id=message_id)

    assert not withdraw("m1", "other")
    assert withdraw("m1") and not withdraw("m1")
    board.reserve_additions("orig", ["m2"], "second", CARD, 1)
    assert not withdraw("m2")
    board.finish_intake("second", issue_id, restore=True, canceled=False)
    assert board.additions_pending(issue_id) and board.message_task(issue_id)["task_id"] == "review-1"
    with pytest.raises(WorkChanged):
        board.reserve_additions("orig", ["m2"], "second", CARD, 1)
    assert withdraw("m2") and not board.additions_pending(issue_id)
    assert board.has_addition("c", "alex", "m2")


def test_same_topic_with_two_candidates_needs_an_exact_reply_and_unchanged_scope(pending):
    board, original_id = pending
    board.begin_intake("other", OWNER, WORK, {**SOURCE, "messageId": "later"}, "Example", None)
    message = dict(task_id="other", number=1, channel="c", thread="th", project="Example", actor_id="owner",
                   agent_id="agent-id", staff="alex", message_id="follow", sequence=7, digest="sha")
    assert not board.record_addition(**message, reply_to=None)
    assert not board.record_addition(**message, reply_to="m")
    assert board.record_addition(**message, reply_to="later")
    assert board.pending_additions("other")[0]["issue_id"] != original_id
    board.update(original_id, OWNER, {"title": "Changed constraints"})
    with pytest.raises(WorkChanged):
        board.reserve_additions("orig", ["m1", "m2"], "new", CARD, 1)
    assert board.message_task(original_id)["task_id"] == "review-1"


def test_polling_does_not_create_or_migrate_a_legacy_board(tmp_path):
    board = Board(str(tmp_path))
    assert not board.pending_addition_tasks() and not board.path.exists()
    board.path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(board.path)) as db:
        db.execute("CREATE TABLE legacy_data(title TEXT)")
        db.execute("INSERT INTO legacy_data VALUES ('existing')")
        db.commit()
        before = board.path.read_bytes()
        assert not board.additions_pending("missing") and not board.pending_additions("missing")
        assert not board.has_addition("c", "alex", "m1") and board.path.read_bytes() == before
        board.issues()  # ordinary write-capable open installs the new schema
        assert db.execute("SELECT title FROM legacy_data").fetchone()[0] == "existing"
        assert db.execute("SELECT count(*) FROM channel_additions").fetchone()[0] == 0
