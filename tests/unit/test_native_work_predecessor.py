"""Channel native continuation must follow the current Work, not just its topic."""
import asyncio

from src.agents import team_engines
from src.workflow.board.channel_deliveries import channel_review_id, delivery_work, previous_work_delivery
from src.workflow.board.store import Board
from src.workflow.staff.projects import target
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_channel_delivery_work import (  # noqa: F401
    _client, _deliver, _say, _until, alex, home, project, team,
)


async def test_only_the_displaced_review_of_the_running_work_is_eligible(team, alex, monkeypatch):
    async with _client(team) as owner:
        first, initial, v1 = await _deliver(owner, team, "请修改 app.txt，保留原文，末尾追加一行 mobile=enabled，保留末尾换行。")
        work = await _until(lambda: delivery_work(team.root, v1))
        _, prior, v2 = await _deliver(owner, team, "请在刚才交付的 app.txt 末尾再追加一行 tablet=enabled，保留已有内容和末尾换行。",
                                      thread=first["id"])
        second = await _until(lambda: delivery_work(team.root, v2))
        assert second["issueId"] == work["issueId"] and second["revision"] == 2
        started, release = asyncio.Future(), asyncio.Event()
        developer = team_engines.run_developer

        async def wait(*args, **kwargs):
            started.set_result(kwargs["child_id"])
            await asyncio.wait_for(release.wait(), 15)
            return await developer(*args, **kwargs)

        monkeypatch.setattr(team_engines, "run_developer", wait)
        await _say(owner, team, "@alex 请继续修改 app.txt，保留上一版改动和其余内容。", threadId=first["id"])
        ledger = TaskLedger(team.root)
        current = ledger.load(await asyncio.wait_for(started, 15))
        registered = target("Example")
        delivery = prior.collaboration["delivery"]
        branch, head = delivery["branch"], delivery["head"]

        def lookup(start=branch, commit=head, project=registered):
            return previous_work_delivery(team.root, current, project, start, commit)

        try:
            result = lookup()
            assert result and result["id"] == v2 and result["task"] == prior.id
            assert lookup(initial.collaboration["delivery"]["branch"], initial.collaboration["delivery"]["head"]) is None
            assert lookup(commit="0" * 40) is None
            assert lookup(project={**registered, "repo_root": "/other"}) is None
            with Board(team.root)._db(write=True) as conn:
                conn.execute("UPDATE channel_intakes SET prior_task_id = 'unrelated' WHERE execution_id = ?", (current.id,))
            assert lookup() is None
            with Board(team.root)._db(write=True) as conn:
                conn.execute("UPDATE channel_intakes SET prior_task_id = ? WHERE execution_id = ?",
                             (channel_review_id(v2), current.id))
            load = TaskLedger.load

            def stale(self, task_id, **kwargs):
                task = load(self, task_id, **kwargs)
                if task_id == prior.id:
                    task.status = "failed"
                return task

            with monkeypatch.context() as patch:
                patch.setattr(TaskLedger, "load", stale)
                assert lookup() is None
            assert lookup() == result
        finally:
            release.set()
            await _until(lambda: ledger.load(current.id).status in {"done", "failed"}, timeout=30)
        assert ledger.load(current.id).status == "done"
        assert lookup() is None
