import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from src.agents import personal_opencode_history as history

_ID = "ses_devhistory"
_OTHER = "ses_otherhistory"


@pytest.fixture
def native_store(tmp_path, monkeypatch):
    base = tmp_path / "Mac home # profile"
    monkeypatch.setenv("XDG_DATA_HOME", str(base))
    database = base / "opencode" / "opencode.db"
    database.parent.mkdir(parents=True)
    cwd = tmp_path / "session workspace"
    cwd.mkdir()
    now = time.time_ns() // 1_000_000
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.executescript("""
            CREATE TABLE session (id TEXT, directory TEXT, parent_id TEXT, time_updated INTEGER,
                                  time_archived INTEGER, revert TEXT);
            CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT);
            CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, data TEXT);
        """)
        conn.execute("INSERT INTO session VALUES (?, ?, NULL, ?, NULL, NULL)", (_ID, str(cwd), now))
        conn.execute("INSERT INTO session VALUES (?, ?, NULL, ?, NULL, NULL)", (_OTHER, str(cwd), now))
        yield conn, cwd, now


def _write_message(conn, message_id, when, role, *, sid=_ID, parent=None, complete=True, **extras):
    info = {"role": role, **extras}
    if role == "assistant":
        info["parentID"] = parent
        if complete:
            info["time"] = {"completed": when + 2}
    conn.execute("INSERT INTO message VALUES (?, ?, ?, ?, ?)", (message_id, sid, when, when, json.dumps(info)))


def _part(conn, part_id, message_id, *, sid=_ID, kind="text", text="", **extras):
    content = {"type": kind, "text": text, **extras}
    conn.execute("INSERT INTO part VALUES (?, ?, ?, ?)", (part_id, message_id, sid, json.dumps(content)))


def test_native_messages_are_scoped_ordered_and_only_show_public_parts(native_store):
    conn, cwd, now = native_store
    _write_message(conn, "msg_a", now - 1_000, "user")
    _write_message(conn, "msg_b", now - 800, "assistant", parent="msg_a")
    _write_message(conn, "msg_c", now - 600, "user")
    _write_message(conn, "msg_wrong", now, "user", sid=_OTHER)
    _write_message(conn, "msg_d", now - 500, "assistant", parent="msg_c", error={"secret": "sensitive raw detail"})
    _part(conn, "part_z", "msg_a", text="第二段")
    _part(conn, "part_a", "msg_a", text="第一段")
    _part(conn, "part_ignored", "msg_a", text="隐藏旧草稿", ignored=True)
    _part(conn, "part_synthetic", "msg_a", text="内部提示", synthetic=True)
    _part(conn, "part_reasoning", "msg_b", kind="reasoning", text="隐藏思考")
    _part(conn, "part_tool", "msg_b", kind="tool", text="隐藏工具参数")
    _part(conn, "part_reply", "msg_b", text="回复")
    _part(conn, "part_cross", "msg_b", sid=_OTHER, text="他人会话")
    _part(conn, "part_file", "msg_c", kind="file", text="私密路径", filename="private.txt", url="file:///private")
    conn.commit()
    before = conn.total_changes

    snapshot = history.read_native_history(cwd, _ID)
    assert snapshot is not None and not snapshot.running and not snapshot.truncated
    assert snapshot.updated_at == history._iso_time(now)
    assert [row["id"] for row in snapshot.messages] == ["msg_a", "msg_b", "msg_c", "msg_d"]
    assert [row["body"] for row in snapshot.messages] == [
        "第一段\n\n第二段", "回复", "此消息包含 OpenCode 附件。", "OpenCode 中的这轮回复失败。",
    ]
    assert snapshot.messages[1]["parentId"] == "msg_a"
    assert snapshot.messages[1]["status"] == "done"
    assert snapshot.messages[-1]["status"] == "failed"
    assert snapshot.messages[0]["createdAt"] == history._iso_time(now - 1_000)
    assert history.read_native_history(Path(cwd).parent, _ID) is None
    assert history.read_native_history(cwd, "ses_doesnotexist") is None
    assert conn.total_changes == before


def test_native_busy_expires_and_does_not_hide_finished_history(native_store, monkeypatch):
    conn, cwd, now = native_store
    _write_message(conn, "msg_user", now - 5, "user")
    _part(conn, "part_user", "msg_user", text="正在发送")
    conn.commit()
    snapshot = history.read_native_history(cwd, _ID)
    assert snapshot.running
    assert [row["id"] for row in snapshot.messages] == ["msg_user"]

    _write_message(conn, "msg_pending", now, "assistant", parent="msg_user", complete=False)
    _part(conn, "part_pending", "msg_pending", text="部分回复")
    conn.commit()
    snapshot = history.read_native_history(cwd, _ID)
    assert snapshot.running
    assert snapshot.messages[-1]["status"] == "running"
    assert snapshot.messages[-1]["body"] == "部分回复"

    later = now + history._ACTIVE_WINDOW_MS + 10
    monkeypatch.setattr(history.time, "time_ns", lambda: later * 1_000_000)
    snapshot = history.read_native_history(cwd, _ID)
    assert not snapshot.running
    assert snapshot.messages[-1]["status"] == "failed"
    assert snapshot.messages[-1]["id"] == "msg_pending"


def test_native_staged_revert_hides_messages_and_parts(native_store):
    conn, cwd, now = native_store
    _write_message(conn, "msg_1", now - 100, "user")
    _write_message(conn, "msg_2", now - 50, "assistant", parent="msg_1")
    # Use one timestamp for the final messages to exercise the stable ID boundary.
    _write_message(conn, "msg_3", now - 50, "user")
    _part(conn, "part_1", "msg_1", text="保留的请求")
    _part(conn, "part_2", "msg_2", text="保留的前半段")
    _part(conn, "part_3", "msg_2", text="隐藏的后半段")
    _part(conn, "part_4", "msg_3", text="隐藏的下一轮")
    conn.execute("UPDATE session SET revert=? WHERE id=?",
                 (json.dumps({"messageID": "msg_2", "partID": "part_3"}), _ID))
    conn.commit()
    partial = history.read_native_history(cwd, _ID)
    assert not partial.running and partial.revert_message_id == "msg_2"
    assert [row["body"] for row in partial.messages] == ["保留的请求", "保留的前半段"]

    conn.execute("UPDATE session SET revert=? WHERE id=?", (json.dumps({"messageID": "msg_2"}), _ID))
    conn.commit()
    full = history.read_native_history(cwd, _ID)
    assert not full.running and full.revert_message_id == "msg_2"
    assert [row["body"] for row in full.messages] == ["保留的请求"]


def test_native_read_reports_unavailable_and_truncated(native_store, monkeypatch):
    conn, cwd, now = native_store
    monkeypatch.setattr(history, "_MAX_MESSAGES", 2)
    monkeypatch.setattr(history, "_MAX_TEXT", 6)
    for i in range(3):
        _write_message(conn, f"msg_{i}", now - 200_000 + i, "user")
        _part(conn, f"part_{i}", f"msg_{i}", text="123456789")
    conn.commit()
    snapshot = history.read_native_history(cwd, _ID)
    assert snapshot.truncated and not snapshot.running
    assert [(row["id"], row["body"]) for row in snapshot.messages] == [("msg_1", "123456"), ("msg_2", "123456")]
    conn.execute("DROP TABLE part")
    conn.commit()
    assert history.read_native_history(cwd, _ID) is None
