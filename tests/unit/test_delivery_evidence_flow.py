"""Exercise the private review and the channel projection against the same submissions."""

import pytest

from src.web import app_channels
from tests.unit import test_channel_report_flow as fixture
from tests.unit.test_channel_agents_answer import _client, _say, _until, home, team  # noqa: F401
from tests.unit.test_channel_report_flow import ADDITION, REPORT, _card, _submitted, reports  # noqa: F401

SOURCE = "上周收到 5 条好评，2 条配送超时差评，1 条商品破损差评，以上记录互不重叠。"
WRONG = "上周共9条反馈。差评单列：配送超时2条。"
RIGHT = "上周共8条反馈。差评单列：配送超时2条，商品破损1条。"


@pytest.mark.parametrize("member_authored", [False, True])
async def test_only_current_authorized_review_has_report_evidence(team, reports, monkeypatch, member_authored):
    monkeypatch.setattr(fixture, "DRAFTS", ["共6条反馈。", WRONG, RIGHT])
    async with _client(team) as owner, _client(team, team.member) as member:
        author = member if member_authored else owner
        material = await _say(owner, team, SOURCE)
        await _say(owner, team, "另一个项目共9条反馈。")
        request = await _say(author, team, REPORT, replyTo=material["id"])
        try:
            await _until(lambda: reports.calls)
            await _say(author, team, ADDITION, threadId=request["id"])
            first = await _card(owner, team)
            assert "reviewConcerns" not in first
        finally:
            reports.release.set()
        await _submitted(team, first, 2)
        detail = f"{team.base}/issues/by-number/{first['issueNumber']}"
        review = f"{team.base}/issues/{first['issueId']}/review"
        current = (await owner.get(detail)).json()["channelDispatch"]
        assert current["canAccept"]
        report = current["reportReview"]
        assert report == {
            "revision": 2, "sourceMessageId": material["id"],
            "items": [{"kind": "total", "label": "总数", "expected": 8, "actual": 9},
                      {"kind": "category", "label": "商品破损", "expected": 1, "actual": None}],
        }
        hint = await _card(owner, team)
        assert hint["reviewConcerns"] == 2 and "reportReview" not in hint and "商品破损" not in str(hint)
        assert "reviewConcerns" not in await _card(member, team)
        other = (await member.get(detail)).json()["channelDispatch"]
        assert ("reportReview" in other) is member_authored and not other.get("canAccept")
        if member_authored:
            assert other["reportReview"] == report
        else:
            assert "商品破损" not in str(other) and "result" not in other
        decision = {"taskId": current["taskId"], "revision": 2, "action": "rework", "note": "核对原始数据"}
        response = await author.post(review, json=decision)
        assert response.status_code == 200, response.text
        await _submitted(team, first, 3)
        corrected = (await owner.get(detail)).json()["channelDispatch"]
        assert corrected["result"] == RIGHT and "reportReview" not in corrected and corrected["canAccept"]
        assert "reviewConcerns" not in await _card(owner, team)
        assert len(reports.calls) == 3


@pytest.mark.parametrize("change", ["edit_source", "remove_source", "remove_requirement"])
async def test_report_evidence_drops_changed_material_or_requirements(team, reports, monkeypatch, change):
    monkeypatch.setattr(fixture, "DRAFTS", ["初稿", WRONG])
    async with _client(team) as owner:
        material = await _say(owner, team, SOURCE)
        request = await _say(owner, team, REPORT, replyTo=material["id"])
        try:
            await _until(lambda: reports.calls)
            update = await _say(owner, team, ADDITION, threadId=request["id"])
            card = await _card(owner, team)
        finally:
            reports.release.set()
        await _submitted(team, card, 2)
        detail = f"{team.base}/issues/by-number/{card['issueNumber']}"
        assert "reportReview" in (await owner.get(detail)).json()["channelDispatch"]
        with app_channels.channels(team.root).history.database(write=True) as conn:
            if change == "edit_source":
                conn.execute("UPDATE messages SET body=? WHERE id=?", (SOURCE.replace("5 条", "4 条"), material["id"]))
            else:
                target = update if change == "remove_requirement" else material
                conn.execute("UPDATE messages SET removed=1 WHERE id=?", (target["id"],))
        assert "reportReview" not in (await owner.get(detail)).json()["channelDispatch"]
        assert "reviewConcerns" not in await _card(owner, team)


async def test_report_never_uses_nearby_messages_instead_of_a_quote(team, reports, monkeypatch):
    monkeypatch.setattr(fixture, "DRAFTS", [WRONG])
    reports.release.set()
    async with _client(team) as owner:
        await _say(owner, team, SOURCE)
        await _say(owner, team, REPORT)
        card = await _card(owner, team)
        await _submitted(team, card, 1)
        detail = f"{team.base}/issues/by-number/{card['issueNumber']}"
        assert "reportReview" not in (await owner.get(detail)).json()["channelDispatch"]
        assert "reviewConcerns" not in await _card(owner, team)
