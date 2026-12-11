"""Shared context is opt-in and bound to a visible scope, source and version."""
import pytest

from src.agents.principal import OWNER, Principal
from src.agents.team_tools import TeamGrant
from src.web import app_channel_agents, app_channels, app_specs, app_views
from src.workflow import wiki
from src.workflow.members.spec_cards import SpecCards
from src.workflow.members.team_context import channel_context, read_context
from src.workflow.specs import SPEC_FOLDER, render
from tests.unit.test_channel_agents_answer import _agent_replies, _client, _say, _until, home, team  # noqa: F401


def _board(team, browser):
    response = browser.get(team.channel + "/board")
    assert response.status_code == 200
    return response.json().get("agreements", [])


def _message(team, body, thread=None):
    posted = team.owner.post(team.channel + "/messages", json={"body": body, **({"threadId": thread} if thread else {})})
    assert posted.status_code == 200, posted.text
    return posted.json()["id"]


async def test_human_decision_survives_chatter_without_broadcasting_unapproved_suggestions(team):
    root = _message(team, "导出设计")
    other = _message(team, "另一项独立工作")
    message = _message(team, "团队定了，首版只支持 CSV。", root)
    _message(team, "决定先做 PDF 吗？", root)
    for i in range(15):
        _message(team, f"讨论细节 {i}", root)
    where = {"id": team.channel_id, "thread": root}
    assert not channel_context(team.root, where)
    assert not _board(team, team.member)
    [candidate] = _board(team, team.owner)
    assert candidate["messageId"] == message and candidate["scope"] == "suggestion"
    url = team.channel + "/consensus"
    body = {**candidate, "scope": "topic", "text": "首版只支持 CSV，暂缓 Excel"}
    assert team.member.post(url, json=body).status_code == 403
    assert team.owner.post(url, json={**body, "threadId": other}).status_code == 409
    saved = team.owner.post(url, json=body)
    assert saved.status_code == 200 and saved.json()["revision"] == 1
    assert team.owner.post(url, json=body).status_code == 409
    assert not channel_context(team.root, {**where, "thread": other})
    async with _client(team, team.member) as member:
        await _say(member, team, "@helper 按确定的方案继续", threadId=root)
        await _until(lambda: _agent_replies(team, team.member, root))
    assert team.seen.prompts[0].count(body["text"]) == 1
    [current] = _board(team, team.member)
    edit = f"{url}?messageId={message}"
    assert team.member.get(edit).status_code == 403
    assert team.owner.get(edit).json() == current
    updated = {**current, "scope": "channel", "text": "本阶段开放 Excel"}
    assert team.owner.post(url, json=updated).json()["revision"] == 2
    assert "暂缓 Excel" not in channel_context(team.root, where)
    assert "本阶段开放 Excel" in channel_context(team.root, {**where, "thread": other})
    assert not channel_context(team.root, {**where, "id": "other"})
    assert team.owner.post(url, json={**current, "scope": "dismissed"}).status_code == 409
    assert team.owner.post(url, json={**updated, "revision": 2, "scope": "dismissed"}).is_success
    assert not _board(team, team.member) and not _board(team, team.owner)
    assert not channel_context(team.root, where)
    reopen = team.owner.get(edit).json()
    assert reopen["revision"] == 3 and reopen["scope"] == "suggestion"
    assert team.owner.post(url, json={**reopen, "scope": "topic"}).is_success
    with app_channels.channels(team.root).history.database(write=True) as conn:
        conn.execute("UPDATE messages SET removed=1 WHERE id=?", (message,))
    assert team.owner.get(edit).status_code == 404
    assert not _board(team, team.member) and not channel_context(team.root, where)


def test_workspace_promotion_is_staged_and_requires_sharing_and_fresh_approval(team):
    settings = team.base + "/settings"
    url = team.channel + "/consensus"
    message = _message(team, "我们决定先服务小团队")
    body = {"scope": "workspace", "revision": 0, "messageId": message, "threadId": message, "text": "先服务小团队"}
    assert team.owner.post(url, json=body).status_code == 409
    saved = team.owner.patch(settings, json={"mode": "team", "context": "开发工具", "shareChannelContext": True})
    assert saved.status_code == 200
    response = team.owner.post(url, json=body)
    assert response.status_code == 200, response.text
    proposal = response.json()["proposalId"]
    [review] = team.owner.get(team.base + "/proposals").json()["proposals"]
    assert review["channelSource"] == {"channelId": team.channel_id, "threadId": message, "messageId": message}
    assert review["evidence"][0]["type"] == "human"
    assert team.member.get(team.channel + "/board").json()["context"] == {"background": "开发工具"}
    assert team.member.get(team.base + "/proposals").json()["proposals"] == []
    accept = f"{team.base}/proposals/{proposal}/accept"
    assert team.member.post(accept, json={}).status_code == 403
    team.owner.patch(settings, json={"shareChannelContext": False})
    assert team.owner.post(accept, json={}).status_code == 409
    team.owner.patch(settings, json={"shareChannelContext": True})
    assert team.owner.post(accept, json={}).status_code == 200
    assert team.member.get(team.channel + "/board").json()["context"]["background"] == "开发工具\n先服务小团队"


def test_long_handoff_uses_exact_approved_snapshot_and_tool_reads_ignore_new_wiki_drafts(team):
    service = app_channels.channels(team.root)
    cards = SpecCards(service.registry.directory)
    owner = Principal(OWNER, app_views.owner_id(team.root))
    body = render(goal="交付", scenarios="情境" * 2200 + "最后一个用户场景", acceptance=["能导出"],
                  out_of_scope="不得导出客户手机号")
    page = wiki.agent_write_page(team.root, owner_id=owner.id, agent_id=team.agent, folder=SPEC_FOLDER,
                                 title="导出", body=body)
    def approve(version, content, thread=None):
        card = cards.submit(channel="source", thread="source-thread", staff="pm", agent=team.agent,
                            page=page["id"], slug=page["slug"], title="导出", version=version,
                            acceptance=["能导出"], body=content)
        cards.decide(card["id"], state="approved", person=owner.id, target=team.channel_id)
        post = service.post(owner, team.channel_id, "交接消息中没有完整正文", thread=thread,
                            card="spec:handoff:" + card["id"])
        cards.handed_off(card["id"], thread or post["id"])
        return card["id"], thread or post["id"]
    first, thread = approve(1, body)
    where = {"id": team.channel_id, "thread": thread, "specId": first}
    compact = channel_context(team.root, where, full_spec=False)
    assert "不得导出客户手机号" in compact and "read_spec" in compact and "最后一个用户场景" not in compact
    assert "最后一个用户场景" in channel_context(team.root, where)
    display = read_context(team.root, owner, where, full_spec=False)
    execute = read_context(team.root, owner, where)
    assert display["evidenceVersion"] == execute["evidenceVersion"]
    snapshot = display["facts"]["approvedHandoff"]
    assert snapshot["id"] == first and snapshot["version"] == 1
    assert snapshot["source"] == {"channelId": team.channel_id, "threadId": thread, "messageId": thread}
    next_body = render(goal="新版未发布", scenarios="新方案", acceptance=["能导出"])
    wiki.agent_write_page(team.root, owner_id=owner.id, agent_id=team.agent, folder=SPEC_FOLDER, title="导出", body=next_body)
    args = team.root, service, owner, team.channel_id, team.agent, "导出"
    assert "新版未发布" in app_channel_agents._wiki_recall_for_channel(*args)
    assert not app_channel_agents._wiki_recall_for_channel(*args, approved_page=page["id"])
    grant = TeamGrant(team.root, team.channel_id, thread, "helper", team.agent, "read", spec_id=first)
    read = app_specs.team_tool(grant, "read_spec", {"slug": page["slug"]})
    assert not read["isError"] and "最后一个用户场景" in read["text"] and "新版未发布" not in read["text"]
    second, _ = approve(2, next_body, thread)
    assert app_specs.team_tool(grant, "read_spec", {"slug": page["slug"]})["isError"]
    with pytest.raises(ValueError, match="规格已更新"):
        channel_context(team.root, where)
    assert "新方案" in channel_context(team.root, {**where, "specId": second})
    current = read_context(team.root, owner, {**where, "specId": second})["facts"]["approvedHandoff"]
    with service.history.database(write=True) as conn:
        conn.execute("UPDATE messages SET removed = 1 WHERE id = ?", (current["source"]["messageId"],))
    with pytest.raises(ValueError, match="规格已更新或交接不可见"):
        read_context(team.root, owner, {**where, "specId": second})
