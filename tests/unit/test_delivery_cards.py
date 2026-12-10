"""话题里的交付卡（ADR-038 第 3 步第三部分）：开发 agent 在一次性副本里改、框架跑测试落分支，交付卡发进话题；
同一话题的下一轮接着这个分支改；只有所有者能推送并开 PR。"""
import json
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
        pushed = await owner.post(f"{second_url}/publish")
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
