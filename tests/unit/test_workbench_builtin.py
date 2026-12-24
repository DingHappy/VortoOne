"""工作台内置模型接线、成员上下文与隔离。网络只在 LLMClient.chat 处替换。"""

from dataclasses import replace

import pytest

from src.agents.backends.tool_adapters import BuiltinAssistantAdapter
from src.llm.client import LLMClient
from src.llm.usage_ledger import current_source
from src.utils.ids import workspace_owner_id
from src.workflow import usage_month
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.registry import MemberRegistry
from src.workflow.workbench_space import WorkbenchNotFound, WorkbenchService, local_default_policy


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VORTOONE_MODEL_ROLES", raising=False)
    monkeypatch.delenv("OPENAI_CUSTOM_HEADERS", raising=False)
    monkeypatch.setenv("OPENAI_API_BASE", "https://models.example/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "offline-key")
    monkeypatch.setenv("DEFAULT_MODEL", "test-model")
    calls = []

    async def chat(client, messages, **kwargs):
        calls.append((current_source(), client.config, messages, kwargs))
        return {"content": "reply " + messages[-1]["content"]}

    monkeypatch.setattr(LLMClient, "chat", chat)
    return WorkbenchService(tmp_path), calls


def _member(root):
    accounts = MemberAccounts(root)
    account = accounts.create_external_only("pm@corp.example", "PM", "https://sso.example", "pm")
    mid = MemberRegistry(root).provision_external_member(
        name="PM", email="pm@corp.example", account=account, issuer="https://sso.example"
    )
    accounts.bind_member(account, mid)
    return f"account:{account}", mid


async def _session(svc, subject):
    desk = svc.create_desk(
        owner_subject=subject, title="private", kind="general", execution_host="server_hosted"
    )
    return await svc.create_session(owner_subject=subject, desk_id=desk.id, tool_id="builtin")


async def test_hosted_builtin_private_multi_turn_no_tools_or_owner_history(workspace):
    svc, calls = workspace
    owner = workspace_owner_id(svc.root)
    member, mid = _member(svc.root)
    first = await _session(svc, owner)
    second = await _session(svc, member)
    other = await _session(svc, member)
    assert svc.registry.get("builtin").probe().status == "ready"
    assert calls == []
    for subject, session, prompt in (
        (owner, first, "owner secret"), (member, second, "one"),
        (member, other, "other session"), (member, second, "two"),
    ):
        result = await svc.send_prompt(owner_subject=subject, session_id=session.id, text=prompt)
        assert result["state"] == "finished", result
        assert result["text"] == "reply " + prompt
    source, config, messages, kwargs = calls[-1]
    assert source == f"personal:{mid}"
    assert config.model == "test-model"
    assert not kwargs.get("tools")
    assert messages[0]["role"] == "system"
    assert messages[1:] == [
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "reply one"},
        {"role": "user", "content": "two"},
    ]
    with pytest.raises(WorkbenchNotFound):
        svc.store.list_recent_events(member, first.id)
    # 已经退出组织的账号，既不能再调用模型，也不能把费用转到所有者名下。
    MemberAccounts(svc.root).remove_member(mid)
    result = await svc.send_prompt(owner_subject=member, session_id=second.id, text="removed")
    assert result["state"] == "failed"
    assert len(calls) == 4


async def test_builtin_probe_and_turn_obey_live_gateway_policy(workspace, monkeypatch):
    svc, calls = workspace
    owner = workspace_owner_id(svc.root)
    adapter = svc.registry.get("builtin")
    assert BuiltinAssistantAdapter().probe().status == "unavailable"
    monkeypatch.delenv("OPENAI_API_KEY")
    assert adapter.probe().status == "unavailable"
    monkeypatch.setenv("OPENAI_API_KEY", "offline-key")
    session = await _session(svc, owner)
    svc.set_policy(replace(local_default_policy(), model_mode="enterprise_gateway", allowed_providers=("corp",)))
    assert adapter.probe().status == "unavailable"
    result = await svc.send_prompt(owner_subject=owner, session_id=session.id, text="blocked")
    assert result["state"] == "failed" and not calls
    monkeypatch.setenv("VORTOONE_MODEL_ROLES", "workbench=corp:enterprise-model")
    monkeypatch.setenv("VORTOONE_PROVIDER_CORP_BASE", "https://corp.example/v1")
    monkeypatch.delenv("VORTOONE_PROVIDER_CORP_KEY", raising=False)
    assert adapter.probe().status == "unavailable"
    monkeypatch.setenv("VORTOONE_PROVIDER_CORP_KEY", "corp-key")
    assert adapter.probe().status == "ready"
    result = await svc.send_prompt(owner_subject=owner, session_id=session.id, text="approved")
    assert result["state"] == "finished" and len(calls) == 1
    _, config, messages, _ = calls[0]
    assert config.base_url == "https://corp.example/v1"
    assert config.model == "enterprise-model" and config.api_key == "corp-key"
    assert messages[1:] == [{"role": "user", "content": "approved"}]


async def test_builtin_respects_member_and_policy_budgets(workspace, monkeypatch):
    svc, calls = workspace
    subject, mid = _member(svc.root)
    session = await _session(svc, subject)

    def block(root, member_id):
        assert root == svc.root and member_id == mid
        raise ValueError("成员月度限制")

    monkeypatch.setattr(usage_month, "check_member", block)
    result = await svc.send_prompt(owner_subject=subject, session_id=session.id, text="blocked")
    assert result["state"] == "failed" and "成员月度限制" in result["error"] and not calls
    monkeypatch.setattr(usage_month, "check_member", lambda *_: None)
    monkeypatch.setattr(usage_month, "person_month_cost", lambda *_: 3.5)
    svc.set_policy(replace(local_default_policy(), monthly_budget_usd=3.0))
    result = await svc.send_prompt(owner_subject=subject, session_id=session.id, text="blocked")
    assert result["state"] == "failed" and "用量上限" in result["error"] and not calls


async def test_builtin_does_not_persist_provider_errors_or_execute_tool_calls(workspace, monkeypatch):
    svc, _ = workspace
    owner = workspace_owner_id(svc.root)
    session = await _session(svc, owner)

    async def chat(client, messages):
        if messages[-1]["content"] == "first":
            raise RuntimeError("exposed-key")
        return {"content": "done", "tool_calls": [{"name": "command"}]}

    monkeypatch.setattr(LLMClient, "chat", chat)
    for text in ("first", "second"):
        result = await svc.send_prompt(owner_subject=owner, session_id=session.id, text=text)
        assert result["state"] == "failed" and "exposed-key" not in str(result)
    assert "exposed-key" not in str(svc.get_session_detail(owner, session.id))


async def test_builtin_layout_turn_uses_configured_model_without_prior_messages(workspace):
    svc, calls = workspace
    subject, mid = _member(svc.root)
    session = await _session(svc, subject)
    request = "给我搭个团队工作台，按截止日期分组。"
    for prompt in ("private context", request, "工作台需要哪些权限？"):
        result = await svc.send_prompt(owner_subject=subject, session_id=session.id, text=prompt)
        assert result["state"] == "finished"
    source, config, messages, kwargs = calls[1]
    assert source == f"personal:{mid}" and config.model == "test-model"
    assert not kwargs.get("tools")
    assert messages[0]["role"] == "system" and "vorto-workbench" in messages[0]["content"]
    assert "private context" not in messages[0]["content"]
    assert messages[1:] == [{"role": "user", "content": request}]
    ordinary = calls[-1][2]
    assert "vorto-workbench" not in ordinary[0]["content"]
    assert ordinary[1] == {"role": "user", "content": "private context"}
