"""A real code location can still need a human check against the particular request."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents.channel_references import verify_locations
from src.web import app_channel_tasks
from src.workflow.board.requirement_review import review_items
from tests.unit.test_channel_agents_answer import _client, _say, _until, home, team  # noqa: F401
from tests.unit.test_channel_delivery_work import _deliver, alex, project  # noqa: F401
from tests.unit.test_channel_report_flow import _submitted


def _locations(line, previous=None):
    patch = ("diff --git a/output.py b/output.py\n--- a/output.py\n+++ b/output.py\n"
             "@@ -1,0 +2,2 @@\n+renderTablet()\n+" + line + "\n")
    return verify_locations(patch, ["output.py"], {"1": ("output.py", 3)}, previous or {})


def _item(request, link):
    record = {"messageId": "m", "kind": "addition", "digest": hashlib.sha256(request.encode()).hexdigest(),
              "evidence": link}
    task = SimpleNamespace(kind="delegation", collaboration={
        "dispatch": {"channel": {"issueId": "issue", "id": "channel", "thread": "t", "privateDraft": True}},
        "managed_work_reviews": [{"requirements": [record], "channelRevision": 2}],
    })
    history = SimpleNamespace(work_sources=lambda *_: {"m": {"id": "m", "thread": "t", "body": request}})
    return review_items(history, task)["items"][0]


@pytest.mark.parametrize("request_text,line,concern", [
    ("平板端的登录步骤也请补上", "renderMobile()", True),
    ("平板端的登录步骤也请补上", "renderTablet()", False),
    ("Add mobile view", "手机端展示", False),
    ("Add a tablet view", "view_tabletop()", True),
    ("请补上 CSV 导出", "write_json(rows)", True),
    ("请补上 CSV 导出", "exportCsv(rows)", False),
    ("Add Android instructions", "更新安卓说明", False),
    ("Add Android instructions", "updateIOSGuide()", True),
    ("Add a calmer welcome page", "draw_banner()", False),
    ("不要修改平板端，改一下默认文字", "title()", False),
    ("Leave out CSV and update the rest", "notes()", False),
    ("Update a field in config.json", "retries = 2", False),
    ("请修改手机号码校验", "check_number()", False),
    ("请为平板端更新guide.md", "renderDesktop()", True),
    ("请增加 CSV 导出", "a" * 4097, False),
    ("请调整手机和平板端布局", "layout()", False),
    ("> add PDF support\n请更新文案", "title()", False),
])
def test_location_stays_visible_when_target_is_unconfirmed(request_text, line, concern):
    link = _locations(line)["current"]["1"]
    result = _item(request_text, link)
    assert result["evidence"] == {"file": "output.py", "line": 3}
    assert result.get("concern") == ("unconfirmed" if concern else None)
    assert set(result) <= {"messageId", "kind", "request", "evidence", "concern"}


def test_retained_reference_is_checked_only_against_an_unchanged_line():
    text = "private_internal_symbol()"
    link = _locations(text)["current"]["1"]
    assert text not in str(link) and "private" not in str(link)
    older = {k: link[k] for k in ("file", "line", "digest")}
    assert "concern" not in _item("导出 PDF", older)
    retained = _locations(text, {"m": link})["retained"]
    assert _item("导出 PDF", retained["m"])["concern"] == "unconfirmed"
    assert not _locations("exportPdf()", retained)["retained"]
    assert "concern" not in _item("导出 PDF", _locations("exportPdf()")["current"]["1"])


async def test_unconfirmed_line_stays_private_and_repair_replaces_the_hint(team, alex, monkeypatch):
    async def developer(engine, model, prompt, *, workdir, **kwargs):
        alex.calls.append(prompt)
        first = len(alex.calls) == 1
        method = "exportJson" if first else "exportCsv"
        Path(workdir, "app.txt").write_text(f"original\n{method}(sensitive_internal_name)\n")
        ref = "0" if first else "1"
        return SimpleNamespace(text=f"导出已完成。\n【对应】{ref} app.txt:2", networked=False, error="")

    monkeypatch.setattr("src.agents.team_engines.run_developer", developer)
    async with _client(team) as owner, _client(team, team.member) as member:
        request = "请补充 CSV 导出文档"
        source, _, card = await _deliver(owner, team, request)
        work = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        detail = f"{team.base}/issues/by-number/{work['issueNumber']}"
        visible = (await owner.get(detail)).json()["channelDispatch"]
        assert visible["canAccept"]
        first = visible["requirementReview"]
        [item] = first["items"]
        assert item["concern"] == "unconfirmed"
        assert item["evidence"] == {"file": "app.txt", "line": 2}
        assert "sensitive_internal_name" not in str(visible) and "targetMask" not in str(visible)
        assert "requirementReview" not in (await member.get(detail)).json()["channelDispatch"]
        listing = f"{team.channel}/board"
        [row] = (await owner.get(listing)).json()["items"]
        assert row["reviewConcerns"] == 1 and "unlocatedRequirements" not in row
        [other] = (await member.get(listing)).json()["items"]
        assert "reviewConcerns" not in other
        await _say(owner, team, f"@alex 请补上以下要求中尚未处理的部分。\n1. {request}",
                   threadId=source["id"], replyTo=first["deliveryMessageId"])
        await _submitted(team, work, 2)
        latest = (await owner.get(detail)).json()["channelDispatch"]
        [updated] = latest["requirementReview"]["items"]
        assert latest["canAccept"] and updated == {k: v for k, v in item.items() if k != "concern"}
        [row] = (await owner.get(listing)).json()["items"]
        assert "reviewConcerns" not in row
