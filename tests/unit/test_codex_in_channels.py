"""个人 Codex 进团队频道（ADR-038，主人 2026-12-10 定）。

只有所有者能叫；频道里不带私聊会话，在空的临时目录里只读运行；额度用完换同角色的席位。
走真实的派发、执行池和频道记录，只有 Codex 本身换成假的。
"""
import asyncio
import os

import pytest

from src.agents.external_workers import WorkerRun
from src.web import app_views
from src.workflow.members.registry import OWNER, Principal
from src.workflow.staff.agent_lifecycle import create_personal_codex
from tests.unit.test_channel_agents_answer import (  # noqa: F401 - pytest fixtures
    _agent_replies,
    _client,
    _say,
    _tasks,
    _until,
    home,
    team,
)
from tests.unit.test_delivery_cards import project  # noqa: F401 - pytest fixture
from tests.unit.test_seat_handover import _thread
from tests.unit.test_seats import _quotas, _seat


@pytest.fixture
def codex(team, monkeypatch):
    monkeypatch.setattr("src.agents.external_workers.personal_codex_status", lambda: "ready")
    owner = Principal(OWNER, app_views.owner_id(team.root))
    handle = create_personal_codex(team.root, owner, name="Codex", handle="codex-chat", project="")
    agent = app_views.member_agent_id(team.root, handle)
    runs = []

    async def run(prompt, cwd, *, write, system="", **kwargs):
        runs.append({"prompt": prompt, "cwd": cwd, "write": write, "system": system,
                     "listing": os.listdir(cwd), **kwargs})
        reply = runs_reply.pop(0) if runs_reply else WorkerRun("codex", final_text="Codex 在话题里答复", exit_code=0)
        return reply
    runs_reply: list = []
    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", run)
    return team, handle, agent, runs, runs_reply


def test_personal_codex_can_be_added_to_a_team_channel(codex):
    team, _handle, agent, _runs, _reply = codex
    row = next(row for row in team.owner.get(f"{team.base}/agents").json()["agents"] if row["id"] == agent)
    assert row["joinsTeamChannels"] is True and row["personalCodex"] is True
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent}).status_code == 204


async def test_the_owner_calls_codex_and_it_answers_in_the_topic_without_private_context(codex):
    team, handle, agent, runs, _reply = codex
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent}).status_code == 204
    async with _client(team) as owner:
        posted = await _say(owner, team, f"@{handle} 看一下这个方案")
        [task] = await _until(lambda: [t for t in _tasks(team) if t.status == "done"] or None)
        await _until(lambda: _agent_replies(team, team.owner, posted["id"]))
    [reply] = _agent_replies(team, team.owner, posted["id"])
    assert reply["body"] == "Codex 在话题里答复" and reply["author"]["id"] == agent
    [run] = runs
    # 空的临时目录、只读，不存会话也不接着私聊的会话；跑完目录就删了
    assert run["write"] is False and run["listing"] == [] and not os.path.exists(run["cwd"])
    assert "persist_session" not in run and "resume_session_id" not in run
    assert "看一下这个方案" in run["prompt"] and "所有人都看得到" in run["system"]
    dispatch = task.collaboration["dispatch"]
    assert not {"personal_codex_owner", "codex_session", "codex_attachments", "initiator"} & set(dispatch)


async def test_a_member_cannot_call_personal_codex_in_a_channel(codex):
    team, handle, agent, runs, _reply = codex
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent}).status_code == 204
    async with _client(team, team.member) as member:
        posted = await _say(member, team, f"@{handle} 帮我查一下")
        await asyncio.sleep(0.3)
    assert runs == [] and not _tasks(team)
    [refused] = _agent_replies(team, team.owner, posted["id"])
    assert "只有所有者能叫它" in refused["body"], refused["body"]


def test_codex_channel_work_is_refused_for_members_and_private_sessions(codex):
    from src.workflow.staff.service import channel_mention_task_id
    team, handle, _agent, _runs, _reply = codex
    args = {"member": handle, "prompt": "x", "delivery": "notify", "acceptance": []}
    where = {"id": team.channel_id, "thread": "t", "message": "m"}
    owner_id = app_views.owner_id(team.root)
    member_id = team.member.member_id
    for extra in ({"channel_mention_by": member_id, "initiator": member_id},
                  {"channel_mention_by": owner_id, "codex_session": "s"},
                  {"channel_mention_by": owner_id, "codex_attachment_ids": ["a"]}):
        with pytest.raises(ValueError, match="私聊或团队频道"):
            team.service.assign(app_views.main_chat_key(team.root), args, channel=where,
                                task_id=channel_mention_task_id(team.channel_id, "m", handle), **extra)
    assert not _tasks(team)


async def test_queued_codex_channel_work_is_rechecked_before_it_runs(codex):
    from src.workflow.staff.initiators import MemberAccessChanged, require_personal_codex_dispatch
    team, handle, agent, runs, _reply = codex
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent}).status_code == 204
    async with _client(team) as owner:
        await _say(owner, team, f"@{handle} 开始")
        [task] = await _until(lambda: [t for t in _tasks(team) if t.status == "done"] or None)
    member, role = team.service.assignment({"member": handle, "prompt": "x"})
    assert require_personal_codex_dispatch(team.root, task, member, role) is None     # 频道里不用私聊会话
    task.collaboration["dispatch"]["initiator"] = {"kind": "member", "id": team.member.member_id}
    with pytest.raises(MemberAccessChanged):
        require_personal_codex_dispatch(team.root, task, member, role)


async def test_when_codex_runs_out_of_quota_another_seat_of_the_role_takes_over(codex, monkeypatch):
    team, handle, agent, runs, replies = codex
    _seat(team, handle, "dev", harness=None)
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent}).status_code == 204
    _seat(team, "dev-claude", "dev", "claude-code")
    _quotas(team, **{"claude-code": (50, 5)})
    replies.append(WorkerRun("codex", error="Codex 的 ChatGPT 用量已达限制", rate_limited=True, exit_code=1))

    async def harness(harness_id, prompt, **kwargs):
        return {"ok": True, "text": "Claude 接手做完了", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)
    async with _client(team) as owner:
        posted = await _say(owner, team, f"@{handle} 开始")
        await _until(lambda: any("Claude 接手做完了" in body for body in _thread(team, posted["id"])) or None)
    bodies = _thread(team, posted["id"])
    assert len(runs) == 1
    assert any("Codex 的额度用完了，dev-claude 接手接着做" in body for body in bodies), bodies


async def test_codex_bound_to_a_project_delivers_in_a_topic_and_the_framework_runs_the_tests(team, project,
                                                                                             monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    from tests.unit.test_delivery_cards import git
    # 个人 Codex 的宿主侧 Git 会去掉所有 GIT_* 环境变量，提交人从全局配置读；CI 机器上没有，给一个临时的
    profile = project.parent / "git-home"
    profile.mkdir()
    (profile / ".gitconfig").write_text("[user]\n\tname = fixture\n\temail = fixture@example.invalid\n")
    monkeypatch.setenv("HOME", str(profile))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(profile))
    monkeypatch.setattr("src.agents.external_workers.personal_codex_status", lambda: "ready")
    team.owner.headers.update({"Origin": "http://testserver"})
    owner = Principal(OWNER, app_views.owner_id(team.root))
    handle = create_personal_codex(team.root, owner, name="Codex", handle="codex-dev", project="Example")
    agent = app_views.member_agent_id(team.root, handle)
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent}).status_code == 204
    calls = []

    async def developer(engine, model, prompt, *, workdir, **kwargs):
        calls.append({"engine": engine, **kwargs})
        path = Path(workdir)
        (path / "app.txt").write_text(path.joinpath("app.txt").read_text() + "codex\n")
        return SimpleNamespace(text="改好了", networked=False, error="")
    monkeypatch.setattr("src.agents.team_engines.run_developer", developer)
    tests_run = []
    monkeypatch.setattr("src.agents.team_delivery._verify_command", lambda repo_root, files: ["pytest", "-q"])
    monkeypatch.setattr("src.agents.team_delivery._verify", lambda repo_root, path, cmd, run_tests=None:
                        tests_run.append(cmd) or {"ok": True, "cmd": "pytest -q", "output": "1 passed"})

    def deliveries(root_id):
        return [row for row in _agent_replies(team, team.owner, root_id) if (row.get("meta") or {}).get("specCard")]

    async with _client(team) as client:
        posted = await _say(client, team, f"@{handle} 在 app.txt 末尾加一行")
        try:
            await _until(lambda: deliveries(posted["id"]), timeout=30)
        except AssertionError:
            raise AssertionError([(t.status, t.error, (t.result or "")[:300]) for t in _tasks(team)]) from None
        [card_row] = deliveries(posted["id"])
        card = (await client.get(f"{team.channel}/delivery-cards/{card_row['meta']['specCard']['id']}")).json()
    [call] = calls
    assert call["engine"] == "codex" and call.get("personal_codex") is True and call.get("codex_session") is None
    assert tests_run == [["pytest", "-q"]]                   # 频道话题里个人 Codex 的交付也由框架跑测试
    assert card["verified"] is True and card["files"] == ["app.txt"]
    assert git(project, "show", f"{card['branch']}:app.txt") == "original\ncodex"
    assert (project / "app.txt").read_text() == "original\n"


async def test_codex_as_a_developer_is_told_it_may_read_files_with_read_only_commands(tmp_path, monkeypatch):
    """Codex 只能用命令看代码；只给它「不运行任何命令」它就只能盲改（2026-12-10 实测交回「没有改动」）。"""
    from src.agents import team_engines
    seen = {}

    async def run(prompt, cwd, *, write, system="", **kwargs):
        seen.update(system=system, write=write)
        return WorkerRun("codex", final_text="改好了", exit_code=0)
    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", run)
    await team_engines.run_cli_developer("codex", "", "改一下", timeout=60, child_id="task-x", workdir=str(tmp_path),
                                         personal_codex=True)
    assert seen["write"] is True
    assert "只读命令" in seen["system"] and "不运行任何命令" not in seen["system"]
    assert "不联网" in seen["system"] and "不运行测试" in seen["system"]
