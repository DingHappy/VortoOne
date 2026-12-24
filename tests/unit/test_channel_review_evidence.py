"""ADR-040: a reference identifies a real line, never a decision about its meaning."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents import team_engines
from src.agents.channel_references import split_references, verify_locations
from src.workflow.board.store import Board
from tests.unit.test_channel_agents_answer import (  # noqa: F401
    _agent_replies, _client, _say, _until, home, team,
)
from tests.unit.test_channel_delivery_work import alex  # noqa: F401
from tests.unit.test_delivery_cards import git, project  # noqa: F401


def test_references_require_exact_added_lines_and_are_not_part_of_the_reply():
    note, claims = split_references(
        "已改好。\n【对应】0 app.txt:3\n【对应】1 app.txt:4\n【对应】2 app.txt:5\n"
        "【对应】3 other.txt:1\n【对应】4 ../private:3\n【对应】5 /private:1\n"
        "【对应】6 app.txt:3\n【对应】6 app.txt:4\n【对应】7 app.txt:999999999999\n"
        "【对应】8 app.txt:6\n【对应】9 app.txt:7\n【对应】10 app.txt:21\n【对应】11 app.txt:20"
    )
    assert note == "已改好。"
    patch = ("diff --git a/app.txt b/app.txt\n--- a/app.txt\n+++ b/app.txt\n"
             "@@ -3,3 +3,5 @@\n-old\n+feature\n context\n+   \n+++ b/other.txt\n+content\n"
             "@@ -18,2 +20,2 @@\n context\n-text\n+second\n"
             "diff --git a/other.txt b/other.txt\n--- a/other.txt\n+++ b/other.txt\n@@ -0,0 +1 @@\n+private\n"
             "diff --git a/../private b/../private\n--- /dev/null\n+++ b/../private\n@@ -0,0 +3 @@\n+no\n")
    found = verify_locations(patch, ["app.txt", "../private"], claims, {})["current"]
    assert set(found) == {"0", "8", "9", "10"}
    assert found["9"]["file"] == "app.txt"
    assert "feature" not in str(found)
    previous = {"prior": found["0"]}
    assert verify_locations(patch, ["app.txt"], {}, previous)["retained"] == previous
    assert not verify_locations(patch.replace("+feature", "+other"), ["app.txt"], {}, previous)["retained"]
    assert not verify_locations(patch, ["app.txt"], {}, {})["current"]
    assert not verify_locations(patch * 4000, ["app.txt"], claims, previous)


@pytest.mark.asyncio
@pytest.mark.parametrize("omitted", [False, True])
async def test_current_review_identifies_missing_location_and_rework_stays_on_one_issue(
    team, alex, project, monkeypatch, omitted,
):
    board, first = Board(team.root), asyncio.Event()

    async def developer(engine, model, prompt, *, workdir, **kw):
        path = Path(workdir, "app.txt")
        alex.calls.append(prompt)
        number = len(alex.calls)
        if number == 1:
            await asyncio.wait_for(first.wait(), timeout=30)
            text, claims = "login\n", "【对应】0 app.txt:2"
        elif number == 2:
            text = "mobile\n" + ("" if omitted else "tablet\n")
            # Same claim in both cases. A report pointing beyond the file cannot pass as evidence.
            claims = "【对应】1 app.txt:3\n【对应】2 app.txt:4"
        else:
            assert number == 3 and "1. 平板端的登录步骤也请补上" in prompt
            text, claims = "tablet\n", "【对应】1 app.txt:4"
        path.write_text(path.read_text() + text)
        return SimpleNamespace(text="登录说明已更新。\n" + claims, networked=False, error="")

    monkeypatch.setattr(team_engines, "run_developer", developer)
    async with _client(team) as owner, _client(team, team.member) as member:
        root = (await _say(owner, team, "@alex 请修改 app.txt 里的登录说明"))["id"]
        try:
            await _until(lambda: alex.calls, timeout=30)
            [issue] = board.issues()
            mobile = await _say(owner, team, "@alex 请补充移动端的登录步骤", threadId=root, replyTo=root)
            tablet = await _say(owner, team, "@alex 平板端的登录步骤也请补上", threadId=root)
        finally:
            first.set()
        await _until(lambda: len(alex.calls) == 2 and board.issue(issue["id"])["status"] == "in_review", timeout=30)
        detail = f"{team.base}/issues/by-number/{issue['number']}"
        review = f"{team.base}/issues/{issue['id']}/review"
        listing = f"{team.channel}/board"

        async def current():
            return (await owner.get(detail)).json()["channelDispatch"]

        latest = await current()
        assert latest["canAccept"] and latest["requirementReview"]["revision"] == latest["revision"] == 2
        items = latest["requirementReview"]["items"]
        assert [i["messageId"] for i in items] == [root, mobile["id"], tablet["id"]]
        assert [i["kind"] for i in items] == ["original", "addition", "addition"]
        assert [i.get("evidence") for i in items] == [
            {"file": "app.txt", "line": 2}, {"file": "app.txt", "line": 3},
            None if omitted else {"file": "app.txt", "line": 4}]
        assert items[-1]["request"] == "平板端的登录步骤也请补上"
        assert "digest" not in str(items)
        [row] = (await owner.get(listing)).json()["items"]
        assert row["reviewHint"] == "yours" and row.get("unlocatedRequirements") == (1 if omitted else None)
        assert "requirementReview" not in row
        [other] = (await member.get(listing)).json()["items"]
        assert "unlocatedRequirements" not in other
        assert "requirementReview" not in (await member.get(detail)).json()["channelDispatch"]
        replies = _agent_replies(team, team.owner, root)
        assert all("【对应】" not in msg["body"] for msg in replies)
        if omitted:
            [delivery] = [msg for msg in replies
                          if (msg.get("meta") or {}).get("specCard", {}).get("id") == latest["channelDeliveryId"]]
            assert latest["requirementReview"]["deliveryMessageId"] == delivery["id"]
            draft = "@alex 请补上以下要求中尚未处理的部分。\n1. 平板端的登录步骤也请补上"
            params = {"threadId": root, "replyTo": delivery["id"], "clientId": "repair-tablet"}
            post = await _say(owner, team, draft, **params)
            assert (await _say(owner, team, draft, **params))["id"] == post["id"]
            await _until(lambda: len(alex.calls) == 3 and board.issue(issue["id"])["status"] == "in_review", timeout=30)
            stale = {"action": "accept", "revision": 2, "taskId": latest["taskId"]}
            assert (await owner.post(review, json=stale)).status_code == 409
            latest = await current()
            assert latest["revision"] == 3
            assert latest["requirementReview"]["items"] == [*items[:2], {**items[2], "evidence": {"file": "app.txt", "line": 4}}]
            [row] = (await owner.get(listing)).json()["items"]
            assert "unlocatedRequirements" not in row
        decision = {"action": "accept", "taskId": latest["taskId"], "revision": latest["revision"]}
        assert (await owner.post(review, json=decision)).status_code == 200
        assert "requirementReview" not in await current()
        [finished] = board.issues()
        assert finished["id"] == issue["id"] and finished["status"] == "done"
        assert len(alex.calls) == 2 + omitted
        assert git(project, "show", "main:app.txt") == "original"


def test_draft_preserves_request_identity_only_for_an_exact_numbered_retry():
    from src.workflow.members.channel_request import expectation, review_retry

    for title in ("请补上以下要求中尚未处理的部分。", "Please add anything still missing from these requests.",
                  "Por favor, inclua o que ainda faltar nestes pedidos."):
        body = f"@alex {title}\n1. Missing A\n2. Missing B"
        assert review_retry(body) == ["Missing A", "Missing B"]
        assert expectation(body) == "result"
        assert expectation(body + "\n先别修改任何文件") == "answer"
        assert not review_retry(body.replace("2.", "3."))
        assert not review_retry(body + "\nExtra instruction")
        assert not review_retry(body.replace(title, "改了要求"))


def test_changed_or_invisible_sources_expose_neither_original_text_nor_identifiers():
    from hashlib import sha256
    from src.workflow.board.requirement_review import review_items

    rows = [{"messageId": mid, "kind": "addition", "digest": sha256(b"private").hexdigest(),
             "evidence": {"file": "secret", "line": 3}} for mid in ("deleted", "other", "changed")]
    receipt = {"requirements": rows, "deliveryMessageId": "gone", "channelRevision": 2}
    task = SimpleNamespace(kind="delegation", collaboration={
        "dispatch": {"channel": {"issueId": "issue", "id": "channel", "thread": "t", "privateDraft": True}},
        "managed_work_reviews": [receipt],
    })
    history = SimpleNamespace(work_sources=lambda *args: {
        "other": {"thread": "unrelated", "id": "other", "body": "private"},
        "changed": {"thread": "t", "id": "changed", "body": "changed"},
    })
    assert review_items(history, task) == {"revision": 2, "items": [], "unavailableCount": 3}


@pytest.mark.asyncio
async def test_same_topic_preserves_only_still_present_locations_and_keeps_human_authority(
    team, alex, project, monkeypatch,
):
    from src.web.app_channel_tasks import delivery_work
    from tests.unit.test_channel_delivery_work import _deliver

    async def deliver_and_wait(client, text, *, thread=None):
        # The reply becomes visible before attach_channel_delivery links its review revision.
        request, _, card = await _deliver(client, team, text, thread=thread)
        await _until(lambda: (delivery_work(team.root, card) or {}).get("current"), timeout=30)
        return request

    async def developer(engine, model, prompt, *, workdir, **kw):
        path = Path(workdir, "app.txt")
        alex.calls.append(prompt)
        n = len(alex.calls)
        if n == 1:
            text, claims = "original\nfirst\n", "【对应】0 app.txt:2"
        elif n == 2:
            text, claims = "original\nfirst\nsecond\n", "【对应】0 app.txt:3"
        else:
            text, claims = "original\nreplaced\nsecond\n", ""
        path.write_text(text)
        return SimpleNamespace(text="已经全部完成。\n" + claims, networked=False, error="")

    monkeypatch.setattr(team_engines, "run_developer", developer)
    async with _client(team) as owner:
        start = await deliver_and_wait(owner, "请添加第一行")
        [issue] = Board(team.root).issues()
        detail = f"{team.base}/issues/by-number/{issue['number']}"
        await deliver_and_wait(owner, "请添加第二行", thread=start["id"])
        before = (await owner.get(detail)).json()["channelDispatch"]["requirementReview"]
        assert [row["evidence"]["line"] for row in before["items"]] == [2, 3]
        await deliver_and_wait(owner, "请替换第一行", thread=start["id"])
        current = (await owner.get(detail)).json()["channelDispatch"]
        after = current["requirementReview"]
        assert after["revision"] == 3 and after["deliveryMessageId"] != before["deliveryMessageId"]
        assert [row.get("evidence") for row in after["items"]] == [None, {"file": "app.txt", "line": 3}, None]
        [row] = (await owner.get(f"{team.channel}/board")).json()["items"]
        assert row["unlocatedRequirements"] == 2 and row["reviewHint"] == "yours"
        assert current["canAccept"]
        review = f"{team.base}/issues/{issue['id']}/review"
        decision = {"action": "accept", "revision": 3, "taskId": current["taskId"]}
        assert (await owner.post(review, json=decision)).status_code == 200
        [done] = (await owner.get(f"{team.channel}/board")).json()["items"]
        assert "unlocatedRequirements" not in done and done["state"] == "done"
