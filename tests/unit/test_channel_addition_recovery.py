"""Channel additions only resume after a durable delivery. Failed revisions stay blocked."""
import asyncio

import pytest

from src.agents import team_engines
from src.web import app_channel_agents, app_channel_relays, app_work_inbox
from src.workflow.board.store import Board
from tests.unit.test_channel_delivery_work import (  # noqa: F401
    _agent_replies, _client, _say, _tasks, _until, alex, home, project, team,
)


def _attempts(team):
    return [task for task in _tasks(team) if task.collaboration["dispatch"].get("channel_mention_by")]


async def _queued(team, client, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()
    run = team_engines.run_developer

    async def wait(*args, **kwargs):
        started.set()
        await asyncio.wait_for(release.wait(), 20)
        return await run(*args, **kwargs)

    monkeypatch.setattr(team_engines, "run_developer", wait)
    root = (await _say(client, team, "@alex 请修改 app.txt 的登录说明"))["id"]
    await asyncio.wait_for(started.wait(), 15)
    try:
        note = await _say(client, team, "@alex 请补充移动端操作", threadId=root, replyTo=root)
        [task] = _tasks(team)
        [addition] = Board(team.root).pending_additions(task.id)
        assert addition["message_id"] == note["id"] and not addition["next_task"]
        return root, note, task
    finally:
        release.set()


async def _pause_after_delivery(team, owner, monkeypatch):
    """Hold additions after the first delivery; return a release that lets them resume.

    One finished task reaches the completion callback more than once (each terminal save schedules it), so the
    stub must stay until the caller has checked the paused state: restoring it as soon as the first call landed
    let a later call resume the additions early under load.
    """
    # Seeing the Board projection alone does not mean the worker callback has returned.
    stopped = asyncio.Event()
    real = app_channel_agents.resume_additions

    def stop_before_claim(*args):
        stopped.set()
        return True

    monkeypatch.setattr(app_channel_agents, "resume_additions", stop_before_claim)
    root, note, task = await _queued(team, owner, monkeypatch)
    await asyncio.wait_for(stopped.wait(), 30)
    [issue] = Board(team.root).issues()
    assert issue["status"] == "in_review"
    assert len(_attempts(team)) == 1

    def release():
        monkeypatch.setattr(app_channel_agents, "resume_additions", real)

    return root, note, task, issue, release


async def test_deferred_delivery_blocks_old_review_and_recovers_only_once(team, alex, monkeypatch):
    board = Board(team.root)
    async with _client(team) as owner:
        root, note, task, issue, release = await _pause_after_delivery(team, owner, monkeypatch)
        detail = f"{team.base}/issues/by-number/{issue['number']}"
        review = f"{team.base}/issues/{issue['id']}/review"
        prior = (await owner.get(detail)).json()["channelDispatch"]
        assert not prior.get("canAccept") and prior["pendingAdditions"] and not prior.get("basisChanged")
        assert not any(i["kind"] == "work_review" for i in app_work_inbox.items(team.root, alex.actor))
        old = {"action": "accept", "revision": 1, "taskId": prior["taskId"]}
        assert (await owner.post(review, json=old)).status_code == 409
        card = (await owner.get(f"{team.channel}/delivery-cards/{prior['channelDeliveryId']}")).json()
        assert card["work"]["pendingAdditions"] and not card["work"]["current"] and not card["canPublish"]
        release()
        await app_channel_relays.sweep(team.root)
        await app_channel_relays.sweep(team.root)
        await _until(lambda: not board.additions_pending(issue["id"]), timeout=30)
        assert len(alex.calls) == 2 and not board.pending_additions(task.id)
        await app_channel_relays.sweep(team.root)
        current = (await owner.get(detail)).json()["channelDispatch"]
        assert current["canAccept"] and current["revision"] == 2
        assert len(alex.calls) == 2 and "移动端操作" in alex.calls[-1]


async def test_failed_continuation_keeps_old_review_blocked_until_explicit_withdrawal(team, alex, monkeypatch):
    board = Board(team.root)
    async with _client(team) as owner:
        root, note, task, issue, release = await _pause_after_delivery(team, owner, monkeypatch)

        async def fail(*args, **kwargs):
            raise ValueError("测试中断")

        monkeypatch.setattr(team_engines, "run_developer", fail)
        release()
        await app_channel_relays.sweep(team.root)
        await _until(lambda: len(_attempts(team)) == 2 and board.issue(issue["id"])["status"] == "in_review", timeout=30)
        assert board.additions_pending(issue["id"])
        [stop] = app_work_inbox.items(team.root, alex.actor)
        assert stop["kind"] == "work_blocked" and stop["source"]["threadId"] == root
        assert "测试中断" not in str(stop)
        detail = f"{team.base}/issues/by-number/{issue['number']}"
        assert not (await owner.get(detail)).json()["channelDispatch"].get("canAccept")
        await _say(owner, team, "@alex 撤回这条补充", threadId=root, replyTo=note["id"])
        assert not board.additions_pending(issue["id"])
        assert [n["kind"] for n in app_work_inbox.items(team.root, alex.actor)] == ["work_review"]
        assert (await owner.get(detail)).json()["channelDispatch"]["canAccept"]
        await app_channel_relays.sweep(team.root)
        assert len(_attempts(team)) == 2


async def test_crash_after_reservation_rechecks_shared_basis(team, alex, monkeypatch):
    from src.memory import team_memory
    from src.web import app_deliveries
    from src.workflow.staff.service import channel_mention_task_id

    board = Board(team.root)
    async with _client(team) as owner:
        _, note, task, issue, release = await _pause_after_delivery(team, owner, monkeypatch)
        [row] = board.pending_additions(task.id)
        card = app_deliveries._store(team.root).get(row["delivery_id"])
        next_id = channel_mention_task_id(team.channel_id, note["id"], "alex")
        board.reserve_additions(task.id, [note["id"]], next_id, card, row["revision"])
        team_memory.share(team.root, "product", "团队已更改登录规则", "owner")
        release()
        await app_channel_relays.sweep(team.root)
        assert len(_attempts(team)) == 1
        assert board.issue(issue["id"])["status"] == "in_review"
        assert board.additions_pending(issue["id"])


async def test_addition_can_resume_after_its_own_quota_pause(team, alex, monkeypatch):
    import time
    from types import SimpleNamespace

    from src.web import app_seat_handover
    from tests.unit.test_seat_handover import _recovered, _waits

    board = Board(team.root)
    writer = team_engines.run_developer

    async def limited(*args, **kwargs):
        return SimpleNamespace(text="", networked=False, error="usage limit reached", rate_limited=True)

    async with _client(team) as owner:
        _, _, _, issue, release = await _pause_after_delivery(team, owner, monkeypatch)
        monkeypatch.setattr(team_engines, "run_developer", limited)
        release()
        await app_channel_relays.sweep(team.root)
        await _until(lambda: _waits(team).next_at(), timeout=30)
        assert board.additions_pending(issue["id"])
        monkeypatch.setattr(team_engines, "run_developer", writer)
        _recovered(team)
        app_seat_handover.wake(team.root, now=time.time() + 4000)
        assert board.message_task(issue["id"])["state"] == "in_progress"
        await _until(lambda: not board.additions_pending(issue["id"]), timeout=30)
        assert board.message_task(issue["id"])["revision"] == 2
        assert len(alex.calls) == 2 and "移动端操作" in alex.calls[1]


@pytest.mark.parametrize("change", ["deleted", "revoked"])
async def test_sweep_never_recreates_removed_work_or_runs_with_revoked_access(team, alex, monkeypatch, change):
    board = Board(team.root)
    async with _client(team) as owner:
        # Simulate a stopped process: the held resume keeps even a duplicate terminal callback
        # suspended until after access changes and the explicit startup sweep.
        thread, _, task, issue, release = await _pause_after_delivery(team, owner, monkeypatch)
        if change == "deleted":
            assert (await owner.delete(f"{team.base}/issues/{issue['id']}")).status_code == 204
        else:
            assert (await owner.delete(f"{team.channel}/members/agents/{alex.agent}")).status_code == 204
            from src.web import app_channels
            service = app_channels.channels(team.root)
            assert "alex" not in service.agents_here(alex.actor, team.channel_id)
            assert len(_attempts(team)) == 1, "continued during removal"
        prior = _agent_replies(team, team.owner, thread)
        assert len(_attempts(team)) == 1, "continued before sweep"
        release()
        await app_channel_relays.sweep(team.root)
        assert _agent_replies(team, team.owner, thread) == prior
        assert len(_attempts(team)) == len(alex.calls) == 1
        if change == "deleted":
            assert board.issues() == []
        else:
            assert board.additions_pending(issue["id"])
            assert not board.pending_additions(task.id)[0]["next_task"]
