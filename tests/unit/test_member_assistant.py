"""成员自己的私人助理（ADR-032 第 3b 步）：同一个 build_session，白名单工具，只碰他自己的个人空间。"""
import os

import pytest

from src.agents import principal as P
from src.gateway.agent_session import MemberSpace, build_session
from src.utils.state_dir import state_dir
from src.workflow.members.personal_space import SpaceUnavailable, space_root

ANN, BEN = "m_aaaaaaaaaaaa", "m_bbbbbbbbbbbb"
WHITELIST = {"save_memory", "recall_memory", "search_conversations", "read_conversation_excerpt",
             "list_memory_proposals", "review_memory_proposal", "personal_goals", "personal_goal_create",
             "personal_goal_update"}
PLANNING = {"request_build", "request_plan", "plan_update", "update_plan"}   # 内核自带的计划工具，不碰任何资源


def _assistant(home, member_id, **kwargs):
    async def yes(*_args, **_kwargs):
        return True
    root = space_root(str(home), member_id)
    return build_session(root, kind="web", confirm=yes, can_ask_human=True, llm=object(),
                         member_space=MemberSpace(str(home), member_id), **kwargs)


def test_personal_space_is_per_member_and_refuses_bad_ids(tmp_path):
    ann, ben = space_root(str(tmp_path), ANN), space_root(str(tmp_path), BEN)
    assert ann != ben and os.path.isdir(ann)
    assert os.path.dirname(ann) == str(state_dir(str(tmp_path)) / "members" / "spaces")
    for bad in ("../owner", "owner", "", "m_short"):
        with pytest.raises(SpaceUnavailable):
            space_root(str(tmp_path), bad)


def test_a_symlinked_space_is_refused(tmp_path):
    spaces = state_dir(str(tmp_path)) / "members" / "spaces"
    spaces.mkdir(parents=True)
    (spaces / ANN).symlink_to(tmp_path)
    with pytest.raises(SpaceUnavailable):
        space_root(str(tmp_path), ANN)


@pytest.mark.parametrize("env", [{}, {"VORTOONE_CRON": "1", "VORTOONE_DESKTOP_SIDECAR": "1",
                                       "VORTOONE_BROWSER_CONTROL": "1", "VORTOONE_DESKTOP_CONTROL": "1"}])
def test_the_member_assistant_gets_only_the_whitelist(tmp_path, monkeypatch, env):
    """所有者那份装配里连着他资源的东西（插件、定时、Codex、团队、文件、浏览器、桌面）一样都不给。"""
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("src.plugins.enabled_plugins", lambda: (_ for _ in ()).throw(AssertionError("不该读插件")))
    agent = _assistant(tmp_path, ANN, trust_level="full", allow_local_files=True, capability_profile="local",
                       workspace_scope="project")
    names = set(agent.tools) - PLANNING
    assert names <= WHITELIST and {"save_memory", "personal_goals"} <= names
    assert agent.principal == P.Principal(P.MEMBER, ANN, str(tmp_path)) and agent.space == ANN
    assert agent._capabilities.profile == "external"


def test_owner_global_instructions_and_persona_stay_out(tmp_path, monkeypatch):
    monkeypatch.setattr("src.agents.project.load_user_instructions", lambda: "所有者的私密全局指令 OWNER-ONLY")
    agent = _assistant(tmp_path, ANN)
    assert "OWNER-ONLY" not in agent.extra_system and "私人助理" in agent.extra_system


def test_it_must_be_rooted_in_that_members_own_space(tmp_path):
    with pytest.raises(ValueError):
        build_session(str(tmp_path), kind="web", member_space=MemberSpace(str(tmp_path), ANN))
    with pytest.raises(ValueError):
        build_session(space_root(str(tmp_path), BEN), kind="web", member_space=MemberSpace(str(tmp_path), ANN))
    with pytest.raises(ValueError):
        build_session(space_root(str(tmp_path), ANN), kind="im", member_space=MemberSpace(str(tmp_path), ANN))


async def _save(agent, text):
    token = P.set_principal(agent.principal, space=agent.space)
    try:
        return await agent._run_tools([("save_memory", {"content": text})], "build", lambda _: None)
    finally:
        P.reset_principal(token)


async def _recall(agent, query):
    token = P.set_principal(agent.principal, space=agent.space)
    try:
        return (await agent._run_tools([("recall_memory", {"query": query})], "plan", lambda _: None))[0][1]
    finally:
        P.reset_principal(token)


async def test_each_members_memory_lives_only_in_their_own_space(tmp_path):
    ann, ben = _assistant(tmp_path, ANN), _assistant(tmp_path, BEN)
    await _save(ann, "小王周三下午固定开组会")
    assert "周三下午固定开组会" in await _recall(ann, "组会")
    assert "周三下午固定开组会" not in await _recall(ben, "组会")
    # 所有者的记忆库里没有这一条；它落在小王自己的个人空间里
    owner_db = state_dir(str(tmp_path)) / "sessions.db"
    assert not owner_db.exists() or "组会".encode() not in owner_db.read_bytes()
    ann_files = state_dir(space_root(str(tmp_path), ANN)).glob("sessions.db*")
    assert any("周三下午固定开组会".encode() in path.read_bytes() for path in ann_files)
