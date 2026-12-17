"""Exercise the channel → live inbox → retry path with real projections and a local fake worker."""
import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from src.agents import team_engines
from src.web import app_member_push, app_work_inbox
from src.web.app_member_realtime import watch_inbox
from src.workflow.board.channel_deliveries import finish_intake
from src.workflow.board.store import Board
from src.workflow.members import inbox_events
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_channel_delivery_work import (  # noqa: F401
    _client, _deliver, _say, _until, alex, home, project, team,
)


@pytest.mark.parametrize("allow", [True, False])
async def test_one_private_stop_per_attempt_then_clear_on_retry(team, alex, monkeypatch, allow):
    developer = team_engines.run_developer
    running, release = asyncio.Event(), asyncio.Event()

    async def no_patch(*args, **kwargs):
        running.set()
        await asyncio.wait_for(release.wait(), timeout=15)
        return SimpleNamespace(text="PRIVATE agent result", networked=False, error="")

    monkeypatch.setattr(team_engines, "run_developer", no_patch)
    monkeypatch.setattr(app_member_push, "work_alert_allowed", lambda *_: allow)
    # A channel event would be suppressed for this viewer. The personal wake must still arrive.
    subscriber = inbox_events.subscribe(team.root, alex.actor.id, is_channel_watched=lambda _: True)
    frames = []

    class Socket:
        async def send_json(self, frame):
            frames.append(frame["event"])

    class Delivery:
        clear = subscriber.clear
        step = 0

        async def wait(self, timeout):
            self.step += 1
            if self.step == 1:
                self.first = await _say(owner, team, "@alex 修改测试并提交改动")
                await asyncio.wait_for(running.wait(), timeout=15)
                subscriber.clear()
                release.set()
                [self.notice] = await _until(lambda: app_work_inbox.items(team.root, alex.actor), timeout=30)
                assert await subscriber.wait(timeout=1)
                url = team.base + "/notifications/" + self.notice["id"] + "/read"
                current = await owner.post(url, json={"read": True})
                assert current.status_code == 200 and self.notice["source"]["messageId"] in current.text
                assert (await member.post(url, json={"read": True})).status_code in {403, 404}
                page = await member.get(team.base + "/notifications?filter=waiting")
                assert page.status_code == 200 and self.notice["id"] not in page.text
            elif self.step == 2:
                # A recovery sweep must not raise the same reminder twice.
                job = Board(team.root).message_task(self.notice["source"]["issueId"])
                finish_intake(team.root, TaskLedger(team.root).load(job["task_id"]))
            elif self.step == 3:
                monkeypatch.setattr(team_engines, "run_developer", developer)
                await _deliver(owner, team, "请修改 app.txt", thread=self.first["id"])
                assert await subscriber.wait(timeout=1)
                stale = await owner.post(team.base + "/notifications/" + self.notice["id"] + "/read",
                                         json={"read": True})
                assert stale.status_code == 404

    delivery = Delivery()
    async with _client(team) as owner, _client(team, team.member) as member:
        with subscriber:
            await watch_inbox(Socket(), team.root, alex.actor, lambda: delivery.step < 4, delivery)
    [stop] = [f for f in frames if f.get("notification", {}).get("kind") == "work_blocked"]
    assert stop["alert"] is allow and stop["notification"] == delivery.notice
    assert "PRIVATE" not in str(stop)
    assert [f["id"] for f in frames if f["type"] == "notification.removed"] == [delivery.notice["id"]]
    assert any(f["type"] == "notification.counts" and f["waiting"] == 1 for f in frames)


@pytest.mark.parametrize("dependency", [False, True])
async def test_failed_check_uses_the_original_receipt_and_no_test_output(team, alex, monkeypatch, dependency):
    from src.agents import codex_channel_verify
    from src.web import app_channel_tasks
    from src.workflow.members.delivery_cards import DeliveryCards

    output = codex_channel_verify.MISSING_DEPENDENCY if dependency else "PRIVATE test log"
    monkeypatch.setattr(codex_channel_verify, "verify_delivery", lambda *_: {
        "verified": False, "verify_output": output, "verify_cmd": "PRIVATE command"})
    async with _client(team) as owner:
        first, _, card = await _deliver(owner, team, "请修改 app.txt")
        work = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        [notice] = app_work_inbox.items(team.root, alex.actor)
        assert notice["kind"] == "work_blocked" and not notice["allowedActions"]
        assert notice["source"]["threadId"] == first["id"] and "PRIVATE" not in str(notice)
        assert notice["source"]["issueId"] == work["issueId"]
        from src.web import app_channels
        store = DeliveryCards(app_channels.channels(team.root).registry.directory)
        assert notice["source"]["messageId"] == store.get(card)["message"]
        assert ("无法加载依赖" if dependency else "检查未通过") in notice["latest"]["text"]
        from src.web.app_channel_board import private_work_review, private_work_signals
        from src.workflow.staff.codex_managed import _review_status
        board = Board(team.root)
        issue = board.issue(work["issueId"])
        assert issue["status"] == "in_review"
        row = {**issue, **issue["source"]}
        [visible] = private_work_signals(team.root, alex.actor, alex.agent, [row])
        assert visible["phase"] == ("dependencies" if dependency else "verification")
        status = _review_status(private_work_review(board, alex.actor, row))
        assert ("无法加载依赖" if dependency else "检查未通过") in status


def test_reading_stops_neither_creates_nor_migrates_an_old_board(tmp_path):
    board = Board(str(tmp_path))
    assert board.blocked_intakes("person") == [] and not board.path.exists()
    board.path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(board.path) as conn:
        conn.execute("CREATE TABLE legacy (id TEXT)")
    before = board.path.read_bytes()
    assert board.blocked_intakes("person") == [] and board.path.read_bytes() == before
