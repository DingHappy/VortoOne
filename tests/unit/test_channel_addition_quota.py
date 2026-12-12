"""A quota retry keeps only the original execution's unclaimed supplements."""
import time
from types import SimpleNamespace

import pytest

from src.agents import team_engines
from src.web import app_seat_handover
from src.workflow.board.store import Board
from tests.unit.test_additions_store import OWNER, SOURCE, WORK
from tests.unit.test_channel_addition_recovery import _queued
from tests.unit.test_channel_delivery_work import _client, _until, alex, home, project, team  # noqa: F401
from tests.unit.test_seat_handover import _recovered, _waits


async def test_addition_follows_the_same_seat_quota_retry_only_once(team, alex, monkeypatch):
    async def limited(*args, **kwargs):
        return SimpleNamespace(text="", networked=False, error="usage limit reached", rate_limited=True)

    board = Board(team.root)
    async with _client(team) as owner:
        with monkeypatch.context() as hold:
            hold.setattr(team_engines, "run_developer", limited)
            _, note, task = await _queued(team, owner, hold)
            await _until(lambda: _waits(team).next_at(), timeout=30)
        [issue] = board.issues()
        [pending] = board.pending_additions(task.id)
        assert pending["source_round"] == 1 and not pending["next_task"]
        _recovered(team)
        app_seat_handover.wake(team.root, now=time.time() + 4000)
        [resumed] = board.pending_additions(task.id)
        assert resumed["source_round"] == 2 and resumed["message_id"] == note["id"]
        await _until(lambda: not board.additions_pending(issue["id"]), timeout=30)
        assert len(board.issues()) == 1 and board.message_task(issue["id"])["revision"] == 2
        assert len(alex.calls) == 2 and "移动端操作" not in alex.calls[0] and "移动端操作" in alex.calls[1]


@pytest.mark.parametrize(("limited", "retry"), [(False, 2), (True, 3)])
def test_an_ordinary_failure_or_skipped_round_cannot_move_additions(tmp_path, limited, retry):
    board = Board(str(tmp_path))
    board.begin_intake("task", OWNER, WORK, SOURCE, "Example", None)
    [issue] = board.issues()
    assert board.record_addition(task_id="task", number=1, channel="c", thread="th", project="Example",
                                 actor_id="owner", agent_id="agent-id", staff="alex", message_id="added",
                                 sequence=2, reply_to="m", digest="digest")
    board.finish_intake("task", issue["id"], restore=True, canceled=False, quota_round=1 if limited else None)
    board.begin_intake("task", OWNER, WORK, SOURCE, "Example", None, retry_round=retry)
    [pending] = board.pending_additions("task")
    assert pending["source_round"] == 1 and not pending["next_task"]
