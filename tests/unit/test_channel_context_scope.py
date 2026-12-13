"""Work identity, project binding and prior deliveries are independent of native threads."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents import channel_project_context
from src.workflow.board.store import Board
from src.workflow.members.team_cards import team_block
from src.workflow.staff.channel_context import active_work_scope
from tests.unit.test_channel_delivery_work import _client, _deliver, alex, home, project, team  # noqa: F401
from tests.unit.test_delivery_cards import git


def test_only_current_intake_can_supply_a_scope(tmp_path, monkeypatch):
    work = {"issueId": "one", "state": "in_progress"}
    current = []
    monkeypatch.setattr(Board, "read_intake", lambda self, task, channel: current.append((task, channel)) or work)
    where = {"id": "c", "thread": "t", "message": "first"}
    dispatch = {"member": "alex", "channel_mention_by": "owner", "channel_expectation": "result", "channel": where}
    task = SimpleNamespace(id="task", collaboration={"dispatch": dispatch})
    binding = {"name": "app", "repo_root": str(tmp_path), "instance_id": "prior"}

    def key():
        return active_work_scope(tmp_path, task, binding)

    first = key()
    assert first and current == [("task", "c")]
    task.id, where["message"] = "task2", "second"
    assert key() == first and current[-1] == ("task2", "c")
    for record, field in [(binding, "instance_id"), (binding, "repo_root"), (where, "id"), (where, "thread"),
                          (dispatch, "member"), (dispatch, "channel_mention_by"), (work, "issueId")]:
        original = record[field]
        record[field] = "changed"
        assert key() and key() != first
        record[field] = original
    for state in ["done", "in_review", "cancelled"]:
        work["state"] = state
        assert key() is None
    work["state"] = "in_progress"
    dispatch["channel_expectation"] = "answer"
    assert key() is None
    dispatch["channel_expectation"] = "result"
    dispatch["channel_mention_agent"] = "another"
    assert key() is None


def test_compact_team_brief_preserves_responsibility_and_limits():
    fields = dict(channel_name="产品", channel_card={"focus": "登录", "allowed": "本地验证"},
                  me={"name": "Alex", "kind": "agent", "card": {
                      "role": "dev", "duties": "维护接口", "handoff": ["qa"], "decisions": "发布找所有者"}},
                  others=[{"name": "Lee", "kind": "agent", "handle": "qa", "card": {"role": "qa"}}],
                  reports_to="项目负责人", lead={"name": "Alexis"})
    brief = team_block(**fields, compact=True)
    assert len(brief) < len(team_block(**fields))
    assert all(text in brief for text in ["分工不授权", "不能代批", "本地验证", "维护接口", "发布找所有者",
                                          "你做完交给测试", "Lee", "项目负责人", "Alexis"])


@pytest.mark.skipif(os.name != "posix", reason="Project context requires POSIX file access")
async def test_new_task_in_same_work_reuses_imports_but_not_target_or_other_work(team, project, alex, monkeypatch):
    (project / "flags.py").write_text("mobile = False\ntablet = False\n")
    (project / "client.py").write_text("from flags import mobile, tablet\n")
    git(project, "add", "flags.py", "client.py")
    git(project, "commit", "-qm", "fixture")
    inputs = []
    snapshots = []

    async def writer(engine, model, prompt, *, workdir, **kwargs):
        assert kwargs.get("channel_session") and not kwargs.get("codex_session")
        path = Path(workdir, "flags.py")
        inputs.append(prompt)
        snapshots.append(channel_project_context.cache_info())
        path.write_text(path.read_text().replace("False", "True", 1))
        return SimpleNamespace(text="已修改", networked=False, error="")

    monkeypatch.setattr("src.agents.team_engines.run_developer", writer)
    start = channel_project_context.cache_info()
    async with _client(team) as owner:
        first, _, _ = await _deliver(owner, team, "请修改 flags.py，开启 mobile")
        _, second, _ = await _deliver(owner, team, "请继续修改 flags.py，开启 tablet", thread=first["id"])
        await _deliver(owner, team, "请修改 flags.py，另一个工作")
    assert snapshots[0].misses == start.misses + 1
    assert snapshots[1].hits == snapshots[0].hits + 1
    assert snapshots[2].misses == snapshots[1].misses + 1
    assert all('"client.py",1,"mobile,tablet"' in text for text in inputs)
    assert '"fullText":"mobile = True\\ntablet = False\\n"' in inputs[1]
    assert '"fullText":"mobile = False\\ntablet = False\\n"' in inputs[2]
    assert "fullText" not in second.prompt
