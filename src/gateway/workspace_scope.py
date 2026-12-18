"""Workspace scope shared by Gateway entry points and agent assembly.

The process working directory is an implementation detail.  A session scope is
the authority boundary: ``general`` must not gain repository or host-process
tools merely because its managed data directory happens to exist on disk.
"""

from __future__ import annotations

import os
import re

GENERAL = "general"
SCRATCH = "scratch"
PROJECT = "project"
ALL_SCOPES = (GENERAL, SCRATCH, PROJECT)


def normalize_workspace_scope(value: object, *, default: str = PROJECT) -> str:
    """Return a known scope; unknown values fail closed to ``default``."""
    fallback = str(default or PROJECT).strip().lower()
    if fallback not in ALL_SCOPES:
        fallback = PROJECT
    candidate = str(value or "").strip().lower()
    return candidate if candidate in ALL_SCOPES else fallback


def current_workspace_scope() -> str:
    """Read the scope selected by the trusted process launcher.

    Project remains the compatibility default for CLI/TUI and manually started
    gateways.  Desktop always sets the variable explicitly.
    """
    return normalize_workspace_scope(os.getenv("VORTOONE_WORKSPACE_SCOPE"))


def workspace_scope_snapshot(workdir: str) -> dict[str, object]:
    scope = current_workspace_scope()
    return {
        "scope": scope,
        "workdir": workdir if scope != GENERAL else None,
        "has_workspace": scope in (SCRATCH, PROJECT),
        "is_project": scope == PROJECT,
    }


_GENERAL_HTTP_PREFIXES = (
    "/api/status",
    "/api/health",
    "/api/cost/",
    "/api/auth/",
    "/api/agent/sessions",
    "/api/agent/activity",      # 助理模式动态：只读各会话的回合摘要，与会话列表同级，不碰项目/Shell/Git
    "/api/resident/projects",   # 常驻电脑上的项目登记表：只读名称/目录/端口，不读项目内容
    "/api/assistant/",          # 常驻助理的手机权限与审批记录、手机网关转来的 app-relay
    "/api/im/",                 # IM 桥状态与同机转发通知：常驻助理持有 Telegram 时 8080 经这里转发（真机曾被挡）
    "/api/ops/heartbeat",       # 运维心跳报到：只写报到状态、推一条通知，专用令牌（routers/ops_heartbeat.py）
    "/api/ops/notice",          # 运维消息：推一条通知（限每天条数），同一专用令牌
    "/api/voice/",              # 小智语音端点：只读今日事项/任务单 + 记一张待确认提议，专用令牌（routers/voice.py）
    "/api/artifacts",
    "/artifact/",
    "/api/instance",            # 新版 Desktop 界面登录前读的服务信息
    "/api/app/",                # 新版 Desktop 界面的接口：名册、主要聊天、专员派活、记忆/例行/技能/制品的整理，不碰项目文件、Shell 或 Git
    "/api/routine-hooks/",      # 例行工作的 webhook 触发地址：凭地址（和签名）叫起已批准的例行工作，不碰项目文件、Shell 或 Git
    "/api/oauth/",              # AI 应用接入的 OAuth 端点（注册、授权、令牌、撤销）：只读写 ai_apps 状态，不碰项目文件、Shell 或 Git
    "/api/decisions",
    "/api/runtime-inbox",
    "/api/audit",
    "/api/journal",
    "/api/notices",
)
# The native shell tests and applies the managed model without touching a project.
# Both handlers independently require the loopback owner's bearer credential.
_GENERAL_HTTP_ROUTES = frozenset({
    ("POST", "/api/desktop/model-settings/probe"),
    ("POST", "/api/desktop/model-settings/refresh"),
})
# 只放行精确形状（不是 /api/cron 前缀）：助理「定时」页的启停与执行历史。启停只认已有作业名+版本、
# 不收命令/提示词；手动触发 /run 与作业表全景仍需工作区（真机 2026-10-13：常驻助理上点历史 409）。
_GENERAL_HTTP_PATTERNS = (
    # 手机端：只读常驻助理已有资料，外加配对/设备/账号登记；不碰项目文件、Shell 或 Git。
    re.compile(r"/api/mobile/(v1/(bootstrap|snapshot)"
               r"|pairing/(start|status|cancel)|pairing-window|pairings(?:/[a-f0-9]{32}/decision)?"
               r"|devices(?:/[a-f0-9]{32})?"
               # 成员的手机（ADR-033）：配对、读写他自己的收件箱和手机登记，不碰项目文件、Shell 或 Git
               r"|member/(pairing/(start|status|cancel)|inbox|inbox/read|push|devices|logout)"
               r"|browser/(status|bootstrap|snapshot|logout)"
               r"|account/(login|callback|registration|connect)"
               r"|native/(authorize|exchange|bootstrap|snapshot|logout"
               # 主人终端写入：只动手机登记（钥匙、推送），不碰项目文件、Shell 或 Git
               r"|keys|push"
               # 对话：转给常驻助理以 owner_device 档案跑回合，不碰项目文件、Shell 或 Git
               r"|chat|chat/(send|turn|card)"
               # 专员卡片只读投影与验签后的普通单次决定，不授予岗位或任务权限（L6）
               r"|staff/(actions|action)"
               # 审核记录（只读）
               r"|access)"
               # Mobile Gateway v2（ADR-036）：协作频道、私聊、私人助理、通知与验签审批，不碰项目文件/Shell/Git
               r"|v2/(discovery|session/(exchange|email|owner-token|logout)|account/bind-platform"
               r"|bootstrap|conversations|dms/open|channels/(create|join|read|mute)"
               r"|messages|messages/(send|reaction)|thread"
               r"|notifications|notifications/read|approvals|approvals/decide"
               # 结构化研讨（ADR-038 第 6 步）：读研讨、拍板、退回、停止，不碰项目文件/Shell/Git
               r"|discussion|discussions/(decide|send-back|stop)"
               # 话题目标（ADR-038 第 7 步）：读目标、开始暂停继续停止、拍板、验收
               r"|goal|goals/(control|decide|deliveries)"
               # 管理员只读（ADR-039 第 4 步）：用量与团队审计
               r"|usage|usage/person|audit"
               r"|keys|push|devices|devices/revoke|notification-prefs|invitations/create"
               r"|workbench|document|document/file|attachments/upload|harnesses|harnesses/quotas|harness-routing|main-harness|main-harness/reset"
               r"|projects/[^/]+/(branches|diff|cross-review|merge)))"),
    re.compile(r"/api/cron/[^/]+/(enabled|history)"),
)
_PROJECT_HTTP_PREFIXES = (
    "/api/git",
    "/api/github",
    "/api/repo-memory",
    "/api/context",
    "/api/projects",
    "/api/editor",
    "/api/skills",
    "/api/hooks",
    "/api/extensions",
)


def http_workspace_requirement(path: str, scope: str | None = None, *, method: str | None = None) -> str | None:
    """Return the scope required for an HTTP endpoint, or ``None`` if allowed.

    WebSocket agent authority is enforced by its tool set.  This is the second
    half of the boundary: Desktop REST panels must not turn General into a
    hidden project/shell workspace.
    """
    active = normalize_workspace_scope(scope or current_workspace_scope())
    if active != GENERAL:
        return None
    if (method, path) in _GENERAL_HTTP_ROUTES:
        return None
    normalized = "/" + str(path or "").lstrip("/")
    from src.gateway.computer_protocol import DOWNLOAD_PREFIX, TRANSFER_PATH
    if normalized in ("/api/computers/identity", "/api/computers/pair", "/api/computers/native-pair",
                      "/api/computers/ws", TRANSFER_PATH):
        return None  # These routes authenticate each computer directly.
    if re.fullmatch(re.escape(DOWNLOAD_PREFIX) + r"[a-f0-9]{32}", normalized):
        return None  # The download route requires home ownership.
    if normalized in ("/", "/ws"):
        return None
    if any(normalized == prefix.rstrip("/") or normalized.startswith(prefix)
           for prefix in _GENERAL_HTTP_PREFIXES):
        return None
    if any(pattern.fullmatch(normalized) for pattern in _GENERAL_HTTP_PATTERNS):
        return None
    if any(normalized == prefix or normalized.startswith(prefix + "/")
           for prefix in _PROJECT_HTTP_PREFIXES):
        return PROJECT
    if normalized.startswith("/api/"):
        return SCRATCH
    return None
