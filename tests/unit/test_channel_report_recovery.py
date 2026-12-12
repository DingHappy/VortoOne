"""Channel report recovery, source selection and withdrawal with the real task pool."""
import asyncio

from src.web import app_channel_relays, app_channel_reports
from src.workflow.board.channel_tasks import sync_message_task
from src.workflow.board.store import Board
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_channel_agents_answer import (  # noqa: F401
    _agent_replies, _client, _say, _tasks, _until, home, team,
)
from tests.unit.test_channel_report_flow import ADDITION, REPORT, _card, _submitted, reports  # noqa: F401


async def test_unfinished_batch_blocks_old_review_and_resumes_once_after_sweep(team, reports, monkeypatch):
    # Simulate exit after the task was saved but before starting its continuation.
    async def sync_only(root, tid):
        sync_message_task(root, TaskLedger(root).load(tid))

    async with _client(team) as owner:
        with monkeypatch.context() as stopped:
            stopped.setattr(app_channel_reports, "complete", sync_only)
            original = await _say(owner, team, REPORT)
            await _until(lambda: reports.calls)
            note = await _say(owner, team, ADDITION, threadId=original["id"])
            [receipt] = _agent_replies(team, team.owner, original["id"])[-1:]
            assert receipt["meta"]["replyTo"] == note["id"]
            await _say(owner, team, "@helper 加上统计口径。", threadId=original["id"], replyTo=receipt["id"])
            reports.release.set()
            card = await _card(owner, team)
            await _submitted(team, card, 1)
            card = await _card(owner, team)
            assert card["pendingAdditions"] and card["reviewHint"] == "updating"
            [task] = _tasks(team)
            board = Board(team.root)
            assert board.pending_report_tasks() == [task.id]
            assert len(board.pending_additions(task.id)) == 2
            review = f"{team.base}/issues/{card['issueId']}/review"
            for action in ("accept", "rework"):
                stale = {"taskId": task.id, "action": action, "revision": 1, "note": "核对数据"}
                assert (await owner.post(review, json=stale)).status_code == 409

        await asyncio.gather(app_channel_relays.sweep(team.root), app_channel_relays.sweep(team.root))
        await _submitted(team, card, 2)
        await app_channel_relays.sweep(team.root)
        assert not board.pending_report_tasks()
        assert reports.calls[1]["requestedChanges"].splitlines() == ["差评单列，按周统计。", "加上统计口径。"]
        assert len(reports.calls) == 2 and not team.seen.prompts


async def test_only_direct_reply_in_scope_can_withdraw_before_next_round(team, reports):
    async with _client(team) as owner:
        other = await _say(owner, team, "另一个讨论")
        original = await _say(owner, team, REPORT)
        await _until(lambda: reports.calls)
        extra = await _say(owner, team, ADDITION, threadId=original["id"])
        command = "@helper 撤回这条补充"
        await _say(owner, team, command, threadId=other["id"], replyTo=extra["id"])
        assert (await _card(owner, team))["pendingAdditions"]
        await _say(owner, team, command, threadId=original["id"], replyTo=extra["id"])
        card = await _card(owner, team)
        assert not card.get("pendingAdditions")
        reports.release.set()
        await _submitted(team, card, 1)
        assert (await _card(owner, team))["reviewHint"] == "yours"
        assert len(reports.calls) == 1


async def test_topic_change_does_not_silently_amend_the_only_report(team, reports):
    async with _client(team) as owner:
        original = await _say(owner, team, REPORT)
        await _until(lambda: reports.calls)
        await _say(owner, team, "接下来讨论另一条产品线")
        uncertain = await _say(owner, team, ADDITION)
        [hint] = _agent_replies(team, team.owner, uncertain["id"])
        assert "回复" in hint["body"]
        assert not (await _card(owner, team)).get("pendingAdditions")
        await _say(owner, team, ADDITION, replyTo=original["id"])
        card = await _card(owner, team)
        assert card["pendingAdditions"]
        reports.release.set()
        await _submitted(team, card, 2)
        assert len(reports.calls) == 2 and not team.seen.prompts
