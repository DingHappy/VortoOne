"""The private Codex inbox can answer from visible work without opening a new run."""
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from src.web import app_channel_tasks
from src.workflow.staff.codex_managed import _answer_work_question
from tests.unit.test_channel_delivery_work import (  # noqa: F401
    _client, _deliver, _tasks, _until, alex, project, team,
)
from tests.unit.test_channel_message_tasks import _message, _submission
from tests.unit.test_member_agents import _join, home  # noqa: F401
from tests.unit.test_personal_codex_privacy import codex_home  # noqa: F401
from tests.unit.test_team_channels import _create


def _work(number, status, *, who="alex", kind="agent"):
    return {"id": f"w{number}", "number": number, "title": f"任务{number}", "status": status,
            "assignee": {"type": kind, "id": who}, "updatedAt": f"2026-12-{number:02d}T00:00:00Z"}


def _answer(text, rows, working=None, jobs=None):
    board = SimpleNamespace(read_message_task=(jobs or {}).get)
    return _answer_work_question(text, {row["id"]: row for row in rows}, working or {}, "alex", board)


@pytest.mark.parametrize("question", ["进度如何？", "做到哪了？", "现在卡在哪？", "progress"])
def test_unfinished_assignment_or_active_binding_only(question):
    rows = [_work(1, "in_review"), _work(2, "in_progress"), _work(3, "todo", who="someone-else"),
            _work(4, "failed"), _work(5, "done"), _work(6, "canceled"), _work(7, "todo", kind="person"),
            _work(8, "in_progress", who="alex-2")]
    answer = _answer(question, rows, {"w3": ["running", "waiting"]})
    assert "4 项" in answer
    assert "#1 任务1 · 等待复核" in answer
    assert "#2 任务2 · 进行中" in answer
    assert answer.count("#3 任务3 · 等待本人回答") == 1
    assert "#4 任务4 · 未完成" in answer
    assert all(row["title"] not in answer for row in rows[4:])
    assert answer.index("#1") < answer.index("#2")


def test_closed_work_and_invalid_numbers_never_guess_the_single_session():
    rows = [_work(1, "done"), _work(2, "canceled")]
    working = {"w1": ["running"]}
    assert "任务1" not in _answer("进度如何？", rows, working)
    assert _answer("＃ 1 做到哪了？", rows, working) == "#1 任务1 · 已验收"
    assert _answer("#2 任务1 进度？", rows, working) == "#2 任务2 · 已取消"
    assert _answer("任务2 的情况", rows, working) == "#2 任务2 · 已取消"
    assert "任务1" not in _answer("#999 进度？", rows, working)


def test_summary_is_bounded_and_respects_dispatch_following():
    rows = [_work(n, "todo") for n in range(1, 9)]
    rows[1]["status"] = "in_progress"
    jobs = {"w1": {"state": "failed", "follow_dispatch": True},
            "w2": {"state": "paused", "follow_dispatch": True},
            "w8": {"state": "failed", "follow_dispatch": False}}
    answer = _answer("进度如何？", rows, jobs=jobs)
    assert "8 项" in answer and answer.count(" · ") == 5
    assert "#1 任务1 · 未完成" in answer and "#2 任务2 · 已暂停" in answer
    assert "#8 任务8 · 待处理" in answer
    assert "任务3" not in answer
    assert "#3 任务3 · 待处理" in _answer("#3", rows)


def test_private_progress_scope_and_explicit_number(codex_home, monkeypatch):
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    member = _join(codex_home)
    local, owner, base, agent = (codex_home[key] for key in ("local_owner", "owner", "base", "codex"))
    repo = f"{base}/personal-codex-agent/{agent}"
    channel = _create(codex_home, "progress", visibility="private", people=[member.member_id])

    def issue(title):
        source = _message(owner, channel, title)
        return _submission(owner, f"{channel}/messages/{source}/task", clientId=str(uuid4()), title=title,
                           assignee={"type": "person", "id": member.member_id})["issue"]

    bound = issue("支付回归")
    other = issue("进度")
    created = local.post(f"{repo}/sessions", json={"title": "私人会话", "managed": True,
                         "work": {"channelId": bound["channelId"], "issueId": bound["id"]}})
    assert created.status_code == 201, created.text

    def ask(q):
        response = local.post(f"{repo}/overview", json={"q": q})
        assert response.status_code == 200, response.text
        return response.json()["answer"]

    assert f'#{bound["number"]} 支付回归' in ask("进度如何？")
    assert f'#{other["number"]} 进度' not in ask("做到哪了？")
    assert f'#{other["number"]} 进度' in ask(f'#{other["number"]} 进度如何？')
    assert "支付回归" not in ask("#99999 支付回归进度如何？")
    assert owner.delete(channel).status_code == 204
    assert "支付回归" not in ask(f'#{bound["number"]} 进度如何？')
    assert "支付回归" not in ask("进度如何？")
    assert not codex_home["pool"].jobs


async def test_channel_delivery_is_visible_in_inbox_without_a_private_session(team, alex, monkeypatch):
    route = f"{team.base}/personal-codex-agent/{alex.agent}/overview"
    transport = httpx.ASGITransport(app=team.app, client=("127.0.0.1", 49152))
    async with _client(team) as owner, httpx.AsyncClient(
        transport=transport, base_url="http://127.0.0.1",
        headers={"Authorization": team.owner.headers["Authorization"]},
    ) as local:
        _, _, card = await _deliver(owner, team, "请修改登录说明")
        work = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        before = {task.id for task in _tasks(team)}
        number = f"#{work['issueNumber']}"
        snapshot = (await local.get(route)).json()
        [pending] = [row for row in snapshot["works"] if row["id"] == work["issueId"]]
        assert pending["review"]["reviewHint"] == "yours" and pending["review"]["revision"] == 1
        assert pending["review"].get("unlocatedRequirements", 0) + pending["review"].get("reviewConcerns", 0) == 1
        assert set(pending["review"]) <= {"reviewHint", "revision", "unlocatedRequirements", "reviewConcerns"}
        assert "phase" not in pending and not snapshot["conversation"]
        initial = await local.post(route, json={"q": "进度如何？"})
        assert initial.status_code == 200, initial.text
        assert number in initial.json()["answer"] and "等待复核" in initial.json()["answer"]
        assert not any(session.get("work") for session in initial.json()["sessions"])
        for query in (number, f"{number} 还差什么？"):
            answer = (await local.post(route, json={"q": query})).json()["answer"]
            assert "第 1 版等待复核" in answer and "1 项待核对" in answer
            assert "vorto/team-" not in answer and "task-channel-" not in answer
        assert "第 1 版" not in initial.json()["answer"]
        issue_url = f"{team.base}/issues/by-number/{work['issueNumber']}"
        detail = await owner.get(issue_url)
        dispatch = detail.json()["channelDispatch"]
        assert dispatch["canContinue"] is True and dispatch["canAccept"] is True
        assert dispatch["continuationMessageId"] == dispatch["requirementReview"]["deliveryMessageId"]
        for_member = team.member.get(issue_url).json()["channelDispatch"]
        assert "canContinue" not in for_member and "continuationMessageId" not in for_member
        with monkeypatch.context() as patch:
            patch.setattr("src.workflow.staff.projects.target", lambda name: {"name": name, "repo_root": "moved"})
            moved = (await owner.get(issue_url)).json()["channelDispatch"]
            assert moved["canContinue"] is False and moved["canAccept"] is True
            assert "continuationMessageId" not in moved
        review = await owner.post(f"{team.base}/issues/{work['issueId']}/review", json={
            "action": "accept", "taskId": dispatch["taskId"], "revision": dispatch["revision"],
        })
        assert review.status_code == 200, review.text
        assert "canContinue" not in (await owner.get(issue_url)).json()["channelDispatch"]
        assert number not in (await local.post(route, json={"q": "做到哪了？"})).json()["answer"]
        assert "已验收" in (await local.post(route, json={"q": number})).json()["answer"]
        assert len(alex.calls) == 1 and {task.id for task in _tasks(team)} == before


async def test_unquoted_continuation_refuses_a_second_delivery_head(team, alex):
    from src.web.app_deliveries import _store

    async with _client(team) as owner:
        topic, _, delivery = await _deliver(owner, team, "请修改登录说明")
        work = await _until(lambda: app_channel_tasks.delivery_work(team.root, delivery))
        route = f"{team.base}/issues/by-number/{work['issueNumber']}"
        assert (await owner.get(route)).json()["channelDispatch"]["canContinue"] is True
        store = _store(team.root)
        sibling = store.record(task="sibling", round_number=1, channel=team.channel_id, thread=topic["id"],
                               staff="alex", agent=alex.agent, project="Example",
                               delivery={"branch": "another-branch", "head": "b" * 40})
        store.attach(sibling["id"], "another-message")
        dispatch = (await owner.get(route)).json()["channelDispatch"]
        assert dispatch["channelDeliveryId"] == delivery
        assert dispatch["canContinue"] is False and dispatch["canAccept"] is True
        assert dispatch["continuationMessageId"] == dispatch["requirementReview"]["deliveryMessageId"]
        assert dispatch["continuationMessageId"] != "another-message"


def test_private_signals_bound_polling_and_isolate_unavailable_hints(tmp_path, monkeypatch):
    from src.web import app_channel_board

    checked = []

    def review(board, actor, row):
        checked.append(row["number"])
        if row["number"] == 7:
            raise OSError("unavailable card")
        return {"reviewHint": "yours", "revision": 1}

    monkeypatch.setattr(app_channel_board, "private_work_review", review)
    works = [{**_work(n, "in_review"), "messageId": "m"} for n in range(1, 8)]
    works.append({**_work(8, "in_review", who="other"), "messageId": "m"})
    rows = app_channel_board.private_work_signals(str(tmp_path), object(), "alex", works)
    assert checked == [7, 6, 5, 4, 3]
    assert [item["number"] for item in rows if "review" in item] == [3, 4, 5, 6]
    assert len(rows) == 8 and all("review" not in item for item in works)
