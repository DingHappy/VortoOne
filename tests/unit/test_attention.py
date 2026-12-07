"""「等你处理」清单：决策队列，同一作业只看最新一次运行，按紧急程度排序（Codex 动作随 ADR-035 删除）。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.workflow.tasks.attention import attention_items
from src.workflow.tasks.decisions import build_decision_queue


@pytest.fixture(autouse=True)
def registry(tmp_path, monkeypatch):
    path = tmp_path / "resident_projects.json"
    path.write_text(json.dumps({"projects": [{"name": "VortoOne", "repo_root": "/srv/VortoCode", "port": 8082}]}))
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(path))


def _run(run_id, status, updated, command="python -m src.scheduling.relay_duty", kind="cron", job=""):
    return SimpleNamespace(id=run_id, status=status, kind=kind, command=command, error="x", output="",
                           updated=updated, created=updated, sandbox={"cron_job": job} if job else {})


def test_a_later_success_resolves_earlier_failures_of_the_same_job():
    runs = [_run("r1", "failed", "2026-10-12T02:00"), _run("r2", "failed", "2026-10-13T02:00"),
            _run("r3", "done", "2026-10-15T02:00"),
            _run("t1", "failed", "2026-10-14T10:00", command="pytest -q", kind="terminal")]
    assert [item["id"] for item in build_decision_queue(runs=runs)] == ["run:t1"]   # 巡检已恢复，测试仍红
    runs.append(_run("r4", "failed", "2026-10-16T02:00"))
    assert {item["id"] for item in build_decision_queue(runs=runs)} == {"run:t1", "run:r4"}


def test_a_fixed_command_path_still_resolves_the_same_job():
    """真机 2026-10-18：修模块路径改掉了 command，按 command 分组会让修好前的失败一直挂着。"""
    runs = [_run("r1", "failed", "2026-10-14T02:00", command="python -m src.gateway.relay_duty", job="relay_duty"),
            _run("r2", "done", "2026-10-15T02:00", command="python -m src.scheduling.relay_duty", job="relay_duty")]
    assert build_decision_queue(runs=runs) == []


def test_a_broken_ledger_does_not_hide_the_others(tmp_path, monkeypatch):
    from src.workflow.workbench.goals import GoalLedger
    from src.workflow.workbench.runs import CommandRun, RunLedger
    root = str(tmp_path)
    run = CommandRun.new("pytest -q", "terminal")
    run.status = "failed"
    RunLedger(root).save(run)

    def broken(self):
        raise OSError("goal ledger damaged")
    monkeypatch.setattr(GoalLedger, "list", broken)
    assert [item["title"] for item in attention_items(root)] == ["测试或命令运行失败"]


def test_retired_codex_actions_are_not_waiting(tmp_path):
    """Codex 监管已按 ADR-035 退役：磁盘上留着的旧动作文件不再进「等你处理」。"""
    path = tmp_path / ".vortoone" / "codex" / "actions.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{"id": "cdx-1", "status": "proposed", "kind": "message", "text": "x"}]))
    assert attention_items(str(tmp_path)) == []
