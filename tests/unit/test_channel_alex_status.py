"""Channel work status must never open a Codex session or create a second assignment."""

import pytest

from src.agents.principal import OWNER, Principal
from src.web import app_channel_agents, app_channel_board, app_channel_tasks, app_channels, app_views
from src.workflow.board.store import Board
from src.workflow.members.team_context import work_status_question
from tests.unit.test_channel_delivery_work import (  # noqa: F401
    _agent_replies, _client, _deliver, _say, _tasks, _until, alex, home, project, team,
)
from tests.unit.test_channel_inflight_requirements import _START, _reviews, writer  # noqa: F401
from tests.unit.test_channel_recommendation_confirm import (  # noqa: F401
    _confirm, _preview_token, preview, seeded_preview,
)
from tests.unit.test_team_channels import _override


@pytest.mark.parametrize(("text", "expected"), [
    ("@alex What's the status of #42?", (True, "42")),
    ("@alex #42", (True, "42")),
    ("@alex #42 any updates?", (True, "42")),
    ("@alex progress on #42", (True, "42")),
    ("@alex 任务＃42 的进展如何？", (True, "42")),
    ("@alex #42 progress on #43", (False, None)),
    ("@alex update #42", (False, None)),
    ("@alex status #42 and fix login", (False, None)),
    ("@alex 继续 #42", (False, None)),
    ("@alex 怎么样？", (False, None)),
])
def test_query_is_an_entire_request(text, expected):
    assert work_status_question(text) == expected


async def _ask(client, team, text, **extra):
    question = await _say(client, team, "@alex " + text, **extra)
    replies = _agent_replies(team, team.owner, question["threadId"] or question["id"])
    [answer] = [row for row in replies if (row.get("meta") or {}).get("replyTo") == question["id"]]
    return answer


async def test_member_and_owner_status_during_work_and_review_without_session_control(team, alex, writer, monkeypatch):
    monkeypatch.delenv("VORTOONE_CODEX_SESSION_CONTROL", raising=False)
    async with _client(team) as owner, _client(team, team.member) as member:
        first = await _say(owner, team, _START)
        await _until(lambda: alex.calls, timeout=30)
        [issue] = Board(team.root).issues()
        [task] = _tasks(team)
        number = f"#{issue['number']}"
        query = dict(threadId=first["id"], clientId="member-status")
        answer = await _ask(member, team, "做到哪了？", **query)
        assert number in answer["body"] and any(phase in answer["body"] for phase in ("进行中", "正在准备"))
        with monkeypatch.context() as patch:
            patch.setattr(app_channel_agents, "runs", lambda *_: [
                {"runId": "other", "runProgress": {"blocker": "quota"}},
                {"runId": task.id, "runProgress": {"blocker": "approval", "error": "private diagnostic"}},
            ])
            reply = (await _ask(owner, team, "现在卡在哪？"))["body"]
            assert number in reply and "等待批准" in reply and "private" not in reply
        assert len(_tasks(team)) == 1
        writer.first.set()
        await _until(lambda: _reviews(team, alex), timeout=30)
        assert (await _ask(member, team, "做到哪了？", **query))["id"] == answer["id"]
        reviewed = (await _ask(member, team, f"progress on {number}?"))["body"]
        assert number in reviewed and "第 1 版等待复核" in reviewed
        assert len(alex.calls) == 1 and len(_tasks(team)) == 2


async def test_unqualified_queries_offer_choices_and_explicit_references_narrow_them(team, alex):
    async with _client(team) as owner, _client(team, team.member) as member:
        first, _, a = await _deliver(owner, team, "请修改登录说明")
        second, _, b = await _deliver(owner, team, "请修改注册说明")
        numbers = []
        for card in (a, b):
            work = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
            numbers.append(f"#{work['issueNumber']}")
        before = {t.id for t in _tasks(team)}
        choices = (await _ask(owner, team, "进度如何？"))["body"]
        assert all(n in choices for n in numbers) and "编号" in choices
        quoted = (await _ask(member, team, "进展如何？", replyTo=first["id"]))["body"]
        assert numbers[0] in quoted and numbers[1] not in quoted
        scoped = (await _ask(member, team, "status", threadId=second["id"]))["body"]
        assert numbers[1] in scoped and numbers[0] not in scoped
        exact = (await _ask(member, team, f"{numbers[0]} 进度如何？", threadId=second["id"]))["body"]
        assert numbers[0] in exact and numbers[1] not in exact
        missing = (await _ask(owner, team, "#99999 进度如何？", threadId=first["id"]))["body"]
        assert "请指定" in missing and not any(n in missing for n in numbers)
        assert (await owner.post(f"{team.base}/threads/{first['id']}/archive", json={})).status_code == 200
        assert (await _ask(owner, team, numbers[0]))["body"] == missing
        assert {t.id for t in _tasks(team)} == before and len(alex.calls) == 2


async def test_denied_query_cannot_be_replayed_as_an_authorized_request(team, alex):
    target = (team.owner, team.channel, "person", team.member.member_id)
    assert _override(*target, deny=["talk_to_agents"]).status_code == 200
    async with _client(team, team.member) as member:
        msg = await _say(member, team, "@alex 进度如何？", clientId="blocked")
        assert _override(*target).status_code == 204
        await _say(member, team, msg["body"], clientId="blocked")
        [reply] = _agent_replies(team, team.owner, msg["id"])
        assert "没能接这件事" in reply["body"]
        assert not _tasks(team) and not alex.calls


def test_even_the_owner_cannot_share_a_private_recommendation_in_channel_status(preview, monkeypatch):
    receipt = _confirm(preview, _preview_token(preview, monkeypatch, "person")).json()
    channel = preview["team_channel"]
    [visible] = preview["owner"].get(f"{channel}/board").json()["items"]
    assert visible["issueNumber"] == receipt["issueNumber"]
    root = preview["root"]
    owner = Principal(OWNER, app_views.owner_id(root), root)
    assert not app_channel_board.status_items(root, app_channels.channels(root), owner, channel.rsplit("/", 1)[1],
                                              "alex", {}, str(receipt["issueNumber"]))
