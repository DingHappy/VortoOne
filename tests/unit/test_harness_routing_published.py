"""mark_branch_published：交付分支推送后把对应运行记录标为 published 并记下 PR 链接。"""
from __future__ import annotations

from src.agents.harness_routing import (
    create_pipeline_run,
    list_pipeline_runs,
    mark_branch_published,
    update_pipeline_run,
)

PR_URL = "https://example.com/org/repo/pull/42"


def _make_run(root: str, project: str, branch: str) -> str:
    record = create_pipeline_run(
        root,
        project=project,
        task="t",
        focus="f",
        builder_harness_id="codex",
        reviewer_harness_id="claude-code",
    )
    update_pipeline_run(root, record["id"], branch=branch, stage="done")
    return record["id"]


def _by_id(root: str) -> dict:
    return {r["id"]: r for r in list_pipeline_runs(root, limit=50)}


def test_marks_matching_project_and_branch_published(tmp_path):
    root = str(tmp_path)
    run_id = _make_run(root, "proj-a", "feat/x")

    mark_branch_published(root, "proj-a", "feat/x", PR_URL)

    run = _by_id(root)[run_id]
    assert run["stage"] == "published"
    assert run["prUrl"] == PR_URL


def test_leaves_other_project_or_branch_untouched(tmp_path):
    root = str(tmp_path)
    target = _make_run(root, "proj-a", "feat/x")
    other_branch = _make_run(root, "proj-a", "feat/y")
    other_project = _make_run(root, "proj-b", "feat/x")
    before = _by_id(root)

    mark_branch_published(root, "proj-a", "feat/x", PR_URL)

    after = _by_id(root)
    assert after[target]["stage"] == "published"
    for run_id in (other_branch, other_project):
        assert after[run_id] == before[run_id]
        assert after[run_id]["stage"] == "done"
        assert "prUrl" not in after[run_id]


def test_empty_workspace_root_or_branch_is_noop(tmp_path):
    root = str(tmp_path)
    run_id = _make_run(root, "proj-a", "")
    before = _by_id(root)

    mark_branch_published("", "proj-a", "feat/x", PR_URL)
    mark_branch_published(root, "proj-a", "", PR_URL)

    after = _by_id(root)
    assert after == before
    assert after[run_id]["stage"] == "done"
    assert "prUrl" not in after[run_id]
