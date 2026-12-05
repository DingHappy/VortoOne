"""「等你处理」清单：决策队列 + Codex 动作，同一作业只看最新一次运行，按紧急程度排序。"""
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


def _codex_actions(tmp_path, items):
    path = tmp_path / ".vortoone" / "codex" / "actions.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, ensure_ascii=False))


def test_codex_drafts_waiting_for_approval_are_on_the_list(tmp_path):
    """真机 2026-10-29 晚报：唯一等批的 Codex 话不在「等你处理」里，报成了「没有等你处理的事」。"""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    fresh, old = now.isoformat(), (now - timedelta(days=2)).isoformat()
    _codex_actions(tmp_path, [
        {"id": "cdx-1", "status": "proposed", "kind": "message", "text": "实现 div", "thread_name": "",
         "thread_cwd": "/work/codex-p1", "updated_at": fresh},
        {"id": "cdx-2", "status": "unknown", "kind": "message", "text": "x", "thread_name": "改文档", "updated_at": fresh},
        {"id": "cdx-3", "status": "unknown", "kind": "message", "text": "x", "updated_at": old},
        {"id": "cdx-4", "status": "sent", "kind": "message", "text": "x", "updated_at": fresh},
        {"id": "cdx-5", "status": "proposed", "kind": "interrupt", "thread_name": "跑测试", "updated_at": old},
    ])
    items = attention_items(str(tmp_path))
    assert [item["target_id"] for item in items] == ["cdx-2", "cdx-1", "cdx-5"]    # 结果不明的最急；过时一天的不明不挂
    assert items[1]["title"] == "等你批准给 Codex 发话 · codex-p1「未命名」" and items[1]["detail"] == "实现 div"
    assert items[2]["title"].startswith("等你批准叫停 Codex")


def test_attention_merges_codex_with_the_decision_queue_most_urgent_first(tmp_path):
    from datetime import datetime, timezone
    from src.workflow.workbench.runs import CommandRun, RunLedger
    root = str(tmp_path)
    _codex_actions(tmp_path, [{"id": "cdx-1", "status": "proposed", "kind": "message", "text": "补测试",
                               "thread_name": "登录", "updated_at": datetime.now(timezone.utc).isoformat()}])
    run = CommandRun.new("pytest -q", "terminal")
    run.status = "failed"
    RunLedger(root).save(run)
    titles = [item["title"] for item in attention_items(root)]
    assert titles[0] == "测试或命令运行失败" and titles[-1].startswith("等你批准给 Codex 发话")   # medium 排在 high 之后


def test_a_broken_ledger_does_not_hide_the_others(tmp_path):
    from datetime import datetime, timezone
    root = str(tmp_path)
    _codex_actions(tmp_path, [{"id": "cdx-1", "status": "proposed", "kind": "message", "text": "x",
                               "updated_at": datetime.now(timezone.utc).isoformat()}])
    runs_dir = tmp_path / ".vortoone" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "run-broken.json").write_text("{not json")
    assert [item["kind"] for item in attention_items(root)] == ["codex"]
