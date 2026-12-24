"""独立 Git Diff 解析与行级批注对账/打包测试。"""

from __future__ import annotations

import pytest
from pathlib import Path
import subprocess

from src.workflow.workbench_space import (
    WorkbenchStore,
    collect_worktree_diff,
    create_managed_worktree,
    format_annotations_prompt,
    reconcile_annotations,
)


pytestmark = pytest.mark.usefixtures("isolated_personal_codex_git")


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "dev@example.test"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Dev"], check=True)
    (path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (path / "old.txt").write_text("obsolete\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True)
    return path


def test_collect_worktree_diff_parses_changes_and_preserves_git_index(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    wt = create_managed_worktree(repo, session_hint="diff")
    wt_dir = Path(wt.worktree_path)

    # 1. 已暂存改动 + 未暂存改动 + 删除 + 未跟踪文本 + 未跟踪二进制
    (wt_dir / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt_dir), "add", "calc.py"], check=True)
    (wt_dir / "old.txt").unlink()
    (wt_dir / "fresh.py").write_text("VALUE = 42\n", encoding="utf-8")
    (wt_dir / "blob.bin").write_bytes(b"\x00\x01\x02binary")

    before_index = subprocess.run(
        ["git", "-C", str(wt_dir), "status", "--porcelain=v1"],
        capture_output=True, text=True, check=True,
    ).stdout

    snapshot = collect_worktree_diff(wt_dir, base_commit=wt.base_commit)

    after_index = subprocess.run(
        ["git", "-C", str(wt_dir), "status", "--porcelain=v1"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert after_index == before_index  # 绝不修改 git 暂存区索引

    by_path = {item.path: item for item in snapshot.files}
    assert set(by_path) == {"calc.py", "old.txt", "fresh.py", "blob.bin"}
    assert by_path["calc.py"].status == "modified"
    assert by_path["calc.py"].additions == 1 and by_path["calc.py"].deletions == 1
    assert by_path["old.txt"].status == "deleted"
    assert by_path["fresh.py"].status == "untracked" and by_path["fresh.py"].additions == 1
    assert by_path["blob.bin"].status == "untracked" and by_path["blob.bin"].is_binary is True

    # 验证精确行号
    calc_lines = by_path["calc.py"].hunks[0].lines
    added = [ln for ln in calc_lines if ln.kind == "add"]
    assert len(added) == 1 and added[0].new_lineno == 2 and added[0].text == "    return a + b"


def test_reconcile_annotations_flags_drifted_lines_and_formats_prompt(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    wt = create_managed_worktree(repo, session_hint="ann")
    wt_dir = Path(wt.worktree_path)
    (wt_dir / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    store = WorkbenchStore(tmp_path / "state")
    desk = store.create_desk(
        owner_subject="usr_alice", title="修加法", kind="code", repo_root=str(repo), working_dir=str(repo)
    )
    session = store.create_session(
        owner_subject="usr_alice",
        desk_id=desk.id,
        tool_id="codex",
        tool_kind="agent_cli",
        title="Codex",
        worktree_path=wt.worktree_path,
        worktree_branch=wt.branch_name,
        base_commit=wt.base_commit,
    )
    ann_keep = store.create_annotation(
        owner_subject="usr_alice",
        session_id=session.id,
        file_path="calc.py",
        side="new",
        start_line=2,
        end_line=2,
        line_snippet="    return a + b",
        comment="补充类型注解",
    )
    ann_drift = store.create_annotation(
        owner_subject="usr_alice",
        session_id=session.id,
        file_path="calc.py",
        side="new",
        start_line=2,
        end_line=2,
        line_snippet="    return a * b",
        comment="过时的旧行内容",
    )

    snap = collect_worktree_diff(wt_dir, base_commit=wt.base_commit)
    outdated = reconcile_annotations(snap, [ann_keep, ann_drift])
    assert outdated == [ann_drift.id]

    prompt = format_annotations_prompt([ann_keep], extra_instruction="先处理这条评审意见")
    assert "calc.py" in prompt
    assert "L2" in prompt
    assert "补充类型注解" in prompt
    assert "return a + b" in prompt
