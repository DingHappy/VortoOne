"""Private recommendations must not survive a change to their actual source handoff."""
import json

import pytest

from src.web import app_channel_agents, app_channels, app_verdicts
from src.workflow.members.recommendation_scope import ScopeChanged
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_channel_recommendation_confirm import (
    _confirm, _enable_fake_task_execution, _issues,
)
from tests.unit.test_channel_recommendations import _choice, _model, preview  # noqa: F401
from tests.unit.test_member_agents import _finish, home  # noqa: F401


def _handoff(team, thread=None, *, page="export", version=1):
    root = team["root"]
    owner = app_verdicts._owner(root)
    history = app_channels.channels(root)
    channel = team["team_channel"].split("/")[-1]
    specs = app_verdicts._specs(root)
    text = f"仅限内部的规格原文 {page} 版本 {version}"
    card = specs.submit(channel=channel, thread="", staff="product", agent="product", page=page, slug=page,
                        title=page, version=version, acceptance=[text], body=text)
    source = history.post(owner, channel, text, card="spec:review:" + card["id"])
    specs.attach(card["id"], source["id"])
    specs.decide(card["id"], state="approved", person=owner.id, target=channel)
    delivery = history.post(owner, channel, text, thread=thread, card="spec:handoff:" + card["id"])
    specs.handed_off(card["id"], thread or delivery["id"])
    return thread or delivery["id"]


def _suggest(team, thread, text="请整理导出说明。", *, client=None):
    service = app_channels.channels(team["root"])
    channel = team["team_channel"].split("/")[-1]
    service.post_as_agent(channel, "eng-preview", team["targets"]["engineering"]["id"], text,
                          thread=thread, client=client or thread + text)
    return text


def _model_for(team, monkeypatch, kind="agent"):
    answer = {"kind": kind, "reason": "按当前要求接手",
              "primary": _choice(team, "documents" if kind == "agent" else "person", "核对导出说明")}
    if kind == "collaboration":
        answer["assistant"] = _choice(team, "documents", "撰写说明草稿")
    return _model(monkeypatch, answer)


def _preview(team, draft):
    response = team["owner"].post(team["url"], json={"text": draft})
    assert response.status_code == 200, response.text
    return response.json()


def _accept(team, token):
    return _confirm(team, token, caller=team["owner"])


@pytest.mark.parametrize("kind", ["agent", "person", "collaboration"])
def test_old_suggestion_cannot_be_confirmed_or_refreshed_as_current(preview, monkeypatch, kind):
    thread = _handoff(preview)
    draft = _suggest(preview, thread, "请核对导出说明。" if kind == "agent" else "小王，请核对导出说明。")
    calls = _model_for(preview, monkeypatch, kind)
    token = _preview(preview, draft)["confirmationToken"]
    assert "仅限内部的规格原文" not in json.dumps(calls, ensure_ascii=False)
    _handoff(preview, thread, version=2)
    for _ in range(2):
        refusal = _accept(preview, token)
        assert refusal.status_code == 409 and refusal.json()["error"]["code"] == "recommendation.scope_changed"
    stale = _preview(preview, draft)
    assert stale["kind"] == "clarify" and "confirmationToken" not in stale
    assert len(calls) == 1 and not _issues(preview) and not preview["pool"].jobs


async def test_unrelated_thread_does_not_cancel_a_suggestion_and_completed_receipt_is_stable(preview, monkeypatch):
    thread = _handoff(preview)
    draft = _suggest(preview, thread)
    _model_for(preview, monkeypatch)
    token = _preview(preview, draft)["confirmationToken"]
    _handoff(preview, page="billing")
    seen = _enable_fake_task_execution(preview, monkeypatch, "说明已整理")
    first = _accept(preview, token).json()
    assert first["status"] == "agent_started"
    await _finish(preview["pool"], first["taskId"])
    receipt = _accept(preview, token).json()
    assert receipt["status"] == "agent_completed"
    _handoff(preview, thread, version=2)
    assert _accept(preview, token).json() == receipt
    assert len(seen) == 1


def test_identical_agent_text_from_two_threads_requires_clarification(preview, monkeypatch):
    draft = _suggest(preview, _handoff(preview))
    _suggest(preview, _handoff(preview, page="other"), draft)
    calls = _model_for(preview, monkeypatch)
    reply = _preview(preview, draft)
    assert reply["kind"] == "clarify" and "confirmationToken" not in reply and not calls
    assert _preview(preview, "请整理另一个独立任务的说明。")["confirmationToken"]


def test_repeat_in_same_scope_is_unambiguous_but_cannot_copy_an_old_handoff(preview, monkeypatch):
    thread = _handoff(preview)
    draft = _suggest(preview, thread)
    _suggest(preview, thread, draft, client="resend")
    calls = _model_for(preview, monkeypatch)
    assert _preview(preview, draft)["confirmationToken"]
    _handoff(preview, thread, version=2)
    _suggest(preview, thread, draft, client="new-handoff")
    assert _preview(preview, draft)["kind"] == "clarify"
    assert len(calls) == 1


def test_membership_rechecked_after_unlocked_lookup(preview, monkeypatch):
    from src.workflow.members import recommendation_scope

    draft = _suggest(preview, _handoff(preview))
    calls = _model_for(preview, monkeypatch)
    lookup = recommendation_scope._matching_messages
    member = preview["member"]

    def revoke(*args):
        rows = lookup(*args)
        endpoint = f"{preview['team_channel']}/members/people/{member.member_id}"
        assert preview["owner"].delete(endpoint).status_code == 204
        return rows

    monkeypatch.setattr(recommendation_scope, "_matching_messages", revoke)
    response = member.post(preview["url"], json={"text": draft})
    assert response.status_code in (403, 404) and not calls


async def test_scope_change_while_queued_prevents_worker_execution(preview, monkeypatch):
    thread = _handoff(preview)
    draft = _suggest(preview, thread)
    _model_for(preview, monkeypatch)
    token = _preview(preview, draft)["confirmationToken"]
    seen = _enable_fake_task_execution(preview, monkeypatch, "不应出现")
    task_id = _accept(preview, token).json()["taskId"]
    _handoff(preview, thread, version=2)
    with pytest.raises(ScopeChanged):
        await _finish(preview["pool"], task_id)
    assert not seen


async def test_obsolete_completed_draft_cannot_create_a_review_issue(preview, monkeypatch):
    thread = _handoff(preview)
    draft = _suggest(preview, thread, "请小王审核导出说明。")
    _model_for(preview, monkeypatch, "collaboration")
    token = _preview(preview, draft)["confirmationToken"]
    _enable_fake_task_execution(preview, monkeypatch, "旧范围结果")
    monkeypatch.setattr(preview["service"], "on_update", lambda *_: None)
    task_id = _accept(preview, token).json()["taskId"]
    await _finish(preview["pool"], task_id)
    assert TaskLedger(preview["root"]).load(task_id).status == "done"
    _handoff(preview, thread, version=2)
    app_channel_agents.sweep(preview["root"])
    failed = _accept(preview, token)
    assert failed.status_code == 200 and failed.json()["status"] == "agent_failed"
    assert "旧范围结果" not in failed.text and not _issues(preview)


def test_legacy_plans_keep_unrelated_private_work_but_never_adopt_a_new_scope(preview):
    from src.workflow.members.recommendation_scope import current_suggestion

    service = app_channels.channels(preview["root"])
    owner = app_verdicts._owner(preview["root"])
    draft = _suggest(preview, _handoff(preview))
    plan = {"channel": preview["team_channel"].split("/")[-1], "draft": "另一条没有关联建议的草稿"}
    with current_suggestion(service, owner, plan):
        pass
    with pytest.raises(ScopeChanged), current_suggestion(service, owner, dict(plan, draft=draft)):
        pytest.fail("旧凭据不能补签今天的范围")
