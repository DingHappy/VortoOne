"""PolicyGuard（企业策略信封、BYOS/网关切换、唯一命令闸、污点强制确认、DLP）测试。"""

from __future__ import annotations

import pytest

from src.sandbox import policy as sandbox_policy
from src.workflow.workbench_space import (
    PolicyGuard,
    WorkbenchError,
    local_default_policy,
    parse_policy_envelope,
)


def _sample_envelope(**overrides):
    base = {
        "schemaVersion": 1,
        "orgId": "org_acme",
        "memberId": "usr_alice",
        "revision": 7,
        "models": {
            "mode": "enterprise_gateway",
            "allowedProviders": ["company-litellm"],
            "monthlyBudgetUsd": 150,
        },
        "tools": {
            "allowedToolKinds": ["agent_cli", "terminal", "interactive"],
            "allowedHarnesses": ["claude-code", "codex", "builtin"],
            "allowedMcpServers": ["company-docs"],
            "allowUnlistedLocalMcp": False,
        },
        "security": {
            "enforceTaintTracking": True,
            "requireConfirmFor": ["git_push", "send_message"],
            "dlpRedactPatterns": ["api_keys", "private_keys", "cn_id_card"],
            "sandboxRequired": False,
        },
        "audit": {
            "reportMetadataOnly": True,
            "capturePromptContent": False,
        },
    }
    base.update(overrides)
    return base


def test_parse_policy_envelope_accepts_valid_and_fails_closed_on_invalid():
    env = parse_policy_envelope(_sample_envelope())
    assert env.org_id == "org_acme" and env.revision == 7
    assert env.model_mode == "enterprise_gateway"
    assert env.to_dict()["models"]["allowedProviders"] == ["company-litellm"]

    with pytest.raises(WorkbenchError):
        parse_policy_envelope(_sample_envelope(schemaVersion=2))
    with pytest.raises(WorkbenchError):
        parse_policy_envelope(_sample_envelope(models={"mode": "enterprise_gateway", "allowedProviders": []}))
    with pytest.raises(WorkbenchError):
        parse_policy_envelope(_sample_envelope(tools={"allowedToolKinds": ["rootkit"]}))


@pytest.mark.parametrize("shell_on", [False, True])
def test_tool_launch_follows_single_shell_switch_and_server_hosted_fence(monkeypatch, shell_on):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: shell_on)
    envelope = _sample_envelope()
    gateway = PolicyGuard(parse_policy_envelope(envelope))
    blocked = gateway.check_tool_launch(tool_id="claude-code", tool_kind="agent_cli")
    assert not blocked.allowed and "网关" in blocked.reason
    envelope["models"]["mode"] = "enterprise_or_byos"
    guard = PolicyGuard(parse_policy_envelope(envelope))

    # 外部 CLI 严格服从 sandbox.policy.shell_enabled
    res = guard.check_tool_launch(tool_id="claude-code", tool_kind="agent_cli")
    assert res.allowed is shell_on

    # 策略白名单外的引擎一律拒绝
    blocked_harness = guard.check_tool_launch(tool_id="opencode", tool_kind="agent_cli")
    assert blocked_harness.allowed is False

    # 内置助理和交互式浏览器不需要宿主机 Shell 开关
    assert guard.check_tool_launch(tool_id="builtin", tool_kind="agent_cli").allowed is True
    assert guard.check_tool_launch(tool_id="browser", tool_kind="interactive").allowed is True

    # server_hosted（非技术岗位轻量托管）禁止开放宿主机原始终端
    hosted_term = guard.check_tool_launch(
        tool_id="terminal", tool_kind="terminal", execution_host="server_hosted"
    )
    assert hosted_term.allowed is False


def test_model_mode_switches_cleanly_between_gateway_and_byos():
    gw_guard = PolicyGuard(parse_policy_envelope(_sample_envelope()))
    assert gw_guard.check_model_provider("company-litellm", is_byos=False).allowed is True
    assert gw_guard.check_model_provider("company-litellm", is_byos=True).allowed is False
    assert gw_guard.check_model_provider("rogue-api", is_byos=False).allowed is False

    byos_raw = _sample_envelope()
    byos_raw["models"] = {
        "mode": "enterprise_or_byos",
        "allowedProviders": ["company-litellm"],
        "monthlyBudgetUsd": 200,
    }
    byos_guard = PolicyGuard(parse_policy_envelope(byos_raw))
    assert byos_guard.check_model_provider("anthropic-personal", is_byos=True).allowed is True
    assert byos_guard.check_model_provider("company-litellm", is_byos=False).allowed is True
    assert byos_guard.check_model_provider("unlisted-shared", is_byos=False).allowed is False


def test_taint_invalidates_pre_authorized_bypass_and_dlp_redacts_secrets():
    guard = PolicyGuard(local_default_policy())

    # 非污点态 + 已预授权普通动作可免确认
    clean = guard.check_action("edit_worktree_file", tainted=False, pre_authorized=True)
    assert clean.allowed is True and clean.requires_confirm is False

    # 污点态下所有免确认全部失效
    tainted = guard.check_action("edit_worktree_file", tainted=True, pre_authorized=True)
    assert tainted.allowed is True and tainted.requires_confirm is True

    # 高风险动作命中策略确认门
    push = guard.check_action("git_push", tainted=False, pre_authorized=True)
    assert push.requires_confirm is True

    raw = (
        "token sk-proj-1234567890abcdef123456 "
        "ghp_1234567890abcdefghij123456 "
        "id 11010119900101123X "
        "-----BEGIN PRIVATE KEY-----\nSECRET\n-----END PRIVATE KEY-----"
    )
    masked = guard.redact_for_audit(raw)
    assert "sk-proj-" not in masked
    assert "ghp_" not in masked
    assert "11010119900101123X" not in masked
    assert "SECRET" not in masked
    assert "[REDACTED_API_KEY]" in masked
    assert "[REDACTED_ID_NUMBER]" in masked
    assert "[REDACTED_PRIVATE_KEY]" in masked


def test_default_harnesses_cover_acp_and_custom_tools_respect_enterprise_policy(monkeypatch):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    local_guard = PolicyGuard(local_default_policy())

    # 全部内置多平台引擎（含 Antigravity / DeepSeek ACP / Cursor / Pi / Aider / Goose）在本机默认放行
    for tid in (
        "claude-code",
        "codex",
        "gemini-cli",
        "antigravity",
        "opencode",
        "qwen-code",
        "deepseek-harness",
        "cursor-agent",
        "pi",
        "aider",
        "goose",
        "builtin",
    ):
        assert local_guard.check_tool_launch(tool_id=tid, tool_kind="agent_cli").allowed is True

    # 未登记的未知工具仍拒绝，仅所有者显式注册的自定义工具在 local_default + local_sidecar 下放行
    assert local_guard.check_tool_launch(tool_id="my-custom-acp", tool_kind="agent_cli").allowed is False
    assert (
        local_guard.check_tool_launch(
            tool_id="my-custom-acp", tool_kind="agent_cli", is_custom_registered=True
        ).allowed
        is True
    )
    # server_hosted 无论是否自定义注册一律拒绝外部引擎
    assert (
        local_guard.check_tool_launch(
            tool_id="my-custom-acp",
            tool_kind="agent_cli",
            execution_host="server_hosted",
            is_custom_registered=True,
        ).allowed
        is False
    )

    # 显式企业策略（revision > 0）下，未列入 allowedHarnesses 的自定义工具仍 fail-closed 拦截
    corp_env = _sample_envelope()
    corp_env["models"]["mode"] = "enterprise_or_byos"
    corp_guard = PolicyGuard(parse_policy_envelope(corp_env))
    assert (
        corp_guard.check_tool_launch(
            tool_id="my-custom-acp", tool_kind="agent_cli", is_custom_registered=True
        ).allowed
        is False
    )
    # 企业策略显式声明通配符 "*" 时：在 enterprise_or_byos 下放行，但仍受 enterprise_gateway / server_hosted 拦截
    gw_wildcard_env = _sample_envelope()
    gw_wildcard_env["tools"]["allowedHarnesses"] = ["*"]
    assert (
        PolicyGuard(parse_policy_envelope(gw_wildcard_env))
        .check_tool_launch(tool_id="my-custom-acp", tool_kind="agent_cli", is_custom_registered=True)
        .allowed
        is False
    )
    wildcard_env = _sample_envelope()
    wildcard_env["models"]["mode"] = "enterprise_or_byos"
    wildcard_env["tools"]["allowedHarnesses"] = ["*"]
    wild_guard = PolicyGuard(parse_policy_envelope(wildcard_env))
    assert (
        wild_guard.check_tool_launch(
            tool_id="my-custom-acp", tool_kind="agent_cli", is_custom_registered=True
        ).allowed
        is True
    )
    assert (
        wild_guard.check_tool_launch(
            tool_id="my-custom-acp",
            tool_kind="agent_cli",
            execution_host="server_hosted",
            is_custom_registered=True,
        ).allowed
        is False
    )

