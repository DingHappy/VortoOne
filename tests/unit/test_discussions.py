"""结构化研讨（ADR-038 第 6 步）：各自写 → 一起贴出 → 红队挑刺 → 汇总并保留分歧 → 人拍板 → 产品写规格书。

走真实的派发、执行池、团队工具 MCP 和频道记录；原生 agent 的模型和外部 harness 换成假的。
"""
import asyncio
import json

import httpx
import pytest

from src.web import app_discussions, app_views
from src.workflow import wiki
from tests.unit.test_channel_agents_answer import (  # noqa: F401 - pytest fixtures
    _client,
    _until,
    home,
    team,
)
from tests.unit.test_seats import _seat
from tests.unit.test_specs import _call, _specialist


def _server(team_mcp):
    return json.load(open(team_mcp[0], encoding="utf-8"))["mcpServers"]["vortoone_team"]


async def _tools(server):
    async with httpx.AsyncClient(headers=server["headers"]) as client:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        return {tool["name"] for tool in (await client.post(server["url"], json=body)).json()["result"]["tools"]}


def _text(result):
    return "".join(part.get("text", "") for part in result["content"])


def _thread(team, root_id):
    rows = team.owner.get(f"{team.channel}/messages", params={"threadId": root_id}).json()["messages"]
    return [row["body"] for row in rows]


def _cast(team):
    """原生 helper、Claude Code 的 pm（产品，也汇总）、Gemini 的 gem 当作者；Claude Code 的 critic 是「评审」。"""
    team.owner.headers.update({"Origin": "http://testserver"})
    _specialist(team, "pm", "product", team.channel)
    _specialist(team, "critic", "reviewer", team.channel)
    _seat(team, "gem", "dev", "gemini-cli")


GOOD_CRITIQUE = {"items": [{"draft": 1, "where": "做法", "problem": "没说导出多大的文件", "evidence": "现在最大 5 万行"},
                           {"draft": 3, "where": "风险", "problem": "没考虑权限"}]}
GOOD_MEMO = {"options": [{"title": "只做 CSV", "summary": "先做 CSV", "pros": "快", "cons": "Excel 用户要转",
                          "sources": [1, 3]},
                         {"title": "直接做 Excel", "summary": "上 xlsx", "sources": [2]}],
             "disagreements": "文件大小上限没谈拢", "questions": ["要不要限制 5 万行？"], "recommend": 1,
             "recommend_reason": "先快速上线"}


def _fake(monkeypatch, *, critic=None, memo=None, draft_fails=(), seen=None):
    """按提示词分辨这一步是谁：作者写方案、红队挑刺、汇总人写备忘、拍板后产品写规格书。"""
    seen = seen if seen is not None else {}
    seen.setdefault("calls", [])

    async def harness(harness_id, prompt, *, team_mcp=None, team_acp=None, **kwargs):
        if "你是这次结构化研讨的作者之一" in prompt:
            who = "pm" if harness_id == "claude-code" else "gem"
            seen["calls"].append(("draft", who))
            if team_mcp:
                seen.setdefault("draft_tools", await _tools(_server(team_mcp)))
            if who in draft_fails:
                return {"ok": False, "error": "崩了", "harnessId": harness_id}
            return {"ok": True, "text": f"{who} 的方案：做法、理由、风险、不做什么", "harnessId": harness_id}
        server = _server(team_mcp)
        if "你是这次结构化研讨的红队" in prompt:
            seen["calls"].append(("critique", prompt))
            seen.setdefault("critic_tools", await _tools(server))
            seen.setdefault("transcript", _text(await _call(server, "read_discussion", {})))
            if critic is not None:
                return await critic(server, prompt)
            seen.setdefault("bad_draft", await _call(server, "report_critique", {"items": [
                {"draft": 9, "where": "x", "problem": "y"}]}))
            assert (await _call(server, "report_critique", GOOD_CRITIQUE))["isError"] is False
            return {"ok": True, "text": "提了 2 条", "harnessId": harness_id}
        if "你是这次结构化研讨的汇总人" in prompt:
            seen["calls"].append(("memo", prompt))
            if memo is not None:
                return await memo(server, prompt)
            seen.setdefault("swallowed", await _call(server, "submit_memo", {"options": [
                {"title": "只做 CSV", "summary": "先做 CSV", "sources": [1]}]}))
            assert (await _call(server, "submit_memo", GOOD_MEMO))["isError"] is False
            return {"ok": True, "text": "备忘写好了", "harnessId": harness_id}
        seen["calls"].append(("other", prompt))
        seen.setdefault("other_tools", await _tools(server))
        seen.setdefault("other_read", await _call(server, "read_discussion", {}))
        return {"ok": True, "text": "规格书在写了", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)
    return seen


async def _start(client, team, **extra):
    body = {"question": "导出功能要不要支持 Excel？", "authors": ["helper", "pm", "gem"], "critic": "critic",
            "summarizer": "pm", **extra}
    return await client.post(f"{team.channel}/discussions", json=body)


async def _state(team, discussion_id, want, timeout=8.0):
    """等研讨到某一段。到「等拍板」时还要等拍板卡贴出来：状态先改、卡片后贴，机器忙时测试会抢在卡片前读话题。"""
    def reached():
        shown = team.owner.get(f"{team.channel}/discussions/{discussion_id}").json()
        return shown["state"] == want and (want != "deciding" or bool(shown["memoMessageId"]))
    await _until(reached, timeout)


def test_the_plan_recommends_authors_from_different_vendors_and_a_reviewer_as_red_team(team):
    _cast(team)
    plan = team.owner.get(f"{team.channel}/discussion-plan").json()
    assert set(plan["authors"]) == {"helper", "pm", "gem"}           # 三家各一位
    assert plan["critic"] == "critic" and plan["summarizer"] == "pm" and plan["canStart"] is True
    shown = {agent["handle"]: agent for agent in plan["agents"]}
    assert shown["critic"]["role"] == "reviewer" and shown["critic"]["teamTools"] is True
    assert shown["helper"]["teamTools"] is False                     # 原生 agent 拿不到团队工具，当不了红队和汇总


def test_without_a_reviewer_the_plan_says_what_to_set_up(team):
    team.owner.headers.update({"Origin": "http://testserver"})
    _specialist(team, "pm", "product", team.channel)
    plan = team.owner.get(f"{team.channel}/discussion-plan").json()
    assert plan["critic"] is None and plan["canStart"] is False
    assert any("评审" in note for note in plan["notes"])


async def test_a_whole_discussion_from_independent_drafts_to_a_decision_and_a_spec_request(team, monkeypatch):
    from src.workflow.members.team_context import channel_context
    _cast(team)
    seen = _fake(monkeypatch)
    team.seen.reply = "helper 的方案：原生做法"
    team.seen.release = asyncio.Event()                              # 原生作者先卡住：别的方案交了也先不贴
    async with _client(team) as owner:
        started = await _start(owner, team)
        assert started.status_code == 201, started.text
        shown = started.json()
        thread = shown["threadId"]
        await _until(lambda: len([c for c in seen["calls"] if c[0] == "draft"]) == 2 or None)
        await asyncio.sleep(0.3)
        bodies = _thread(team, thread)
        assert not any("的方案" in body for body in bodies), bodies   # 交了的方案在都交齐之前不进话题
        team.seen.release.set()
        await _state(team, shown["id"], "deciding")
    bodies = _thread(team, thread)
    assert bodies[0].startswith("【研讨】导出功能要不要支持 Excel？")
    drafts = [body for body in bodies if body.startswith("【研讨·方案")]
    assert [body.splitlines()[0] for body in drafts] == ["【研讨·方案 1】", "【研讨·方案 2】", "【研讨·方案 3】"]
    assert "helper 的方案" in drafts[0] and "pm 的方案" in drafts[1] and "gem 的方案" in drafts[2]
    assert not any(body.startswith("helper 的方案") for body in bodies)        # 原生作者的回答只以方案的样子贴一次
    # 写方案这一段只给读的工具
    assert "read_topic" in seen["draft_tools"]
    assert not {"post", "hand_off", "ask_decision", "draft_spec", "report_critique", "read_discussion"} & seen["draft_tools"]
    # 红队：读到全部方案；编号不对的拒收；挑刺贴进话题
    assert {"read_discussion", "report_critique"} <= seen["critic_tools"] and "post" not in seen["critic_tools"]
    assert all(f"方案 {n}" in seen["transcript"] for n in (1, 2, 3)) and "<vortocode_untrusted_memory>" in seen["transcript"]
    assert seen["bad_draft"]["isError"] is True and "方案编号是 1～3" in _text(seen["bad_draft"])
    critique = next(body for body in bodies if body.startswith("【研讨·挑刺 第 1 轮】"))
    assert "方案 1 · 做法：没说导出多大的文件（依据：现在最大 5 万行）" in critique
    # 汇总：吞掉少数意见的备忘拒收；拍板卡贴出，备忘进 Wiki「决策备忘」
    assert seen["swallowed"]["isError"] is True and "方案 2、3 没有被任何选项引用" in _text(seen["swallowed"])
    memo_card = next(body for body in bodies if body.startswith("【决策备忘】"))
    assert "选项 1「只做 CSV」（出自方案 1、方案 3）" in memo_card and "请在这张卡上拍板" in memo_card
    view = team.owner.get(f"{team.channel}/discussions/{shown['id']}").json()
    assert view["canDecide"] is True and view["memo"]["recommend"] == 1 and view["calls"] == 5
    page = wiki.agent_page_version(team.root, app_views.member_agent_id(team.root, "pm"), folder="决策备忘",
                                   slug=view["memoPage"])
    assert page is not None and "方案原文" in page["body"] and "文件大小上限没谈拢" in page["body"]
    # 成员不是发起人：看得到，拍不了板
    assert team.member.get(f"{team.channel}/discussions/{shown['id']}").json()["canDecide"] is False
    assert team.member.post(f"{team.channel}/discussions/{shown['id']}/decide", json={"option": 1}).status_code == 403
    where = {"id": team.channel_id, "thread": thread}
    assert not channel_context(team.root, where)
    # 所有者拍板：话题里说结果，请产品 agent 照选定的选项写规格书，它读得到整个研讨
    async with _client(team) as owner:
        decided = await owner.post(f"{team.channel}/discussions/{shown['id']}/decide",
                                   json={"option": 1, "note": "先上 CSV"})
        assert decided.status_code == 200, decided.text
        await _until(lambda: seen.get("other_read"))
    assert decided.json()["state"] == "decided" and decided.json()["choice"] == 1
    context = channel_context(team.root, where)
    assert "只做 CSV" in context and "先上 CSV" in context and "helper 的方案" not in context
    decision = next(body for body in _thread(team, thread) if body.startswith("【拍板】"))
    assert "选了选项 1「只做 CSV」" in decision and "@pm" in decision and "附言：先上 CSV" in decision
    assert {"read_discussion", "draft_spec", "submit_spec"} <= seen["other_tools"]
    assert "选了选项 1「只做 CSV」" in _text(seen["other_read"])
    assert team.owner.post(f"{team.channel}/discussions/{shown['id']}/decide", json={"option": 2}).status_code == 409


async def test_fewer_than_two_drafts_stops_the_discussion(team, monkeypatch):
    _cast(team)
    seen = _fake(monkeypatch, draft_fails=("pm", "gem"))
    async with _client(team) as owner:
        shown = (await _start(owner, team)).json()
        await _state(team, shown["id"], "failed")
        # The state is persisted before the agent posts its final notice.
        await _until(lambda: any("【研讨停下了】" in body for body in _thread(team, shown["threadId"])))
    view = team.owner.get(f"{team.channel}/discussions/{shown['id']}").json()
    assert "只有 1 份" in view["reason"]
    assert not any(body.startswith("【研讨·方案") for body in _thread(team, shown["threadId"]))
    assert not [call for call in seen["calls"] if call[0] == "critique"]


async def test_a_missing_author_is_named_and_the_rest_carry_on(team, monkeypatch):
    _cast(team)

    async def critic(server, prompt):
        assert "方案 1（@helper）、方案 2（@pm）" in prompt
        assert (await _call(server, "report_critique", {"items": [GOOD_CRITIQUE["items"][0]]}))["isError"] is False
        return {"ok": True, "text": "1 条", "harnessId": "claude-code"}

    async def memo(server, prompt):
        options = [{**GOOD_MEMO["options"][0], "sources": [1, 2]}]
        assert (await _call(server, "submit_memo", {"options": options}))["isError"] is False
        return {"ok": True, "text": "好了", "harnessId": "claude-code"}
    _fake(monkeypatch, draft_fails=("gem",), critic=critic, memo=memo)
    async with _client(team) as owner:
        shown = (await _start(owner, team)).json()
        await _state(team, shown["id"], "deciding")
    bodies = _thread(team, shown["threadId"])
    assert len([body for body in bodies if body.startswith("【研讨·方案")]) == 2
    assert any("没有交回方案" in body and "＠gem" not in body and "@gem" in body for body in bodies)


async def test_a_red_team_that_never_uses_the_tool_is_asked_once_more_then_the_discussion_stops(team, monkeypatch):
    _cast(team)

    async def silent(server, prompt):
        return {"ok": True, "text": "我觉得都挺好", "harnessId": "claude-code"}
    seen = _fake(monkeypatch, critic=silent)
    async with _client(team) as owner:
        shown = (await _start(owner, team)).json()
        await _state(team, shown["id"], "failed")
    critiques = [call for call in seen["calls"] if call[0] == "critique"]
    assert len(critiques) == 2 and "务必用它交回" in critiques[1][1]
    assert "连续两次没有用 report_critique 交回" in team.owner.get(
        f"{team.channel}/discussions/{shown['id']}").json()["reason"]


async def test_two_rounds_authors_answer_their_own_critiques_and_the_second_round_may_find_nothing(team, monkeypatch):
    _cast(team)
    rounds = []

    async def critic(server, prompt):
        rounds.append(prompt)
        if len(rounds) == 1:
            refused = await _call(server, "report_critique", {"none_left": True})
            assert refused["isError"] is True                        # 第一轮必须挑出问题
            assert (await _call(server, "report_critique", GOOD_CRITIQUE))["isError"] is False
        else:
            assert "这是第二轮" in prompt
            assert (await _call(server, "report_critique", {"none_left": True}))["isError"] is False
        return {"ok": True, "text": "好了", "harnessId": "claude-code"}
    team.seen.reply = "helper 接受：加上文件大小上限"
    _fake(monkeypatch, critic=critic)
    async with _client(team) as owner:
        shown = (await _start(owner, team, rounds=2)).json()
        await _state(team, shown["id"], "deciding")
    bodies = _thread(team, shown["threadId"])
    assert any(body.startswith("【研讨·回应 第 1 轮】") and "加上文件大小上限" in body for body in bodies)
    assert any(body.startswith("【研讨·挑刺 第 2 轮】") and "都解决了" in body for body in bodies)
    native_prompts = [prompt for prompt in team.seen.prompts if "红队针对你的方案提的问题" in prompt]
    assert native_prompts and "没说导出多大的文件" in native_prompts[0] and "没考虑权限" not in native_prompts[0]


async def test_sending_the_memo_back_asks_the_summarizer_to_rewrite_with_the_reason(team, monkeypatch):
    _cast(team)
    seen = _fake(monkeypatch)
    async with _client(team) as owner:
        shown = (await _start(owner, team)).json()
        await _state(team, shown["id"], "deciding")
        back = await owner.post(f"{team.channel}/discussions/{shown['id']}/send-back", json={"note": "把成本算一下"})
        assert back.status_code == 200 and back.json()["state"] == "summarizing"
        await _until(lambda: len([c for c in seen["calls"] if c[0] == "memo"]) == 2 or None)
        await _state(team, shown["id"], "deciding")
    memos = [call[1] for call in seen["calls"] if call[0] == "memo"]
    assert "把成本算一下" in memos[1] and "退回" in memos[1]
    assert any(body.startswith("【研讨·退回备忘】") for body in _thread(team, shown["threadId"]))


async def test_stopping_during_drafting_posts_nothing_more(team, monkeypatch):
    _cast(team)
    seen = _fake(monkeypatch)
    team.seen.release = asyncio.Event()
    async with _client(team) as owner:
        shown = (await _start(owner, team)).json()
        await _until(lambda: len([c for c in seen["calls"] if c[0] == "draft"]) == 2 or None)
        stopped = await owner.post(f"{team.channel}/discussions/{shown['id']}/stop")
        assert stopped.status_code == 200 and stopped.json()["state"] == "stopped"
        team.seen.release.set()
        await asyncio.sleep(0.5)
    bodies = _thread(team, shown["threadId"])
    assert any(body.startswith("【研讨已停止】") for body in bodies)
    assert not any(body.startswith("【研讨·方案") or "的方案" in body for body in bodies)
    assert not [call for call in seen["calls"] if call[0] == "critique"]


async def test_the_red_team_must_be_a_reviewer_who_is_not_an_author(team, monkeypatch):
    _cast(team)
    _fake(monkeypatch)
    async with _client(team) as owner:
        not_reviewer = await _start(owner, team, authors=["helper", "gem"], critic="pm", summarizer="critic")
        assert not_reviewer.status_code == 409 and "评审" in not_reviewer.json()["error"]["message"]
        author = await _start(owner, team, authors=["helper", "critic"])
        assert author.status_code == 409 and "不能是作者" in author.json()["error"]["message"]
        native = await _start(owner, team, authors=["pm", "gem"], summarizer="helper")
        assert native.status_code == 409 and "团队工具" in native.json()["error"]["message"]


async def test_a_member_may_start_one_but_not_with_the_owners_personal_subscriptions(team, monkeypatch):
    _cast(team)
    _fake(monkeypatch)
    async with _client(team, team.member) as member:
        refused = await _start(member, team)
        assert refused.status_code == 409 and "所有者本人的订阅" in refused.json()["error"]["message"]
    plan = team.member.get(f"{team.channel}/discussion-plan").json()
    assert "pm" not in plan["authors"] and plan["canStart"] is False


async def test_a_discussion_can_start_inside_an_existing_topic_but_only_one_at_a_time(team, monkeypatch):
    _cast(team)
    _fake(monkeypatch)
    team.seen.release = asyncio.Event()
    async with _client(team) as owner:
        topic = (await owner.post(f"{team.channel}/messages", json={"body": "导出功能怎么做？"})).json()
        started = await _start(owner, team, threadId=topic["id"])
        assert started.status_code == 201 and started.json()["threadId"] == topic["id"]
        again = await _start(owner, team, threadId=topic["id"])
        assert again.status_code == 409 and "已经有一次研讨" in again.json()["error"]["message"]
        assert (await _start(owner, team, threadId="no-such-topic")).status_code in (404, 409)
        team.seen.release.set()
        await _state(team, started.json()["id"], "deciding")
    assert _thread(team, topic["id"])[0] == "导出功能怎么做？"


async def test_a_restart_marks_steps_that_never_reached_the_pool_and_moves_on(team):
    from src.web.app_discussions import _store
    store = _store(team.root)
    row = store.create(channel=team.channel_id, thread="t", question="q", initiator="o", initiator_kind="owner",
                       authors=["helper", "pm"], critic="critic", summarizer="pm", rounds=1)
    store.attach(row["id"], message="m", thread="t")
    for staff in ("helper", "pm"):
        store.add_step(discussion=row["id"], task=f"task-missing-{staff}", stage="draft", round=1, staff=staff,
                       message="m")
    await app_discussions.sweep(team.root)
    after = store.get(row["id"])
    assert after["state"] == "failed" and "只有 0 份" in after["reason"]
    assert {step["error"] for step in store.steps(row["id"])} == {"服务重启时这一步还没开始"}


def test_tools_outside_a_discussion_step_do_not_include_the_stage_tools(team):
    from src.agents.team_tools import TeamGrant
    grant = TeamGrant(root=team.root, channel_id=team.channel_id, thread="", staff="pm", agent_id="", task_id="t1")
    shown = app_discussions.tools_for(grant, {"post", "read_topic", "report_critique", "submit_memo", "read_discussion"})
    assert shown == {"post", "read_topic"}


@pytest.mark.parametrize("args, problem", [
    ({"items": [{"draft": 1, "where": "x"}]}, "必填"),
    ({"items": []}, "1～12"),
    ({"none_left": "yes"}, "true 或 false"),
])
def test_the_critique_contract_rejects_items_without_a_reason(args, problem):
    from src.agents.team_tools import check_args
    with pytest.raises(ValueError, match=problem):
        check_args("report_critique", args)


def test_memo_sources_must_be_draft_numbers():
    from src.agents.team_tools import check_args
    with pytest.raises(ValueError, match="sources"):
        check_args("submit_memo", {"options": [{"title": "a", "summary": "b", "sources": []}]})
    with pytest.raises(ValueError, match="sources"):
        check_args("submit_memo", {"options": [{"title": "a", "summary": "b", "sources": ["1"]}]})
