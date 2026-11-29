from __future__ import annotations

import pytest

from src.workflow.staff.conversations import StaffConversations
from src.workflow.staff.personal_codex_sessions import (
    DEFAULT_CODEX_SESSION,
    PersonalCodexSession,
    PersonalCodexSessions,
    task_codex_session,
)

THREAD = "01a22682-8efe-72d1-950b-ca8c5c60daad"
SECOND_THREAD = "01a22682-8efe-72d1-950b-ca8c5c60daae"
OWNER = {"owner_subject": "personal-owner", "trust_epoch": 1}


def test_managed_sessions_preserve_the_original_native_thread_and_storage(tmp_path):
    legacy = PersonalCodexSession(str(tmp_path), "personal", OWNER)
    with legacy.reserve():
        legacy.remember(THREAD)
    filename = legacy.directory / "thread"
    original = filename.read_bytes()
    original_identity = filename.stat().st_ino

    sessions = PersonalCodexSessions(str(tmp_path), "personal", OWNER)
    second = sessions.create("本地研讨 👩‍💻")
    assert second["threadId"] is None
    assert second["id"] != DEFAULT_CODEX_SESSION
    assert sessions.session().key == legacy.key
    assert sessions.session().directory == legacy.directory
    instance = sessions.session(second["id"], writable=True)
    assert instance.key != legacy.key
    assert instance.chat_dir() != legacy.chat_dir()
    with legacy.reserve(), instance.reserve():
        assert legacy.running() and instance.running()
        instance.remember(SECOND_THREAD)
    assert sessions.rename(DEFAULT_CODEX_SESSION, "原来这条")["title"] == "原来这条"
    assert sessions.rename(second["id"], "新标题")["threadId"] == SECOND_THREAD
    assert [record["threadId"] for record in sessions.list()] == [THREAD, SECOND_THREAD]
    assert filename.read_bytes() == original and filename.stat().st_ino == original_identity


def test_session_lifecycle_is_owner_bound_and_archived_chat_is_read_only(tmp_path):
    sessions = PersonalCodexSessions(str(tmp_path), "personal", OWNER)
    second = sessions.create("测试会话")
    sid = second["id"]
    session = sessions.session(sid)
    with session.reserve():
        session.remember(SECOND_THREAD)
        with pytest.raises(ValueError, match="上一条消息"):
            sessions.archive(sid, True)
        with pytest.raises(ValueError, match="上一条消息"):
            with sessions.reserve_model_update():
                pytest.fail("running sessions must block agent-wide model updates")

    assert sessions.archive(sid, True)["archived"] is True
    assert sessions.archive(sid, True)["threadId"] == SECOND_THREAD
    assert sessions.session(sid).thread_id() == SECOND_THREAD
    with pytest.raises(ValueError, match="已归档"):
        sessions.session(sid, writable=True)
    with pytest.raises(ValueError, match="已归档"):
        with session.reserve():
            pytest.fail("an archived session cannot begin a turn")
    with sessions.reserve_model_update():
        assert session.running()
    assert sessions.archive(sid, False)["archived"] is False
    assert sessions.session(sid, writable=True).thread_id() == SECOND_THREAD

    other = PersonalCodexSessions(str(tmp_path), "personal", {**OWNER, "trust_epoch": 2})
    with pytest.raises(ValueError, match="没有这个个人 Codex 会话"):
        other.session(sid)
    with pytest.raises(ValueError, match="标识无效"):
        sessions.session("../thread")
    assert task_codex_session({}) == DEFAULT_CODEX_SESSION
    with pytest.raises(ValueError, match="会话标识无效"):
        task_codex_session({"codex_session": None})


def test_retry_request_ids_match_legacy_and_differ_for_each_other_session():
    request_id = "0" * 32
    legacy = StaffConversations.request_task_id("personal", request_id)
    assert legacy == StaffConversations.request_task_id("personal", request_id, DEFAULT_CODEX_SESSION)
    assert len({legacy, StaffConversations.request_task_id("personal", request_id, THREAD),
                StaffConversations.request_task_id("personal", request_id, SECOND_THREAD)}) == 3
