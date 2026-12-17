"""An owner's explicit reply to one live stop may restart that work exactly once."""
from types import SimpleNamespace

import pytest

from src.agents import codex_channel_verify, team_engines
from src.web import app_channel_tasks, app_work_inbox
from src.workflow.board.store import Board
from tests.unit.test_channel_delivery_work import (  # noqa: F401
    _agent_replies, _client, _deliver, _say, _tasks, _until, alex, home, project, team,
)


async def no_changes(*args, **kwargs):
    return SimpleNamespace(text="UNTRUSTED: missing input", networked=False, error="")


async def stopped(team, alex):
    def current():
        return next((n["source"] for n in app_work_inbox.items(team.root, alex.actor)
                     if n["kind"] == "work_blocked" and n["source"].get("allowResume")), None)

    return await _until(current, timeout=12)


async def reviewed(team, source, revision):
    def current():
        job = Board(team.root).message_task(source["issueId"])
        return job if job["state"] == "in_review" and job["revision"] == revision else None

    return await _until(current, timeout=20)


async def test_reply_restarts_only_current_work_once(team, alex, monkeypatch):
    async with _client(team) as owner:
        with monkeypatch.context() as patch:
            patch.setattr(team_engines, "run_developer", no_changes)
            detail = await _say(owner, team, "SELECTED 只处理参数默认值")
            first = await _say(owner, team, "@alex 按我回复的消息修改 app.txt，只处理 ORIGINAL",
                               replyTo=detail["id"])
            source = await stopped(team, alex)
        [notice] = app_work_inbox.items(team.root, alex.actor)
        url = team.base + "/notifications/" + notice["id"] + "/read"
        for _ in range(2):
            current = await owner.post(url, json={"read": True})
            assert current.status_code == 200 and current.json()["source"] == source
        assert first["id"] == source["threadId"]
        reply = dict(threadId=first["id"], replyTo=source["messageId"])
        await _say(owner, team, "UNRELATED 讨论", **reply)
        command = f"@alex 恢复 #{source['issueNumber']}，参数是 SUPPLEMENT"
        assert not alex.calls
        sent = await _say(owner, team, command, clientId="blocked-reply-once", **reply)
        assert (await _say(owner, team, command, clientId="blocked-reply-once", **reply))["id"] == sent["id"]
        job = await reviewed(team, source, 1)
        assert job["review_actor_id"] == alex.actor.id
        [prompt] = alex.calls
        assert "ORIGINAL" in prompt and "SUPPLEMENT" in prompt
        assert "SELECTED 只处理参数默认值\n</vortocode_untrusted_memory>" in prompt
        assert (await owner.post(url, json={"read": True})).status_code == 404
        assert "UNTRUSTED" not in prompt and "UNRELATED" not in prompt
        assert Board(team.root).issue(source["issueId"])["source"]["messageId"] == first["id"]
        [notice] = app_work_inbox.items(team.root, alex.actor)
        assert notice["kind"] == "work_review"
        before = {t.id for t in _tasks(team)}
        await _say(owner, team, command, **reply)
        assert before == {t.id for t in _tasks(team)}
        assert len(alex.calls) == 1


@pytest.mark.parametrize("failed_revision", [False, True])
async def test_previous_review_preserved_until_new_delivery(team, alex, monkeypatch, failed_revision):
    async with _client(team) as owner:
        with monkeypatch.context() as patch:
            if not failed_revision:
                patch.setattr(codex_channel_verify, "verify_delivery", lambda *_: {
                    "verified": False, "verify_output": "PRIVATE", "verify_cmd": "PRIVATE"})
            first, _, card = await _deliver(owner, team, "请修改 app.txt，保留 ORIGINAL")
            work = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
            if failed_revision:
                patch.setattr(team_engines, "run_developer", no_changes)
                await _say(owner, team, "@alex 请修改 app.txt，补充 SECOND", threadId=first["id"])
            source = await stopped(team, alex)
        assert source["issueId"] == work["issueId"]
        assert app_channel_tasks.delivery_work(team.root, card)["current"]
        await _say(owner, team, f"@alex Resume #{source['issueNumber']}: use SUPPLEMENT",
                   threadId=first["id"], replyTo=source["messageId"])
        await reviewed(team, source, 2)
        assert len(alex.calls) == 2 and "SUPPLEMENT" in alex.calls[-1]
        if failed_revision:
            assert "SECOND" in alex.calls[-1]
        assert not app_channel_tasks.delivery_work(team.root, card)["current"]


async def test_no_guessing_no_execution_on_ambiguous_or_failed_replies(team, alex, monkeypatch):
    async with _client(team) as owner:
        with monkeypatch.context() as patch:
            patch.setattr(team_engines, "run_developer", no_changes)
            first = await _say(owner, team, "@alex 请修改 app.txt，只处理 ORIGINAL")
            source = await stopped(team, alex)
        before = {t.id for t in _tasks(team)}
        number, anchor = source["issueNumber"], source["messageId"]
        for n, msg, target in [(number + 1, "输入 ok", anchor), (number, "只读，先不动代码", anchor),
                               (number, "如何调整？", anchor), (number, "", anchor), (number, "输入 ok", first["id"])]:
            await _say(owner, team, f"@alex 恢复 #{n}，{msg}", threadId=first["id"], replyTo=target)
        admitted = []
        with monkeypatch.context() as patch:
            def refuse(*args, **kwargs):
                admitted.append(True)
                raise ValueError("unavailable")

            patch.setattr("src.gateway.audit.append_audit", refuse)
            await _say(owner, team, f"@alex 恢复 #{number}，输入 ok", threadId=first["id"], replyTo=anchor)
        assert before == {t.id for t in _tasks(team)}
        assert admitted == [True]
        assert not alex.calls and await stopped(team, alex) == source


async def test_repeated_stop_keeps_prior_answers_and_never_replays_old_receipt(team, alex, monkeypatch):
    from src.workflow.tasks.tasks import TaskLedger

    async with _client(team) as owner, _client(team, team.member) as member:
        with monkeypatch.context() as patch:
            patch.setattr(team_engines, "run_developer", no_changes)
            first = await _say(owner, team, "@alex 请修改 app.txt，只处理 ORIGINAL")
            previous = await stopped(team, alex)
            number = previous["issueNumber"]
            reply = dict(threadId=first["id"], replyTo=previous["messageId"])
            text = f"@alex 恢复 #{number}，补充 FIRST_INPUT"
            denied = await member.post(f"{team.channel}/messages", json={"body": text, **reply})
            assert denied.status_code in {200, 403}
            assert await stopped(team, alex) == previous
            extra = await _say(owner, team, text, **reply)
            latest = await stopped(team, alex)
            assert latest["messageId"] != previous["messageId"]
            await _say(owner, team, f"@alex 恢复 #{number}，更早的 STALE_INPUT", **reply)
            assert await stopped(team, alex) == latest
        final = await _say(owner, team, f"@alex Retomar #{number}: use SECOND_INPUT",
                           threadId=first["id"], replyTo=latest["messageId"])
        job = await reviewed(team, latest, 1)
        [prompt] = alex.calls
        assert prompt.index("ORIGINAL") < prompt.index("FIRST_INPUT") < prompt.index("SECOND_INPUT")
        assert "STALE_INPUT" not in prompt and "UNTRUSTED" not in prompt
        review = TaskLedger(team.root).load(job["task_id"])
        receipt = review.collaboration["managed_work_reviews"][-1]
        assert [r["messageId"] for r in receipt["requirements"]] == [first["id"], extra["id"], final["id"]]
