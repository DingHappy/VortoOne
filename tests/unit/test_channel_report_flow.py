"""Channel reports use the real dispatch, usage ledger, Board and review routes."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from src.llm.client import add_usage
from src.workflow.board.store import Board
from tests.unit.test_channel_agents_answer import (  # noqa: F401
    _agent_replies, _client, _say, _tasks, _until, home, team,
)
from tests.unit.test_member_agents import _join
from tests.unit.test_team_channels import _create

REPORT = "@helper 请整理上周的客户反馈，交付一份周报，给团队讨论。"
ADDITION = "@helper 差评单列，按周统计。"
DRAFTS = ["客户反馈内部初稿", "差评已按周单列的内部修订稿", "补齐统计口径的最终稿"]


@pytest.fixture
def reports(team, monkeypatch):
    team.owner.headers.update({"Origin": "http://testserver"})
    model = SimpleNamespace(calls=[], release=asyncio.Event())

    async def chat(messages, **kwargs):
        model.calls.append(json.loads(messages[1]["content"]))
        index = len(model.calls) - 1
        if not index:
            await asyncio.wait_for(model.release.wait(), 15)
        add_usage(10, 5, model="offline-fixture")
        return {"content": DRAFTS[index]}

    async def close():
        pass

    monkeypatch.setattr("src.llm.background.background_client",
                        lambda: SimpleNamespace(config=SimpleNamespace(), chat=chat, close=close))
    monkeypatch.setattr("src.llm.desktop_models.assigned", lambda _: "")
    monkeypatch.setattr("src.llm.providers.chat_target", lambda _: None)
    return model


async def _card(client, team):
    response = await client.get(f"{team.channel}/board")
    assert response.status_code == 200, response.text
    [card] = response.json()["items"]
    assert card["textDelivery"] is True
    return card


async def _submitted(team, card, version):
    board = Board(team.root)

    def ready():
        job = board.message_task(card["issueId"])
        return (job["revision"] == version and job["state"] == "in_review"
                and not team.service.runner.is_active(job["task_id"]))

    await _until(ready)


async def test_report_addition_reuses_one_task_through_manual_revision_and_acceptance(team, reports):
    async with _client(team) as owner, _client(team, team.member) as member:
        first = await _say(owner, team, REPORT, clientId="report-start")
        try:
            await _until(lambda: reports.calls or team.seen.prompts)
            assert reports.calls and not team.seen.prompts
            assert "上周的客户反馈" in reports.calls[0]["draft"]
            [task] = _tasks(team)
            assert task.id.startswith("task-report-")
            assert (await _say(owner, team, REPORT, clientId="report-start"))["id"] == first["id"]
            extra = await _say(owner, team, ADDITION, clientId="report-note")
            assert (await _say(owner, team, ADDITION, clientId="report-note"))["id"] == extra["id"]
            card = await _card(owner, team)
            assert card["messageId"] == first["id"] and card["state"] == "in_progress"
            assert card["pendingAdditions"] and len(reports.calls) == 1
            assert [t.id for t in _tasks(team)] == [task.id]
        finally:
            reports.release.set()

        await _submitted(team, card, 2)
        assert reports.calls[1]["previousSubmission"] == DRAFTS[0]
        assert reports.calls[1]["requestedChanges"].count("差评单列，按周统计") == 1
        detail = f"{team.base}/issues/by-number/{card['issueNumber']}"
        review = f"{team.base}/issues/{card['issueId']}/review"
        issue = (await owner.get(detail)).json()
        assert issue["source"]["messageId"] == first["id"]
        assert issue["assignee"] == {"type": "agent", "id": team.agent}
        dispatch = issue["channelDispatch"]
        assert dispatch["taskId"] == task.id and dispatch["revision"] == 2
        assert dispatch["result"] == DRAFTS[1] and dispatch["history"][0]["result"] == DRAFTS[0]
        assert dispatch["canAccept"] and dispatch["canRequestChanges"]
        assert not (await _card(owner, team)).get("pendingAdditions")
        public = (await member.get(detail)).json()["channelDispatch"]
        assert "result" not in public and "history" not in public
        assert "resultPreview" not in await _card(member, team)
        accept = {"action": "accept", "taskId": task.id, "revision": 2}
        assert (await owner.post(review, json={**accept, "revision": 1})).status_code == 409
        assert (await member.post(review, json=accept)).status_code == 403

        edit = {**accept, "action": "rework", "note": "请补充统计口径"}
        response = await owner.post(review, json=edit)
        assert response.status_code == 200, response.text
        await _submitted(team, card, 3)
        assert reports.calls[2]["previousSubmission"] == DRAFTS[1]
        assert reports.calls[2]["requestedChanges"] == edit["note"]
        assert reports.calls[2]["priorRequirements"] == [reports.calls[1]["requestedChanges"]]
        assert not (await owner.get(detail)).json()["channelDispatch"]["canRequestChanges"]
        assert (await owner.post(review, json=accept)).status_code == 409
        assert (await owner.post(review, json=edit)).status_code == 409
        for params in ({}, {"threadId": first["id"]}, {"threadId": extra["id"]}):
            messages = await member.get(f"{team.channel}/messages", params=params)
            assert messages.status_code == 200, messages.text
            assert all(draft not in messages.text for draft in DRAFTS)

        final = {**accept, "revision": 3}
        for _ in range(2):
            accepted = await owner.post(review, json=final)
            assert accepted.status_code == 200, accepted.text
            assert accepted.json()["status"] == "done"
        assert (await _say(owner, team, ADDITION, clientId="report-note"))["id"] == extra["id"]
        assert (await _say(owner, team, REPORT, clientId="report-start"))["id"] == first["id"]
        closed = await _card(owner, team)
        assert closed["issueId"] == card["issueId"] and closed["state"] == "done"
        assert closed["resultPreview"] == DRAFTS[2]
        published = (await member.get(detail)).json()["channelDispatch"]
        assert published["result"] == DRAFTS[2] and "history" not in published
        [latest] = _tasks(team)
        assert latest.id == task.id and latest.collaboration["review"] == "accepted"
        assert len(reports.calls) == 3 and team.seen.prompts == [] and team.seen.full == 0


async def test_private_report_never_appears_for_non_channel_member(team, reports):
    outsider = _join(vars(team), "outsider@example.test")
    team.channel = _create(vars(team), "private-reports", visibility="private", people=[team.member.member_id])
    team.channel_id = team.channel.rsplit("/", 1)[1]
    assert team.owner.post(f"{team.channel}/members", json={"agentId": team.agent}).status_code == 204
    reports.release.set()
    async with _client(team) as owner, _client(team, team.member) as member, _client(team, outsider) as other:
        ancestor = await _say(owner, team, "这条更早的讨论没有引用价值")
        source = await _say(member, team, "7 位客户反馈登录困难", replyTo=ancestor["id"])
        await _say(owner, team, "无关的项目报价")
        await _say(owner, team, REPORT, replyTo=source["id"])
        await _until(lambda: reports.calls)
        prompt = reports.calls[0]["draft"]
        assert "7 位客户反馈登录困难" in prompt and "上周的客户反馈" in prompt
        assert "更早的讨论" not in prompt and "项目报价" not in prompt
        card = await _card(owner, team)
        await _submitted(team, card, 1)
        detail = f"{team.base}/issues/by-number/{card['issueNumber']}"
        assert (await owner.get(detail)).json()["channelDispatch"]["result"] == DRAFTS[0]
        assert (await other.get(detail)).status_code == 404
        assert (await other.get(f"{team.channel}/board")).status_code == 404
        assert (await other.get(f"{team.base}/issues")).json()["issues"] == []


async def test_ambiguous_amendment_waits_for_an_explicit_reply_to_the_right_report(team, reports):
    reports.release.set()
    async with _client(team) as owner:
        first = await _say(owner, team, REPORT)
        first_card = await _card(owner, team)
        await _submitted(team, first_card, 1)
        second = await _say(owner, team, "@helper 请整理本月客户投诉，交付一份月报。")
        cards = (await owner.get(f"{team.channel}/board")).json()["items"]
        by_source = {card["messageId"]: card for card in cards}
        assert set(by_source) == {first["id"], second["id"]}
        second_card = by_source[second["id"]]
        await _submitted(team, second_card, 1)
        board = Board(team.root)
        ids = [board.message_task(card["issueId"])["task_id"] for card in (first_card, second_card)]

        ambiguous = await _say(owner, team, ADDITION)
        [hint] = await _until(lambda: _agent_replies(team, team.owner, ambiguous["id"]))
        assert "回复" in hint["body"] and "草稿" in hint["body"]
        assert len(reports.calls) == 2 and not team.seen.prompts
        assert all(not board.pending_additions(tid) for tid in ids)

        await _say(owner, team, ADDITION, replyTo=second["id"])
        await _submitted(team, second_card, 2)
        assert {task.id: task.collaboration["round"] for task in _tasks(team)} == {ids[0]: 1, ids[1]: 2}
        assert len(reports.calls) == 3 and not team.seen.prompts
        amendment = reports.calls[2]
        assert amendment["previousSubmission"] == DRAFTS[1] and "本月客户投诉" in amendment["draft"]
        assert "差评单列，按周统计" in amendment["requestedChanges"]


async def test_member_can_request_report_and_amend_it_but_owner_reviews(team, reports):
    async with _client(team) as owner, _client(team, team.member) as member:
        await _say(member, team, REPORT)
        await _until(lambda: reports.calls)
        first = await _say(member, team, ADDITION)
        [receipt] = _agent_replies(team, team.owner, first["id"])
        await _say(member, team, "@helper 加上统计口径。", threadId=first["id"], replyTo=receipt["id"])
        card = await _card(member, team)
        reports.release.set()
        await _submitted(team, card, 2)
        assert reports.calls[1]["requestedChanges"].splitlines() == ["差评单列，按周统计。", "加上统计口径。"]
        detail = f"{team.base}/issues/by-number/{card['issueNumber']}"
        run = (await member.get(detail)).json()["channelDispatch"]
        assert run["result"] == DRAFTS[1] and run["canRequestChanges"] and not run["canAccept"]
        assert "reviewHint" not in await _card(member, team)
        assert (await _card(owner, team))["reviewHint"] == "yours"
        decision = {"action": "accept", "taskId": run["taskId"], "revision": 2}
        review = f"{team.base}/issues/{card['issueId']}/review"
        assert (await member.post(review, json=decision)).status_code == 403
        assert (await owner.post(review, json=decision)).status_code == 200


async def test_asking_about_a_weekly_report_still_gets_an_ordinary_reply(team, reports):
    reports.release.set()
    async with _client(team) as owner:
        question = await _say(owner, team, "@helper 上周的客户反馈周报在哪里？")
        [reply] = await _until(lambda: _agent_replies(team, team.member, question["id"]))
        assert reply["body"] == team.seen.reply
        assert len(team.seen.prompts) == 1 and not reports.calls
        assert (await owner.get(f"{team.base}/issues")).json()["issues"] == []
