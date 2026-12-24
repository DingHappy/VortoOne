"""WorkbenchStore（SQLite WAL）持久化、主体隔离、并发写与崩溃恢复测试。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
import sqlite3
import stat

import pytest

from src.workflow.workbench_space import (
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchNotFound,
    WorkbenchStore,
)


def test_store_initializes_wal_private_db_and_rejects_bad_schema_version(tmp_path):
    store = WorkbenchStore(tmp_path)
    assert store.db_path.is_file()
    mode = stat.S_IMODE(os.stat(store.db_path).st_mode)
    assert mode == 0o600
    with sqlite3.connect(store.db_path) as conn:
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(journal).lower() == "wal"
        conn.execute("UPDATE schema_meta SET value = '999' WHERE key = 'schema_version'")
        conn.commit()
    with pytest.raises(WorkbenchError, match="不兼容的工作台存储版本"):
        WorkbenchStore(tmp_path)


def test_desk_session_event_annotation_staging_and_owner_isolation(tmp_path):
    store = WorkbenchStore(tmp_path)
    desk = store.create_desk(
        owner_subject="usr_alice",
        title="修复登录态失效",
        kind="code",
        repo_root=str(tmp_path),
        base_branch="main",
        working_dir=str(tmp_path),
    )
    assert desk.execution_host == "local_sidecar"
    assert desk.status == "active"

    # 主体隔离：Bob 看不到也不能改 Alice 的工作桌
    assert store.list_desks("usr_bob") == []
    with pytest.raises(WorkbenchNotFound):
        store.get_desk("usr_bob", desk.id)
    with pytest.raises(WorkbenchNotFound):
        store.update_desk("usr_bob", desk.id, title="劫持")

    session = store.create_session(
        owner_subject="usr_alice",
        desk_id=desk.id,
        tool_id="claude-code",
        tool_kind="agent_cli",
        title="Claude #1",
        worktree_path=str(tmp_path / ".vortoone/worktrees/wb-1"),
        worktree_branch="vorto/wb-1",
        base_commit="abc123",
    )
    ev1 = store.append_event(
        owner_subject="usr_alice",
        session_id=session.id,
        turn_id="turn_1",
        event_type="user_prompt",
        payload={"text": "修一下登录态"},
    )
    ev2 = store.append_event(
        owner_subject="usr_alice",
        session_id=session.id,
        turn_id="turn_1",
        event_type="tool_result",
        payload={"tool": "web_fetch", "summary": "外部文档"},
        tainted=True,
    )
    events = store.list_events("usr_alice", session.id)
    assert [e.seq for e in events] == [ev1.seq, ev2.seq]
    assert events[1].tainted is True
    assert [e.seq for e in store.list_events("usr_alice", session.id, after_seq=ev1.seq)] == [ev2.seq]

    ann = store.create_annotation(
        owner_subject="usr_alice",
        session_id=session.id,
        file_path="src/auth.py",
        side="new",
        start_line=10,
        end_line=12,
        line_snippet="return None",
        comment="空令牌应返回 401 而非 None",
    )
    assert ann.status == "open"
    sent = store.mark_annotations_status(
        "usr_alice", session.id, [ann.id], status="sent", sent_turn_id="turn_2"
    )
    assert sent[0].status == "sent" and sent[0].sent_turn_id == "turn_2"

    bundle = store.create_staging_bundle(
        owner_subject="usr_alice",
        desk_id=desk.id,
        source_session_id=session.id,
        summary="修复空令牌处理",
        branch_name="vorto/wb-1",
        head_commit="def456",
        diff_stat={"files": 1, "additions": 4, "deletions": 1},
        evidence=[{"kind": "pytest", "verdict": "passed", "exit_code": 0}],
        selected_items=["branch", "pytest"],
    )
    updated_bundle = store.update_staging_bundle(
        "usr_alice", bundle.id, push_state="pushed_pr", pushed_ref="https://example.test/pr/1"
    )
    assert updated_bundle.push_state == "pushed_pr"
    assert updated_bundle.pushed_ref == "https://example.test/pr/1"

    link = store.upsert_enterprise_link(
        owner_subject="usr_alice",
        desk_id=desk.id,
        org_id="org_acme",
        resource_type="work",
        resource_id="work_142",
        title="#142 登录态失效",
        snapshot={"criteria": ["空令牌返回 401"]},
    )
    assert link.resource_id == "work_142"
    assert len(store.list_enterprise_links("usr_alice", desk.id)) == 1


def test_active_session_blocks_delete_and_crash_recovery_marks_unknown(tmp_path):
    store = WorkbenchStore(tmp_path)
    desk = store.create_desk(
        owner_subject="usr_alice", title="并行实验", kind="general", working_dir=str(tmp_path)
    )
    s_running = store.create_session(
        owner_subject="usr_alice", desk_id=desk.id, tool_id="codex", tool_kind="agent_cli", title="Codex"
    )
    s_done = store.create_session(
        owner_subject="usr_alice", desk_id=desk.id, tool_id="terminal", tool_kind="terminal", title="Shell"
    )
    store.update_session("usr_alice", s_running.id, execution_state="running")
    store.update_session("usr_alice", s_done.id, execution_state="finished", last_exit_code=0)
    store.append_pty_log(s_running.id, b"hello pty\n")

    with pytest.raises(WorkbenchConflict):
        store.delete_session("usr_alice", s_running.id)
    with pytest.raises(WorkbenchConflict):
        store.delete_desk("usr_alice", desk.id)

    recovered = store.mark_interrupted_sessions_unknown()
    assert recovered == 1
    assert store.get_session("usr_alice", s_running.id).execution_state == "unknown"
    assert store.get_session("usr_alice", s_done.id).execution_state == "finished"

    # 恢复为 unknown 后允许删除，并级联清理 PTY 日志
    log_path = store.pty_log_path(s_running.id)
    assert log_path.is_file()
    store.delete_desk("usr_alice", desk.id)
    assert not log_path.exists()
    assert store.list_desks("usr_alice") == []


def test_pty_log_ring_truncation_and_bad_id_rejected(tmp_path):
    store = WorkbenchStore(tmp_path)
    desk = store.create_desk(
        owner_subject="usr_alice", title="终端", kind="general", working_dir=str(tmp_path)
    )
    session = store.create_session(
        owner_subject="usr_alice", desk_id=desk.id, tool_id="terminal", tool_kind="terminal", title="zsh"
    )
    for idx in range(10):
        store.append_pty_log(session.id, f"line-{idx:02d}-".encode() + b"x" * 200, max_bytes=1024)
    tail = store.read_pty_tail(session.id, max_bytes=512)
    assert len(tail) == 512
    assert b"line-09-" in tail
    assert store.pty_log_path(session.id).stat().st_size <= 1024

    with pytest.raises(WorkbenchError):
        store.pty_log_path("../escape")


def test_concurrent_wal_writes_preserve_all_events(tmp_path):
    store = WorkbenchStore(tmp_path)
    desk = store.create_desk(
        owner_subject="usr_alice", title="并发写入", kind="general", working_dir=str(tmp_path)
    )
    session = store.create_session(
        owner_subject="usr_alice", desk_id=desk.id, tool_id="builtin", tool_kind="agent_cli", title="助理"
    )

    def write_one(i: int) -> int:
        ev = WorkbenchStore(tmp_path).append_event(
            owner_subject="usr_alice",
            session_id=session.id,
            event_type="activity",
            payload={"index": i},
        )
        return ev.seq

    with ThreadPoolExecutor(max_workers=6) as pool:
        seqs = list(pool.map(write_one, range(48)))

    assert len(set(seqs)) == 48
    stored = store.list_events("usr_alice", session.id, limit=100)
    assert len(stored) == 48
