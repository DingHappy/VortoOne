"""个人工具聚合空间策略护栏（PolicyEnvelope 本地校验、污点联动与 DLP 脱敏）。

设计约束（ADR-043 D4 / D5）：
- 宿主机命令执行开关唯一经由 ``src.sandbox.policy.shell_enabled``，不自建第二套开关。
- 外部内容污点态（``tainted=True``）下，所有免确认预授权全部失效（对齐 ``src/agents/taint.py`` D0）。
- 模型策略支持 ``enterprise_gateway``（强制公司统一网关）、``enterprise_or_byos``（允许自带订阅/Key）
  与 ``local_default`` 三种模式；非法策略信封 fail-closed 拒绝加载。
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from src.sandbox import policy as sandbox_policy
from src.workflow.workbench_space.models import (
    MODEL_POLICY_MODES,
    TOOL_KINDS,
    ExecutionHost,
    PolicyCheckResult,
    PolicyEnvelope,
    ToolKind,
    WorkbenchError,
)

POLICY_SCHEMA_VERSION = 1

DEFAULT_CONFIRM_ACTIONS: tuple[str, ...] = (
    "git_push",
    "external_http_write",
    "send_message",
    "delete_outside_worktree",
)
DEFAULT_DLP_PATTERNS: tuple[str, ...] = ("api_keys", "private_keys", "cn_id_card")
DEFAULT_HARNESSES: tuple[str, ...] = (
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
)

_DLP_REGEXES: dict[str, tuple[re.Pattern[str], str]] = {
    "api_keys": (
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16})\b"
        ),
        "[REDACTED_API_KEY]",
    ),
    "private_keys": (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    "cn_id_card": (
        re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"),
        "[REDACTED_ID_NUMBER]",
    ),
}


def local_default_policy(*, org_id: str = "", member_id: str = "") -> PolicyEnvelope:
    """未连接企业策略中心时的本机安全默认策略（fail-safe，仍开启污点与高危确认门）。"""
    return PolicyEnvelope(
        schema_version=POLICY_SCHEMA_VERSION,
        org_id=org_id,
        member_id=member_id,
        revision=0,
        model_mode="local_default",
        allowed_providers=(),
        monthly_budget_usd=None,
        allowed_tool_kinds=("agent_cli", "terminal", "interactive"),
        allowed_harnesses=DEFAULT_HARNESSES,
        allowed_mcp_servers=(),
        allow_unlisted_local_mcp=True,
        enforce_taint_tracking=True,
        require_confirm_for=DEFAULT_CONFIRM_ACTIONS,
        dlp_redact_patterns=DEFAULT_DLP_PATTERNS,
        sandbox_required=False,
        report_metadata_only=True,
        capture_prompt_content=False,
    )


def _str_tuple(raw: Any, field_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)) or any(not isinstance(item, str) for item in raw):
        raise WorkbenchError(f"策略字段 {field_name} 必须是字符串列表")
    return tuple(item.strip() for item in raw if item.strip())


def _require_bool(raw: Any, field_name: str, default: bool) -> bool:
    if raw is None:
        return default
    if type(raw) is not bool:
        raise WorkbenchError(f"策略字段 {field_name} 必须是布尔值")
    return raw


def parse_policy_envelope(raw: Mapping[str, Any]) -> PolicyEnvelope:
    """严格解析并校验企业下发的 PolicyEnvelope；格式或版本不合法一律拒绝（fail-closed）。"""
    if not isinstance(raw, Mapping):
        raise WorkbenchError("策略信封必须是对象")
    version = raw.get("schemaVersion")
    if type(version) is not int or version != POLICY_SCHEMA_VERSION:
        raise WorkbenchError(f"不支持的策略信封版本：{version!r}")

    revision = raw.get("revision", 0)
    if type(revision) is not int or revision < 0:
        raise WorkbenchError("策略版本号 revision 必须为非负整数")

    models = raw.get("models")
    if not isinstance(models, Mapping):
        raise WorkbenchError("策略缺少 models 段")
    mode = models.get("mode")
    if not isinstance(mode, str) or mode not in MODEL_POLICY_MODES:
        raise WorkbenchError(f"无效的模型归属模式：{mode!r}")
    allowed_providers = _str_tuple(models.get("allowedProviders"), "models.allowedProviders")
    if mode == "enterprise_gateway" and not allowed_providers:
        raise WorkbenchError("强制公司网关模式必须至少指定一个 allowedProviders")
    budget_raw = models.get("monthlyBudgetUsd")
    budget: Optional[float] = None
    if budget_raw is not None:
        if isinstance(budget_raw, bool) or not isinstance(budget_raw, (int, float)) or budget_raw < 0:
            raise WorkbenchError("models.monthlyBudgetUsd 必须为非负数字")
        budget = float(budget_raw)

    tools = raw.get("tools")
    if not isinstance(tools, Mapping):
        raise WorkbenchError("策略缺少 tools 段")
    allowed_tool_kinds = _str_tuple(tools.get("allowedToolKinds"), "tools.allowedToolKinds")
    invalid_kinds = [k for k in allowed_tool_kinds if k not in TOOL_KINDS]
    if invalid_kinds:
        raise WorkbenchError(f"策略包含未知工具类别：{invalid_kinds}")
    allowed_harnesses = _str_tuple(tools.get("allowedHarnesses"), "tools.allowedHarnesses")
    allowed_mcp = _str_tuple(tools.get("allowedMcpServers"), "tools.allowedMcpServers")
    allow_unlisted_mcp = _require_bool(
        tools.get("allowUnlistedLocalMcp"), "tools.allowUnlistedLocalMcp", False
    )

    security = raw.get("security")
    if not isinstance(security, Mapping):
        raise WorkbenchError("策略缺少 security 段")
    enforce_taint = _require_bool(
        security.get("enforceTaintTracking"), "security.enforceTaintTracking", True
    )
    require_confirm = _str_tuple(security.get("requireConfirmFor"), "security.requireConfirmFor")
    dlp_patterns = _str_tuple(security.get("dlpRedactPatterns"), "security.dlpRedactPatterns")
    sandbox_required = _require_bool(
        security.get("sandboxRequired"), "security.sandboxRequired", False
    )

    audit = raw.get("audit") or {}
    if not isinstance(audit, Mapping):
        raise WorkbenchError("策略 audit 字段必须是对象")
    report_meta = _require_bool(audit.get("reportMetadataOnly"), "audit.reportMetadataOnly", True)
    capture_prompt = _require_bool(
        audit.get("capturePromptContent"), "audit.capturePromptContent", False
    )

    return PolicyEnvelope(
        schema_version=version,
        org_id=str(raw.get("orgId") or "").strip(),
        member_id=str(raw.get("memberId") or "").strip(),
        revision=revision,
        model_mode=mode,  # type: ignore[arg-type]
        allowed_providers=allowed_providers,
        monthly_budget_usd=budget,
        allowed_tool_kinds=allowed_tool_kinds,
        allowed_harnesses=allowed_harnesses,
        allowed_mcp_servers=allowed_mcp,
        allow_unlisted_local_mcp=allow_unlisted_mcp,
        enforce_taint_tracking=enforce_taint,
        require_confirm_for=require_confirm,
        dlp_redact_patterns=dlp_patterns,
        sandbox_required=sandbox_required,
        report_metadata_only=report_meta,
        capture_prompt_content=capture_prompt,
    )


class PolicyGuard:
    """依据生效的 PolicyEnvelope 与底层沙箱策略执行 fail-closed 判定。"""

    def __init__(self, policy: Optional[PolicyEnvelope] = None) -> None:
        self.policy = policy if policy is not None else local_default_policy()

    def check_tool_launch(
        self,
        *,
        tool_id: str,
        tool_kind: ToolKind,
        execution_host: ExecutionHost = "local_sidecar",
        is_custom_registered: bool = False,
    ) -> PolicyCheckResult:
        if tool_kind not in self.policy.allowed_tool_kinds:
            return PolicyCheckResult(
                allowed=False,
                requires_confirm=False,
                reason=f"企业策略禁止启用此类工具：{tool_kind}",
                policy_revision=self.policy.revision,
            )
        if tool_kind == "agent_cli" and self.policy.allowed_harnesses:
            wildcard_allowed = "*" in self.policy.allowed_harnesses
            local_custom_allowed = (
                is_custom_registered
                and self.policy.revision == 0
                and self.policy.model_mode == "local_default"
            )
            if (
                not wildcard_allowed
                and not local_custom_allowed
                and tool_id not in self.policy.allowed_harnesses
            ):
                return PolicyCheckResult(
                    allowed=False,
                    requires_confirm=False,
                    reason=f"企业策略未放行工具引擎：{tool_id}",
                    policy_revision=self.policy.revision,
                )
        if execution_host == "server_hosted" and tool_kind == "terminal":
            return PolicyCheckResult(
                allowed=False,
                requires_confirm=False,
                reason="服务器轻量托管模式不开放宿主机原始终端（请使用本机 Desktop Sidecar）",
                policy_revision=self.policy.revision,
            )
        if execution_host == "server_hosted" and tool_kind == "agent_cli" and tool_id != "builtin":
            return PolicyCheckResult(
                allowed=False,
                requires_confirm=False,
                reason="服务器轻量托管模式仅开放内置助理与安全预览工具；本机 CLI 引擎请切换至 Desktop Sidecar",
                policy_revision=self.policy.revision,
            )
        if tool_kind == "agent_cli" and tool_id != "builtin":
            # 外部 CLI 读取自己的订阅配置，无法证明其流量走指定的企业网关。
            provider = self.check_model_provider(tool_id, is_byos=True)
            if not provider.allowed:
                return provider
        if tool_kind in ("agent_cli", "terminal") and tool_id != "builtin":
            if not sandbox_policy.shell_enabled():
                return PolicyCheckResult(
                    allowed=False,
                    requires_confirm=False,
                    reason="宿主机命令执行开关未开启（sandbox.policy.shell_enabled=False）",
                    policy_revision=self.policy.revision,
                )
            decision = sandbox_policy.resolve_sandbox(require_isolation=self.policy.sandbox_required)
            if not decision.allowed:
                return PolicyCheckResult(
                    allowed=False,
                    requires_confirm=False,
                    reason=decision.reason,
                    policy_revision=self.policy.revision,
                    details={"sandbox": decision.to_dict()},
                )
            return PolicyCheckResult(
                allowed=True,
                requires_confirm=False,
                reason="ok",
                policy_revision=self.policy.revision,
                details={"sandbox": decision.to_dict()},
            )
        return PolicyCheckResult(
            allowed=True,
            requires_confirm=False,
            reason="ok",
            policy_revision=self.policy.revision,
        )

    def check_model_provider(
        self,
        provider_id: str,
        *,
        is_byos: bool = False,
    ) -> PolicyCheckResult:
        clean = (provider_id or "").strip()
        if not clean:
            return PolicyCheckResult(
                allowed=False,
                requires_confirm=False,
                reason="未指定模型提供方",
                policy_revision=self.policy.revision,
            )
        mode = self.policy.model_mode
        if mode == "local_default":
            return PolicyCheckResult(
                allowed=True,
                requires_confirm=False,
                reason="ok",
                policy_revision=self.policy.revision,
            )
        if mode == "enterprise_gateway":
            if is_byos:
                return PolicyCheckResult(
                    allowed=False,
                    requires_confirm=False,
                    reason="当前企业策略强制使用公司统一模型网关，不允许使用个人自带订阅（BYOS）",
                    policy_revision=self.policy.revision,
                )
            if clean not in self.policy.allowed_providers:
                return PolicyCheckResult(
                    allowed=False,
                    requires_confirm=False,
                    reason=f"模型提供方 {clean} 不在企业允许白名单内",
                    policy_revision=self.policy.revision,
                )
            return PolicyCheckResult(
                allowed=True,
                requires_confirm=False,
                reason="ok",
                policy_revision=self.policy.revision,
            )
        # enterprise_or_byos：允许白名单内的公司网关，或员工自带个人订阅/Key
        if is_byos or clean in self.policy.allowed_providers:
            return PolicyCheckResult(
                allowed=True,
                requires_confirm=False,
                reason="ok",
                policy_revision=self.policy.revision,
            )
        return PolicyCheckResult(
            allowed=False,
            requires_confirm=False,
            reason=f"非 BYOS 场景下模型提供方 {clean} 不在企业允许列表内",
            policy_revision=self.policy.revision,
        )

    def check_mcp_server(self, server_name: str) -> PolicyCheckResult:
        clean = (server_name or "").strip()
        if not clean:
            return PolicyCheckResult(
                allowed=False,
                requires_confirm=False,
                reason="MCP 服务名不能为空",
                policy_revision=self.policy.revision,
            )
        if clean in self.policy.allowed_mcp_servers or self.policy.allow_unlisted_local_mcp:
            return PolicyCheckResult(
                allowed=True,
                requires_confirm=False,
                reason="ok",
                policy_revision=self.policy.revision,
            )
        return PolicyCheckResult(
            allowed=False,
            requires_confirm=False,
            reason=f"企业策略禁止挂载未登记的本地 MCP 服务：{clean}",
            policy_revision=self.policy.revision,
        )

    def check_action(
        self,
        action_kind: str,
        *,
        tainted: bool = False,
        pre_authorized: bool = False,
    ) -> PolicyCheckResult:
        """判定某项敏感动作是否必须由人当场确认；污点态下一切免确认失效。"""
        if tainted and self.policy.enforce_taint_tracking:
            return PolicyCheckResult(
                allowed=True,
                requires_confirm=True,
                reason="当前会话处于外部内容污点态，所有免确认授权失效，必须由本人确认",
                policy_revision=self.policy.revision,
                details={"tainted": True},
            )
        if action_kind in self.policy.require_confirm_for:
            return PolicyCheckResult(
                allowed=True,
                requires_confirm=True,
                reason=f"动作 {action_kind} 命中策略确认门",
                policy_revision=self.policy.revision,
            )
        return PolicyCheckResult(
            allowed=True,
            requires_confirm=not pre_authorized,
            reason="ok",
            policy_revision=self.policy.revision,
        )

    def redact_for_audit(self, text: str) -> str:
        """按策略配置的 DLP 规则对审计摘要做脱敏替换。"""
        redacted = text or ""
        for name in self.policy.dlp_redact_patterns:
            entry = _DLP_REGEXES.get(name)
            if entry is not None:
                pattern, replacement = entry
                redacted = pattern.sub(replacement, redacted)
        return redacted
