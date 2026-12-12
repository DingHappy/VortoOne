"""话题里的交付卡（ADR-038 第 3 步第三部分）：开发 agent 在一次性副本里改、框架跑测试落分支，交付卡发进话题；
同一话题的下一轮接着这个分支改；只有所有者能推送并开 PR。"""
import json

import httpx
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents.principal import OWNER, Principal
from src.web import app_views
from src.workflow.staff.agent_lifecycle import create_harness_specialist
from tests.unit.test_channel_agents_answer import (  # noqa: F401 - pytest fixtures
    _agent_replies,
    _client,
    _say,
    _until,
    home,
    team,
)


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def test_separate_work_in_one_topic_keeps_its_branch_checkpoint_and_verdict(tmp_path, monkeypatch):
    from src.agents import checkpoints
    from src.agents.team_tools import TeamGrant
    from src.web import app_verdicts
    from src.workflow.members.delivery_cards import DeliveryCards

    store = DeliveryCards(tmp_path)
    monkeypatch.setattr(app_verdicts, "_deliveries", lambda _: store)

    def submit(task, branch, *, previous=None, number=1, project="demo"):
        card = store.record(task=task, round_number=number, channel="one", thread="topic", staff="dev", agent="a",
                            project=project, delivery={"branch": branch, "head": branch * 40, "continues": previous})
        store.attach(card["id"], f"message-{branch}")
        return store.get(card["id"])

    def report(card):
        return store.report(delivery=card, spec="spec", staff="qa", agent="q", items=[{"pass": True}], summary="ok")

    a = submit("work-a", "a")
    a_report = report(a)
    assert store.attach_verdict(a_report["id"], "first-verdict")
    report(a)
    grant = TeamGrant(str(tmp_path), "one", "topic", "qa", "q", "task-check")
    assert app_verdicts._target(grant)["id"] == a["id"]
    current = {"id": "spec-a"}
    monkeypatch.setattr(app_verdicts, "_specs", lambda _: SimpleNamespace(by_handoff=lambda *_: current))
    assert app_verdicts._review_spec(grant)["id"] == "spec-a"
    current["id"] = "spec-b"
    assert app_verdicts.report_verdict(grant, [], "")["isError"]
    assert store.verdict(a_report["id"])["state"] == "pending"
    b = submit("work-b", "b")
    b_report = report(b)
    assert store.latest("one", "topic") is None
    assert store.for_message("one", "topic", "message-b") == b["id"]
    assert store.for_message("other", "topic", "message-b") is None
    assert store.latest("one", "topic", card_id=b["id"], project="other") is None
    assert app_verdicts._target(grant)["id"] == a["id"]
    assert store.get(a["id"])["state"] == "open" and store.verdict(a_report["id"])["state"] == "pending"
    c = store.record(task="work-c", round_number=1, channel="one", thread="topic", staff="dev", agent="a",
                     project="demo", delivery={"branch": "c", "head": "c" * 40, "continues": "a"})
    assert app_verdicts._target(grant)["id"] == a["id"]
    assert store.verdict(a_report["id"])["state"] == "pending"
    store.attach(c["id"], "message-c")
    assert app_verdicts._target(grant) is None
    assert store.get(a["id"])["state"] == "superseded" and store.verdict(a_report["id"])["state"] == "superseded"
    with pytest.raises(ValueError):
        report(a)
    assert store.get(b["id"])["state"] == "open" and store.verdict(b_report["id"])["state"] == "pending"
    assert store.latest("one", "topic", card_id=c["id"])["branch"] == "c"
    d = submit("work-d", "d", number=2)
    late = submit("work-d", "e", number=1)
    assert late["state"] == "superseded" and store.get(d["id"])["state"] == "open"
    root = str(tmp_path)
    key_a = checkpoints.work_key("one", "demo", "request-a")
    key_b = checkpoints.work_key("one", "demo", "request-b")
    checkpoints.save(root, key_a, "partial A")
    checkpoints.save(root, key_b, "partial B")
    checkpoints.clear(root, key_b)
    assert checkpoints.load(root, key_a) == "partial A"
    assert checkpoints.load(root, checkpoints.work_key("one", "other", "request-a")) == ""
    assert checkpoints.load(root, checkpoints.work_key("one", "demo", "request-a", "v2")) == ""


@pytest.fixture
def project(tmp_path, monkeypatch):
    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "app.txt").write_text("original\n")
    (repo / ".gitignore").write_text(".vortoone/\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=f", "-c", "user.email=f@example.invalid", "commit", "-qm", "fixture")
    config = tmp_path / "projects.json"
    config.write_text(json.dumps({"projects": [{"name": "Example", "repo_root": str(repo), "port": 8099}]}))
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(config))
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "fixture")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "fixture@example.invalid")
    return repo


def _developer(team, handle):
    owner = Principal(OWNER, app_views.owner_id(team.root))
    create_harness_specialist(team.root, owner, harness_id="claude-code", name=handle, handle=handle,
                              instructions="dev", project="Example")
    agent_id = app_views.member_agent_id(team.root, handle)
    answer = team.owner.post(f"{team.channel}/members", json={"agentId": agent_id})
    assert answer.status_code == 204, answer.text
    return agent_id


def _bare_origin(tmp_path, repo):
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    return origin


async def test_dev_delivers_in_a_topic_continues_there_and_only_the_owner_pushes(team, project, tmp_path,
                                                                                 monkeypatch):
    team.owner.headers.update({"Origin": "http://testserver"})
    _developer(team, "coder")
    origin = _bare_origin(tmp_path, project)
    prompts = []

    async def developer(engine, model, prompt, *, workdir, **kwargs):
        path = Path(workdir)
        prompts.append(prompt)
        (path / "app.txt").write_text(path.joinpath("app.txt").read_text() + f"round {len(prompts)}\n")
        return SimpleNamespace(text=f"改好了第{len(prompts)}轮", networked=False, error="")
    monkeypatch.setattr("src.agents.team_engines.run_developer", developer)

    def outcome(path, cmd):                                          # 框架跑的测试（这里注入结果）
        return {"ok": True, "cmd": "pytest -q", "output": "3 passed in 0.1s"}
    monkeypatch.setattr("src.agents.team_delivery._verify_command", lambda repo_root, files: ["pytest", "-q"])
    monkeypatch.setattr("src.agents.team_delivery._verify", lambda repo_root, path, cmd, run_tests=None:
                        outcome(path, cmd))
    monkeypatch.setattr("src.agents.harness_review._open_pull_request",
                        lambda repo_root, branch, base: ("https://example.invalid/pr/1", "已开 PR"))

    def deliveries(root_id):
        return [row for row in _agent_replies(team, team.owner, root_id) if (row.get("meta") or {}).get("specCard")]

    async with _client(team) as owner:
        posted = await _say(owner, team, "@coder 在 app.txt 末尾加一行")
        await _until(lambda: deliveries(posted["id"]))
        first = deliveries(posted["id"])[0]
        assert first["meta"]["specCard"]["kind"] == "delivery" and "【交付】" in first["body"]
        first_url = f"{team.channel}/delivery-cards/{first['meta']['specCard']['id']}"
        card = (await owner.get(first_url)).json()
        assert card["state"] == "open" and card["canPublish"] is True and card["verified"] is True
        assert card["files"] == ["app.txt"] and card["verifyCommand"] == "pytest -q"
        assert card["project"] == "Example" and card["branch"].startswith("vorto/team-")
        # 成员看得到，不能推，也叫不动这个 agent
        async with _client(team, team.member) as member:
            seen = (await member.get(first_url)).json()
            assert seen["canPublish"] is False
            assert (await member.post(f"{first_url}/publish")).status_code == 403

        # 同一话题里再叫一次：接着上一轮的分支改，旧卡作废
        await _say(owner, team, "@coder 再加一行", threadId=posted["id"])
        await _until(lambda: len(deliveries(posted["id"])) == 2)
        assert "上一件交回的改动" in prompts[1]
        second = deliveries(posted["id"])[1]
        second_url = f"{team.channel}/delivery-cards/{second['meta']['specCard']['id']}"
        latest = (await owner.get(second_url)).json()
        assert git(project, "show", f"{latest['branch']}:app.txt") == "original\nround 1\nround 2"
        assert (await owner.get(first_url)).json()["state"] == "superseded"
        assert (await owner.post(f"{first_url}/publish")).status_code == 409

        # 分支在测试之后被动过：不推
        git(project, "branch", "-f", latest["branch"], "main")
        moved = await owner.post(f"{second_url}/publish")
        assert moved.status_code == 409 and "又变了" in moved.text
        git(project, "branch", "-f", latest["branch"], latest["head"])
        params = {"deliveryBranch": latest["branch"]}
        preview_url = f"{team.base}/projects/Example/branches"
        async with _client(team, team.member) as member:
            assert (await member.get(preview_url, params=params)).status_code == 403
        preview = await owner.get(preview_url, params=params)
        assert preview.status_code == 200, preview.text
        plan = preview.json()
        assert plan["mode"] == "pull_request" and plan["head"] == latest["head"]
        assert str(origin) not in preview.text
        stale = await owner.post(f"{second_url}/publish", json={"confirmation": "0" * 64})
        assert stale.status_code == 409
        assert (await owner.get(second_url)).json()["canPublish"]
        pushed = await owner.post(f"{second_url}/publish", json={"confirmation": plan["confirmation"]})
        assert pushed.status_code == 200, pushed.text
        assert pushed.json()["state"] == "published" and pushed.json()["prUrl"] == "https://example.invalid/pr/1"
        assert (await owner.post(f"{second_url}/publish")).status_code == 409
    assert git(origin, "rev-parse", latest["branch"]) == latest["head"]
    thread = team.owner.get(f"{team.channel}/messages", params={"threadId": posted["id"]}).json()["messages"]
    assert any(row["body"].startswith("已推送") and "example.invalid/pr/1" in row["body"] for row in thread)
    assert (project / "app.txt").read_text() == "original\n"                 # 项目工作区没被碰
    assert git(project, "branch", "--show-current") == "main"


async def test_a_member_cannot_call_a_code_writing_agent_in_a_channel(team, project, monkeypatch):
    team.owner.headers.update({"Origin": "http://testserver"})
    _developer(team, "coder")
    calls = []

    async def developer(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(text="", networked=False, error="")
    monkeypatch.setattr("src.agents.team_engines.run_developer", developer)
    async with _client(team, team.member) as member:
        posted = await _say(member, team, "@coder 改一下")
        await _until(lambda: _agent_replies(team, team.owner, posted["id"]))
    [reply] = _agent_replies(team, team.owner, posted["id"])
    assert "只有所有者能叫" in reply["body"] and not calls


async def test_spec_to_delivery_to_verdict_to_acceptance(team, project, monkeypatch):
    """规格书 → 批准交接 → 开发交付（框架测试）→ 框架请测试 → 逐条结论（不过）→ 所有者退回 → 开发接着改 →
    测试再判（通过）→ 所有者验收 → 规格书原话题收到「已交付」。"""
    from tests.unit.test_specs import _call, _specialist
    from tests.unit.test_team_channels import _create
    from src.memory import team_memory
    team_memory.share(team.root, "product", "优先支持小团队", "owner")
    team.owner.headers.update({"Origin": "http://testserver"})
    dev_channel = _create(vars(team), "dev")
    dev_channel_id = dev_channel.rsplit("/", 1)[1]
    _specialist(team, "pm", "product", team.channel)
    _specialist(team, "tester", "qa", dev_channel)
    owner = Principal(OWNER, app_views.owner_id(team.root))
    create_harness_specialist(team.root, owner, harness_id="claude-code", name="coder", handle="coder",
                              instructions="dev", project="Example")
    coder_id = app_views.member_agent_id(team.root, "coder")
    assert team.owner.put(f"{team.base}/team-cards/agent/{coder_id}", json={"card": {
        "role": "dev", "duties": "dev", "handoff": [], "decisions": ""}}).status_code == 200
    assert team.owner.post(f"{dev_channel}/members", json={"agentId": coder_id}).status_code == 204
    assert team.owner.put(f"{team.base}/team-cards/channel/{team.channel_id}", json={"card": {
        "handoffTo": dev_channel_id}}).status_code == 200
    monkeypatch.setattr("src.agents.team_delivery._verify_command", lambda repo_root, files: ["pytest", "-q"])
    monkeypatch.setattr("src.agents.team_delivery._verify", lambda repo_root, path, cmd, run_tests=None:
                        {"ok": True, "cmd": "pytest -q", "output": "2 passed in 0.1s"})
    calls = {"pm": 0, "coder": [], "tester": []}

    async def developer(engine, model, prompt, *, workdir, **kwargs):
        calls["coder"].append(prompt)
        path = Path(workdir)
        (path / "app.txt").write_text(path.joinpath("app.txt").read_text() + f"round {len(calls['coder'])}\n")
        return SimpleNamespace(text="改好了", networked=False, error="")

    async def harness(harness_id, prompt, *, team_mcp=None, **kwargs):
        server = json.load(open(team_mcp[0], encoding="utf-8"))["mcpServers"]["vortoone_team"]
        async with httpx.AsyncClient(headers=server["headers"]) as client:
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            listed = {tool["name"] for tool in (await client.post(server["url"], json=body)).json()["result"]["tools"]}
        if "draft_spec" in listed:
            calls["pm"] += 1
            drafted = await _call(server, "draft_spec", {"title": "导出", "goal": "导出表格", "scenarios": "对账",
                                                         "acceptance": ["能导出 CSV", "表头是中文"]})
            slug = drafted["content"][0]["text"].split("slug ")[1].split("）")[0]
            await _call(server, "submit_spec", {"slug": slug})
            return {"ok": True, "text": "规格写好了", "harnessId": harness_id}
        read = await _call(server, "read_delivery", {})
        assert read["isError"] is False and "app.txt" in read["content"][0]["text"], read
        assert "pytest -q" in read["content"][0]["text"]
        first = not calls["tester"]
        calls["tester"].append((listed, prompt))
        bad = await _call(server, "report_verdict", {"items": [{"index": 1, "pass": True}]})
        assert bad["isError"] is True                                         # 每条都要有
        verdict = await _call(server, "report_verdict", {"items": [
            {"index": 1, "pass": True, "note": "有导出按钮"},
            {"index": 2, "pass": not first, "note": "表头还是英文 @coder" if first else "表头已是中文"}]})
        assert verdict["isError"] is False, verdict
        return {"ok": True, "text": "查完了", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.team_engines.run_developer", developer)
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)

    def cards(kind, channel=dev_channel):
        rows = team.owner.get(f"{channel}/messages").json()["messages"]
        out = []
        for root_row in rows:
            thread = team.owner.get(f"{channel}/messages", params={"threadId": root_row["id"]}).json()["messages"]
            out += [row for row in thread if ((row.get("meta") or {}).get("specCard") or {}).get("kind") == kind]
        return out

    async with _client(team) as client:
        posted = await _say(client, team, "@pm 写导出的规格")
        await _until(lambda: [row for row in _agent_replies(team, team.owner, posted["id"])
                              if row["body"].startswith("【请批准】")])
        review = next(row for row in _agent_replies(team, team.owner, posted["id"]) if row["body"].startswith("【请批准】"))
        spec_url = f"{team.channel}/spec-cards/{review['meta']['specCard']['id']}"
        assert (await client.post(f"{spec_url}/approve", json={})).status_code == 200
        await _until(lambda: len(cards("verdict")) == 1, timeout=20)
        [listed, prompt] = calls["tester"][0]
        for received in (calls["coder"][0], prompt):
            assert received.count("优先支持小团队") == 1
            assert "approvedHandoff" in received and "能导出 CSV" in received
        assert "report_verdict" in listed and "draft_spec" not in listed
        first = cards("verdict")[0]
        assert "通过 1/2 条" in first["body"] and "＠coder" in first["body"]
        verdict_url = f"{dev_channel}/verdicts/{first['meta']['specCard']['id']}"
        shown = (await client.get(verdict_url)).json()
        assert shown["passed"] is False and shown["verified"] is True and shown["canAccept"] is False
        assert [item["criterion"] for item in shown["items"]] == ["能导出 CSV", "表头是中文"]
        assert (await client.post(f"{verdict_url}/accept")).status_code == 409           # 没全过不能验收
        sent = await client.post(f"{verdict_url}/send-back", json={"note": "表头按设计稿"})
        assert sent.status_code == 200 and sent.json()["state"] == "sent_back", sent.text
        await _until(lambda: len(cards("verdict")) == 2, timeout=20)
        assert "表头还是英文" in calls["coder"][1] and "上一件交回的改动" in calls["coder"][1]
        assert (await client.get(verdict_url)).json()["stale"] is True                 # 旧结论过时
        second_url = f"{dev_channel}/verdicts/{cards('verdict')[1]['meta']['specCard']['id']}"
        good = (await client.get(second_url)).json()
        assert good["passed"] is True and good["canAccept"] is True
        from src.workflow.members.spec_cards import SpecCards
        with monkeypatch.context() as changed:
            changed.setattr(SpecCards, "by_handoff", lambda *_: {"id": "updated-spec"})
            stale = (await client.get(second_url)).json()
            assert stale["stale"] and not stale["canAccept"] and not stale["canSendBack"]
            assert (await client.post(f"{second_url}/accept")).status_code == 409
        accepted = await client.post(f"{second_url}/accept")
        assert accepted.status_code == 200 and accepted.json()["state"] == "accepted", accepted.text
        assert (await client.post(f"{second_url}/accept")).status_code == 409
    source = team.owner.get(f"{team.channel}/messages", params={"threadId": posted["id"]}).json()["messages"]
    assert any(row["body"].startswith("【已交付】规格书「导出」第 1 版已交付") for row in source)
    assert len(calls["tester"]) == 2 and len(calls["coder"]) == 2
