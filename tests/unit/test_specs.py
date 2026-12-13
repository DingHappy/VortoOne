"""规格书与交接（ADR-038 第 3 步）：模板、agent 写 Wiki、批准卡、批准后交接到 #开发 开话题叫开发开工、退回。"""
import json

import httpx
import pytest

from src.agents.principal import OWNER, Principal
from src.web import app_views
from src.workflow import wiki
from src.workflow.specs import SPEC_FOLDER, SpecError, parse, render
from src.workflow.staff.agent_lifecycle import create_harness_specialist
from tests.unit.test_channel_agents_answer import (  # noqa: F401 - pytest fixtures
    _agent_replies,
    _client,
    _say,
    _until,
    home,
    team,
)
from tests.unit.test_team_channels import _create


def _spec(**extra):
    return render(goal="让新人十分钟内登录", scenarios="新人第一次打开 App", acceptance=["登录页有验证码", "错误提示是中文"],
                  **extra)


def test_the_template_round_trips_and_refuses_half_specs():
    body = _spec(out_of_scope="不做第三方登录")
    parsed = parse(body)
    assert parsed["acceptance"] == ["登录页有验证码", "错误提示是中文"]
    assert parsed["sections"]["不做什么"] == "不做第三方登录" and parsed["sections"]["待定问题"] == "（无）"
    with pytest.raises(SpecError):
        parse(body.replace("## 验收标准", "## 别的"))
    with pytest.raises(SpecError):
        render(goal="x", scenarios="y", acceptance=[])
    with pytest.raises(SpecError):
        render(goal="## 偷偷加一栏", scenarios="y", acceptance=["a"])


def test_an_agent_only_adds_versions_in_a_public_folder(tmp_path):
    root = str(tmp_path)
    first = wiki.agent_write_page(root, owner_id="o1", agent_id="ag1", folder=SPEC_FOLDER, title="登录", body=_spec())
    assert first["version"] == 1
    same = wiki.agent_write_page(root, owner_id="o1", agent_id="ag1", folder=SPEC_FOLDER, title="登录", body=_spec())
    assert same["version"] == 1                                                  # 内容没变不新增版本
    second = wiki.agent_write_page(root, owner_id="o1", agent_id="ag1", folder=SPEC_FOLDER, title="登录",
                                   body=_spec(open_questions="验证码用哪家"), note="补待定问题")
    assert second["version"] == 2 and second["slug"] == first["slug"]
    old = wiki.agent_page_version(root, "ag2", folder=SPEC_FOLDER, slug=first["slug"], version=1)
    assert old["body"] == _spec() and old["latest"] == 2                         # 别的 agent 也读得到
    assert wiki.agent_page_version(root, "ag2", folder="别处", slug=first["slug"]) is None
    assert wiki.agent_page_version(root, "ag2", folder=SPEC_FOLDER, slug=first["slug"], version=3) is None
    with wiki.Wiki(root, None)._database() as conn:                             # type: ignore[arg-type]
        authors = [json.loads(row["author"]) for row in conn.execute("SELECT author FROM revisions")]
    assert authors == [{"type": "agent", "id": "ag1"}] * 2


def _specialist(team, handle, role, channel):
    owner = Principal(OWNER, app_views.owner_id(team.root))
    create_harness_specialist(team.root, owner, harness_id="claude-code", name=handle, handle=handle,
                              instructions=role)
    agent_id = app_views.member_agent_id(team.root, handle)
    assert team.owner.put(f"{team.base}/team-cards/agent/{agent_id}", json={"card": {
        "role": role, "duties": role, "handoff": [], "decisions": ""}}).status_code == 200
    assert team.owner.post(f"{channel}/members", json={"agentId": agent_id}).status_code == 204
    return agent_id


async def _call(server, name, arguments):
    async with httpx.AsyncClient(headers=server["headers"]) as client:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        return (await client.post(server["url"], json=body)).json()["result"]


async def test_product_writes_a_spec_the_owner_approves_and_dev_starts_in_the_target_channel(team, monkeypatch):
    team.owner.headers.update({"Origin": "http://testserver"})
    dev_channel = _create(vars(team), "dev", people=[team.member.member_id])
    dev_channel_id = dev_channel.rsplit("/", 1)[1]
    _specialist(team, "pm", "product", team.channel)
    _specialist(team, "coder", "dev", dev_channel)
    assert team.owner.put(f"{team.base}/team-cards/channel/{team.channel_id}", json={"card": {
        "focus": "研判", "allowed": "只读", "lead": "", "handoffTo": dev_channel_id}}).status_code == 200
    calls = {"pm": [], "coder": []}

    async def fake_claude(harness_id, prompt, *, team_mcp=None, **kwargs):
        server = json.load(open(team_mcp[0], encoding="utf-8"))["mcpServers"]["vortoone_team"]
        async with httpx.AsyncClient(headers=server["headers"]) as client:
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            listed = {tool["name"] for tool in (await client.post(server["url"], json=body)).json()["result"]["tools"]}
        if "draft_spec" in listed:                                              # 产品
            drafted = await _call(server, "draft_spec", {
                "title": "登录页", "goal": "让新人十分钟内登录", "scenarios": "新人第一次打开 App",
                "acceptance": ["登录页有验证码", "错误提示是中文 @coder"]})
            slug = drafted["content"][0]["text"].split("slug ")[1].split("）")[0]
            calls["pm"].append((drafted, await _call(server, "submit_spec", {"slug": slug}), prompt))
            return {"ok": True, "text": "规格写好了", "harnessId": harness_id}
        calls["coder"].append((listed, prompt, await _call(server, "submit_spec", {"slug": "x"})))
        return {"ok": True, "text": "开工了", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", fake_claude)

    async with _client(team) as owner:
        posted = await _say(owner, team, "@pm 写一份登录页的规格书")
        await _until(lambda: any(row["body"] == "规格写好了" for row in _agent_replies(team, team.owner, posted["id"])))
        [(drafted, submitted, _)] = calls["pm"]
        assert drafted["isError"] is False and submitted["isError"] is False, (drafted, submitted)
        review = next(row for row in _agent_replies(team, team.owner, posted["id"]) if row["body"].startswith("【请批准】"))
        card_ref = review["meta"]["specCard"]
        assert card_ref["kind"] == "review" and "@owner" in review["body"]
        card_url = f"{team.channel}/spec-cards/{card_ref['id']}"
        card = (await owner.get(card_url)).json()
        assert card["state"] == "pending" and card["canDecide"] is True and card["version"] == 1
        assert card["defaultTargetChannelId"] == dev_channel_id
        assert card["acceptance"] == ["登录页有验证码", "错误提示是中文 @coder"]
        # 成员看得到卡，但不能批
        member = _client(team, team.member)
        async with member:
            seen = (await member.get(card_url)).json()
            assert seen["canDecide"] is False
            assert (await member.post(f"{card_url}/approve", json={})).status_code == 403
        local = await owner.post(f"{team.base}/channels", json={
            "name": "local", "visibility": "private", "localOnly": True})
        assert local.status_code == 201
        denied = await owner.post(f"{card_url}/approve", json={"targetChannelId": local.json()["id"]})
        assert denied.status_code == 403
        assert (await owner.get(card_url)).json()["state"] == "pending"
        approved = await owner.post(f"{card_url}/approve", json={})
        assert approved.status_code == 200, approved.text
        assert approved.json()["state"] == "approved" and approved.json()["targetChannelId"] == dev_channel_id
        await _until(lambda: calls["coder"])
        again = await owner.post(f"{card_url}/approve", json={})
        assert again.status_code == 409                                           # 只批一次

    handoff_id = approved.json()["handoffMessageId"]
    rows = team.owner.get(f"{dev_channel}/messages").json()["messages"]
    handoff = next(row for row in rows if row["id"] == handoff_id)
    assert handoff["author"]["type"] == "person" and handoff["meta"]["specCard"] == {"kind": "handoff", "id": card["id"]}
    assert "@coder 请按这份规格开工" in handoff["body"] and "1. 登录页有验证码" in handoff["body"]
    assert "＠coder" in handoff["body"]                       # 规格书正文里的 @ 不会叫人
    [(listed, prompt, refused)] = calls["coder"]
    assert "draft_spec" not in listed and "read_spec" in listed                # 写规格书只给产品
    assert refused["isError"] is True
    assert "让新人十分钟内登录" in prompt                                         # 开发读的是规格全文
    in_dev = team.owner.get(f"{dev_channel}/spec-cards/{card['id']}").json()
    assert in_dev["state"] == "approved"
    # 在开发频道里看到的交接卡不给批；不在任何一个频道里的卡看不到
    assert in_dev["canDecide"] is False
    other = _create(vars(team), "other")
    assert team.owner.get(f"{other}/spec-cards/{card['id']}").status_code == 404


async def test_the_owner_sends_a_spec_back_with_a_reason(team, monkeypatch):
    team.owner.headers.update({"Origin": "http://testserver"})
    _specialist(team, "pm", "product", team.channel)
    prompts = []

    async def fake_claude(harness_id, prompt, *, team_mcp=None, **kwargs):
        prompts.append(prompt)
        server = json.load(open(team_mcp[0], encoding="utf-8"))["mcpServers"]["vortoone_team"]
        if len(prompts) == 1:
            drafted = await _call(server, "draft_spec", {"title": "导出", "goal": "导出表格", "scenarios": "月底对账",
                                                         "acceptance": ["能导出 CSV"]})
            slug = drafted["content"][0]["text"].split("slug ")[1].split("）")[0]
            await _call(server, "submit_spec", {"slug": slug})
        return {"ok": True, "text": f"第{len(prompts)}次", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", fake_claude)
    async with _client(team) as owner:
        posted = await _say(owner, team, "@pm 写导出的规格")
        await _until(lambda: any(row["body"] == "第1次" for row in _agent_replies(team, team.owner, posted["id"])))
        review = next(row for row in _agent_replies(team, team.owner, posted["id"]) if row["body"].startswith("【请批准】"))
        card_url = f"{team.channel}/spec-cards/{review['meta']['specCard']['id']}"
        assert (await owner.post(f"{card_url}/approve", json={})).status_code == 409   # 没写交接到哪
        sent_back = await owner.post(f"{card_url}/reject", json={"reason": "还要能导出 Excel"})
        assert sent_back.status_code == 200 and sent_back.json()["state"] == "rejected"
        await _until(lambda: len(prompts) == 2)
    assert "还要能导出 Excel" in prompts[1]
    thread = team.owner.get(f"{team.channel}/messages", params={"threadId": posted["id"]}).json()["messages"]
    assert any(row["body"].startswith("退回规格书「导出」第 1 版：还要能导出 Excel") for row in thread)


def test_channel_card_handoff_target_must_be_another_known_channel(team):
    team.owner.headers.update({"Origin": "http://testserver"})
    url = f"{team.base}/team-cards/channel/{team.channel_id}"
    assert team.owner.put(url, json={"card": {"handoffTo": team.channel_id}}).status_code == 422
    assert team.owner.put(url, json={"card": {"handoffTo": "ch_" + "0" * 32}}).status_code == 422
    other = _create(vars(team), "dev2").rsplit("/", 1)[1]
    saved = team.owner.put(url, json={"card": {"handoffTo": other}})
    assert saved.status_code == 200 and saved.json()["card"]["handoffTo"] == other


async def test_dev_asks_for_a_spec_change_the_owner_routes_it_and_the_next_version_lands_in_the_same_topic(
        team, monkeypatch):
    """开发在交接话题里提规格变更 → 所有者转给产品 → 产品改出第 2 版 → 批准后更新发在原交接话题里；
    再提一次 → 所有者不改，开发按现版继续。"""
    team.owner.headers.update({"Origin": "http://testserver"})
    dev_channel = _create(vars(team), "dev", people=[team.member.member_id])
    dev_channel_id = dev_channel.rsplit("/", 1)[1]
    _specialist(team, "pm", "product", team.channel)
    _specialist(team, "coder", "dev", dev_channel)
    assert team.owner.put(f"{team.base}/team-cards/channel/{team.channel_id}", json={"card": {
        "handoffTo": dev_channel_id}}).status_code == 200
    calls = {"pm": [], "coder": []}

    async def fake_claude(harness_id, prompt, *, team_mcp=None, **kwargs):
        server = json.load(open(team_mcp[0], encoding="utf-8"))["mcpServers"]["vortoone_team"]
        async with httpx.AsyncClient(headers=server["headers"]) as client:
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            listed = {tool["name"] for tool in (await client.post(server["url"], json=body)).json()["result"]["tools"]}
        if "draft_spec" in listed:
            calls["pm"].append((listed, prompt))
            acceptance = ["能导出 CSV"] + (["能导出 Excel"] if len(calls["pm"]) > 1 else [])
            drafted = await _call(server, "draft_spec", {"title": "导出", "goal": "导出表格", "scenarios": "月底对账",
                                                         "acceptance": acceptance})
            slug = drafted["content"][0]["text"].split("slug ")[1].split("）")[0]
            await _call(server, "submit_spec", {"slug": slug})
            return {"ok": True, "text": f"规格第{len(calls['pm'])}次", "harnessId": harness_id}
        calls["coder"].append((listed, prompt))
        if len(calls["coder"]) in (1, 2):
            asked = await _call(server, "request_spec_change", {
                "reason": "财务要 Excel @pm" if len(calls["coder"]) == 1 else "想换成 JSON", "proposal": "加一条"})
            assert asked["isError"] is False, asked
        return {"ok": True, "text": f"开发第{len(calls['coder'])}次", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", fake_claude)

    def review_cards(root_id):
        return [row for row in _agent_replies(team, team.owner, root_id) if row["body"].startswith("【请批准】")]

    async with _client(team) as owner:
        posted = await _say(owner, team, "@pm 写导出的规格")
        await _until(lambda: review_cards(posted["id"]))
        v1_url = f"{team.channel}/spec-cards/{review_cards(posted['id'])[0]['meta']['specCard']['id']}"
        approved = (await owner.post(f"{v1_url}/approve", json={})).json()
        topic = approved["handoffMessageId"]
        await _until(lambda: calls["coder"])
        assert "request_spec_change" in calls["coder"][0][0]                     # 交接话题里才有
        assert "request_spec_change" not in calls["pm"][0][0]                    # 别处没有

        def changes():
            thread = team.owner.get(f"{dev_channel}/messages", params={"threadId": topic}).json()["messages"]
            return [row for row in thread if row["body"].startswith("【规格变更请求】")]
        await _until(changes)
        first = changes()[0]
        assert first["meta"]["specCard"]["kind"] == "change" and "@owner" in first["body"]
        assert "＠pm" in first["body"]                                           # agent 写的 @ 叫不到人
        change_url = f"{dev_channel}/spec-changes/{first['meta']['specCard']['id']}"
        card = (await owner.get(change_url)).json()
        assert card["state"] == "pending" and card["canDecide"] is True and card["version"] == 1
        async with _client(team, team.member) as member:
            assert (await member.get(change_url)).json()["canDecide"] is False
            assert (await member.post(f"{change_url}/forward")).status_code == 403
        assert (await owner.get(f"{team.channel}/spec-changes/{card['id']}")).status_code == 404   # 转之前产品频道看不到
        forwarded = await owner.post(f"{change_url}/forward")
        assert forwarded.status_code == 200 and forwarded.json()["state"] == "forwarded", forwarded.text
        assert (await owner.post(f"{change_url}/forward")).status_code == 409
        await _until(lambda: len(review_cards(posted["id"])) == 2)
        assert "财务要 Excel" in calls["pm"][1][1]                                # 产品看到了开发的问题
        assert (await owner.get(f"{team.channel}/spec-changes/{card['id']}")).json()["state"] == "forwarded"

        v2_url = f"{team.channel}/spec-cards/{review_cards(posted['id'])[1]['meta']['specCard']['id']}"
        v2 = (await owner.post(f"{v2_url}/approve", json={})).json()
        assert v2["version"] == 2 and v2["handoffMessageId"] == topic            # 落在原交接话题，不另开
        await _until(lambda: len(calls["coder"]) == 2)
        assert "能导出 Excel" in calls["coder"][1][1]
        assert (await owner.get(change_url)).json()["state"] == "resolved"
        assert (await owner.get(v1_url)).json()["updatedToVersion"] == 2
        roots = [row for row in team.owner.get(f"{dev_channel}/messages").json()["messages"] if not row.get("threadId")
                 or row["threadId"] == row["id"]]
        assert len([row for row in roots if row["body"].startswith("【交接】")]) == 1

        await _until(lambda: len(changes()) == 2)
        second_url = f"{dev_channel}/spec-changes/{changes()[1]['meta']['specCard']['id']}"
        assert (await owner.post(f"{second_url}/decline", json={"note": ""})).status_code == 422
        declined = await owner.post(f"{second_url}/decline", json={"note": "先按 CSV 和 Excel 做"})
        assert declined.status_code == 200 and declined.json()["state"] == "declined"
        await _until(lambda: len(calls["coder"]) == 3)
    assert "先按 CSV 和 Excel 做" in calls["coder"][2][1]
    assert len(calls["pm"]) == 2                                                 # 不改就不叫产品
