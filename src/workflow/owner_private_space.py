"""所有者的个人空间：哪些是他私人的，转让前打包交给他本人（ADR-039 第 3 步，docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 4 节第 2 项）。

成员的私人助理各有自己的目录（``members/spaces/<成员 id>/``，ADR-032）；所有者的主助理用的是家的状态目录本身，
所以所有者私人的东西和团队的东西摆在同一层。这里给状态目录下的每一项归类：

- ``owner``：整项都是所有者私人的（主助理的会话与记忆、他的开发计划与检查点、个人 Codex……）。导出给他，交接时清掉；
- ``team``：团队的，原样留下，跟着座位归新所有者；
- ``machine``：绑在这台电脑、这个部署上的（锁、日志、配对、身份、密钥）。不导出；交接时由第 3 步作废或保留；
- ``credential``：某个人账号的登录态与令牌（agent 浏览器、连接器）。不导出，交接时作废，新所有者自己重新接；
- ``mixed``：一项里既有所有者私人的、也有团队或成员的（任务台账、频道记录、审计……）。不整项导出，也不整项清掉；
  要逐条拆开，留给后面的 PR。拆开之前，交接按「还有没拆开的」拦下。

拆开了的项归 ``split``，按下一层的清单逐个归类（``members/``、``logs/``、``staff/`` 见 ``SPLITS``）。还有一类 ``rows``：
一项本身是团队的，但里面有几条记录是所有者私人的，这几条单独导出（任务台账里所有者私下交代的事，
频道记录里所有者和成员之间的私信）。逐条认不出归谁的记录列为「拿不准」，同样拦下。

拿不准的一律归 ``mixed``。磁盘上出现清单里没有的项，记为 ``unclassified``，同样拦下，不猜。

导出只读：要先停服务（和搬家同一把维护锁），不改家里任何东西。
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import time
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List

from src.utils.home_archive import add_regular_file, private_archive
from src.utils.ids import workspace_owner_id
from src.utils.home_maintenance import HomeMaintenanceError, home_maintenance
from src.utils.state_dir import state_dir
from src.workflow.home_identity import HomeIdentityError
from src.workflow.members.channels import is_team_channel
from src.workflow.members.direct_messages import is_person_dm
from src.workflow.members.registry import is_member_id
from src.workflow.members.channel_history import OWNER_KEY
from src.workflow.members.person_store import OWNER_PERSON

OWNER, TEAM, MACHINE, MIXED, SPLIT, ROWS = "owner", "team", "machine", "mixed", "split", "rows"
CREDENTIAL = "credential"
FORMAT = "vortoone-owner-private-space"
VERSION = 1

_OWNER = {
    # 只有所有者能看、能用的（第 3 步第 20 个 PR 定）
    "artifacts": "agent 发布的制品：列表只给所有者看（成员拿到的是空的），贴进频道的链接交接后会失效",
    "artifact-trash": "agent 发布的制品的回收站",
    "runs": "命令运行记录：Desktop 终端已退役，现在只有所有者 cron.yaml 里的命令作业写这里",
    "im_inbox": "IM 收到的文件：IM 桥接是所有者的入口（群聊里别人发给他的也算他收到的）",
    "projects": "旧的项目登记：已没有代码读写，和其它退役配置一样交还给所有者",
    # 所有者手写的、只为他自己跑的
    "cron.yaml": "定时作业：所有者写的提示词，以所有者的名义跑，结果推给所有者",
    "HEARTBEAT.md": "主助理值班的检查单，结果推给所有者",
    # 已经没有代码读的旧配置：当年只有所有者能写，交还给他
    "BACKLOG.md": "旧的待办（后台开发流水线已退役）",
    "commands": "旧终端界面的自定义命令（终端界面已退役）",
    "pipelines": "旧流水线的配置（工序流水线已退役）",
    "settings.json": "旧的外部 harness 设置（现在各引擎读自己目录里的）",
    "sessions.db": "主助理的会话、消息与长期记忆（成员的在各自的个人空间里）",
    "sessions.db-wal": "sessions.db 的预写日志（SQLite 的一部分，里面是还没并进去的消息）",
    "sessions.db-shm": "sessions.db 的共享内存索引",
    "sessions.db-journal": "sessions.db 的回滚日志",
    "SOUL.md": "主助理的性格与说话方式",
    "assistant-avatar.png": "主助理的头像", "assistant-avatar.jpeg": "主助理的头像",
    "assistant-avatar.webp": "主助理的头像",
    "antigravity": "外部 Antigravity 引擎的状态（所有者的个人订阅，ADR-038）",
    "web_sessions": "主助理的聊天存盘",
    "main_chat.json": "哪一段是主要聊天",
    "memory": "主助理的记忆文件",
    "vector_memory": "主助理的向量记忆",
    "memory.md": "主助理的记忆笔记",
    "persona.md": "主助理的人设",
    "instructions.md": "主助理的个人指令",
    "personal-skills": "主助理的个人指令及版本审批",
    "dev_plans": "所有者交给主助理的开发计划",
    "checkpoints": "主助理改文件前的检查点",
    "undo": "主助理改动的撤销记录",
    "journal": "主助理的工作日志",
    "shots": "主助理浏览网页时的截图",
    "codex": "个人 Codex 的会话",
    "main_harness_sessions.json": "主助理接的外部 harness 会话",
    "harness_scratch": "主助理接的外部 harness 草稿",
    "cli_session.json": "命令行会话（已退役入口留下的）",
    "tui_theme": "终端界面设置（已退役入口留下的）",
    "tui_history": "终端界面历史（已退役入口留下的）",
    "dual_pipeline_runs.json": "已退役的开发流水线记录",
    "computer-outbox": "放给所有者电脑取走的文件",
    "session_events": "主助理会话的事件记录（只有所有者能连 /ws；成员的会话在各自的个人空间里）",
    "notices.jsonl": "老位置的通知台账（现在写在 logs/ 下），推给所有者的通知",
    # 个人订阅的外部引擎（ADR-038：本机外部引擎都是所有者的个人订阅）
    "codex-external-associations": "所有者批准的外部 Codex 工作关联与摘要",
    "codex-external-shared": "所有者明确共享出去的 Codex 访问（走他私有的套接字）",
    "personal-opencode": "所有者本机的 OpenCode 会话绑定与历史",
    "deepseek-harness-credential": "所有者的 DeepSeek Harness 凭据",
    "goals": "主助理的目标（开发目标与个人目标，只走所有者的接口）",
    "dispatches": "主助理的巡检与早晚报状态（只报给所有者）",
    "desktop-artifacts": "所有者的 Drive：他上传的文件和文档（成员看不到，要所有者证明）",
    "desktop-artifact-trash": "所有者 Drive 的回收站",
    "decisions.json": "「等你处理」里点掉的项（主助理的早晚报和决策中心只给所有者看）",
    # 已退役功能留下的，没有代码再写；那些功能当年只有所有者能用
    "followups.json": "已退役的跟进事项",
    "task_scans": "已退役的覆盖扫描",
    "review_threads.json": "已退役的评审话题",
    "teams": "已退役的任务小组（ADR-034）",
    "states": "已退役的状态记录",
    "web_advanced_agents.json": "已退役的高级 agent 设置",
}
_TEAM = {
    "audit.log": "审计：留存不删不改，前任的操作照常可查",
    "audit-archive": "审计归档：同上",
    "audit-retention.json": "审计保留几个月：整个家的设置，跟着家走",
    "offsite-backup.json": "异地备份的结果与上传摘要：整个家的，演练要靠它核对",
    "custom_connectors.json": "自定义连接器的登记与审过的工具（不含 key；key 在 connectors 里，交接时作废）",
    # 手写的配置：管这个家里的 agent 怎么干活，跟着座位留下，新所有者自己核对
    "permissions.yaml": "工具权限：deny 硬拦、allow 免确认（清掉会把 deny 一起去掉）",
    "hooks.yaml": "Hook 配置（信任记录在家外面，按这台电脑的用户记）",
    "review-policy.yaml": "交付评审策略（只能加关卡）",
    "verify.yaml": "开发 agent 的验证命令",
    "agents": "自定义角色",
    "skills": "agent 的技能",
    "AGENTS.md": "给这个家里 agent 的本地指令",
    "board.sqlite3": "看板",
    "wiki": "Wiki",
    "workspace-branding": "空间的名字与 Logo",
    "feedback": "空间的反馈收件箱",
    "cron_state.json": "例行工作的排期状态",
    "products": "流水线产出物",
    "pipeline_runs": "流水线运行记录",
    "published_urls.json": "渠道数据",
    "signals_state.json": "信号采集状态",
    "home_context.md": "团队背景：每个 agent 每次对话最前面的那段",
    "team_memory.json": "团队记忆：所有者挑出来让所有 agent 都知道的事",
    "person-mentions.disabled": "关掉「@ 人」的开关",
    "person-mention-drafts.disabled": "关掉「@ 人」草稿的开关",
    "person-mention-proxy.disabled": "关掉「@ 人」代答的开关",
}
_MACHINE = {
    "assistants.yaml": "助手名册：这台机器上起哪几个 IM 助手服务（部署配置）",
    ".gitignore": "状态目录自己的忽略清单",
    "runtime.lock": "运行锁",
    "worktrees": "git 工作副本",
    "worktree_bindings.json": "工作副本的路径绑定",
    "isolated_deliveries": "交付用的临时副本",
    "shadow.git": "影子仓库",
    "ai_apps": "AI 应用的连接（绑在这个地址上）",
    "workspaces": "AI 应用的工作区",
    "mobile-devices": "手机配对与设备钥匙",
    "phone_push.json": "所有者手机的推送登记",
    "connected-computers": "电脑授权",
    "ddns-preview": "本机 DDNS 实验租约",
    "computer-file-intents": "电脑文件的收据",
    "computer-job-intents": "电脑任务的派发记录",
    "im-pairings": "IM 配对",
    "im-bots": "IM 机器人",
    "home-identity": "家的身份与电脑信任",
    "trust.json": "本机信任",
    "desktop-setup.json": "Desktop 的安装设置",
    "desktop-setup.lock": "Desktop 安装设置的锁",
    "provider_keys.json": "模型密钥",
    "harness_routing.json": "外部 harness 的路由设置",
    "duty": "中转站值班巡检的上次快照（只有数值）",
    "android-control": "Android 设备的归属与一条待派发标记",
    "channel-locks": "频道的进程锁",
    "mobile-v2": "手机网关 v2 的会话（凭据只存摘要）",
    "model_credentials.json": "装好的模型凭据",
    "unreadable-credentials": "主密钥找不回来时挪开的旧凭据（密文，旧钥匙才解得开）",
    "resident_projects.json": "常驻电脑上的项目登记（运维写的）",
    "usage": "每天的模型用量（只记数字）",
    "app-turn-receipts.sqlite3": "对话回合的受理记录（不存正文）",
    "model.env": "模型连接配置",
    "model_prices.json": "本机的模型价格表",
    "models_dev_prices.json": "从 models.dev 取来的价格表",
    "harness_quotas.json": "外部 harness 的额度",
    "ops_heartbeats.json": "运维心跳",
    "moved.json": "搬走标记",
    "upgrade-notice.json": "升级提示",
}
# 原先拆不开的，按规则定下来（第 3 步第 20 个 PR，见设计文档第 6 节第 3 步）：
# 定不下来的项现在没有了；以后新加的状态在归类之前仍然是 unclassified，照旧拦下。
_MIXED: Dict[str, str] = {}

# 某个人账号的登录态与令牌：说不清是谁登的，不导出，也不交给新所有者，交接时作废，新所有者自己重新接
_CREDENTIAL = {
    "desktop-workspaces": "受邀工作区的设备密钥、账号会话和待发消息",
    "browser-profile": "agent 浏览器的独立配置（里面有登录态）",
    "website-connections": "agent 浏览器的网站授权与独立登录目录",
    "connectors": "连接器令牌（如 GitHub），是某个人的账号",
}

# members/ 的下一层（第 3 步第 3 个 PR 拆开）。所有者和 agent 的私聊不在这里：主要聊天在 web_sessions，
# 和专员的对话由任务台账投影出来（tasks，逐条拆开，见 task_belongs）。
MEMBERS: Dict[str, tuple] = {
    "space.json": (TEAM, "成员、身份组与频道的登记"),
    "accounts.json": (TEAM, "成员账号（密码只有哈希）"),
    "mailboxes.json": (TEAM, "团队邮箱"),
    "team_cards.json": (TEAM, "团队卡片"),
    "channel-cards.sqlite3": (TEAM, "频道里的投票与选择卡"),
    "spaces": (TEAM, "成员各自的个人空间，跟着成员走"),
    "owner.json": (MACHINE, "所有者账号（只有密码哈希），不导出；交接时清掉、发新的认领链接"),
    "devices": (MACHINE, "成员手机的配对"),
    "channel-messages.sqlite3": (ROWS, "频道记录是团队的；所有者和成员之间的私信单独导出"),
    "inbox": (ROWS, "收件箱按人一个文件：owner.* 是所有者的，其余是各成员的"),
    "channel_attachments": (ROWS, "附件：所有者和成员之间私信里的单独导出；频道里的、成员之间私信里的留下"),
    "context_proposals.json": (ROWS, "团队背景提议：所有者私聊里提的单独导出；频道里来的、成员发起的留下"),
    "delivery-cards.sqlite3": (TEAM, "频道里的交付卡"),
    "spec-cards.sqlite3": (TEAM, "频道里的规格卡"),
    "discussions.sqlite3": (TEAM, "频道里的讨论"),
    "seat-waits.sqlite3": (TEAM, "频道里等 agent 空位的记录"),
    "agent-relays.sqlite3": (TEAM, "频道里 agent 之间的接力"),
}

# logs/ 的下一层：不只是本机日志。搬家不带它（绑在这台电脑上），但推给所有者的通知正文不能留给新所有者。
# 成员的通知进各自的收件箱（members/inbox），决策模型也只问所有者那一路，所以这几样只有所有者的。
LOGS: Dict[str, tuple] = {
    "notices.jsonl": (OWNER, "通知台账：推给所有者的通知正文"),
    "undelivered.jsonl": (OWNER, "没送达所有者的通知"),
    "quiet_held.jsonl": (OWNER, "免打扰时段替所有者压着的通知"),
    "notice_dedup.json": (OWNER, "推给所有者的通知去重记录（带正文指纹）"),
    "notice_feedback.json": (OWNER, "所有者对通知的提醒反馈"),
    "decision_shadow.jsonl": (OWNER, "决策模型对所有者通知的影子判断"),
    "task_notified.json": (MACHINE, "哪些任务已经推过（只有任务 id）"),
    "memory_metrics.json": (MACHINE, "记忆与压缩的计数（不记正文）"),
    "remediation.json": (MACHINE, "自愈处置的记录"),
    "im_hello.json": (MACHINE, "IM 重启问候的时间戳"),
    "notice-inbox.json": (OWNER, "所有者收件箱里通知的已读、完成与推迟"),
    "server.log": (MACHINE, "服务的运行日志（运维看的）"),
}

# staff/ 的下一层：agent 与岗位的登记是团队的；所有者个人订阅的 Codex 会话也放在这里（ADR-038）。
STAFF: Dict[str, tuple] = {
    "members.json": (TEAM, "agent 的登记"),
    "roles.json": (TEAM, "岗位"),
    "departments.json": (TEAM, "部门"),
    "budgets.json": (TEAM, "agent 的预算"),
    "notes": (TEAM, "部门笔记的正文"),
    "agent_profiles.json": (TEAM, "agent 在界面上的外观与状态"),
    "routine_hooks.json": (TEAM, "例行工作的 webhook 触发地址与签名密钥"),
    "personal-codex": (OWNER, "所有者的个人 Codex 会话"),
    "codex-external": (OWNER, "所有者授权的本机 Codex 历史目录"),
    "external-codex-control": (OWNER, "接着所有者原来的 Codex 会话写"),
    "channel-codex": (OWNER, "频道里点名项目时建的 Codex 线程回执（所有者私有）"),
    "approval-key.json": (MACHINE, "旧版留下的审批密钥"),
    # 一个文件里记着所有者的和成员的，逐条拆（见 owner_routines、owner_cli_sessions）
    "routines.json": (ROWS, "例行工作：所有者建的（没有发起人）带走，成员建的留下"),
    "cli_sessions.json": (ROWS, "本机 Claude Code agent 的会话指针：所有者的带走，成员的留下"),
    "proposals.json": (TEAM, "agent 与岗位的批准记录：团队的 agent 靠它成立，留存不删；"
                             "交接前预检要求没有进行中的批准"),
}

CATALOG: Dict[str, tuple] = {
    "assistant.json": (ROWS, "主助理的名字、模型、引擎与外观带走，团队的「共享频道背景」开关留下（见 owner_assistant）"),
    "task_reviews": (ROWS, "后台任务分支的评审：跟着任务走，所有者任务的带走（见 owner_tasks）"),
    "voice": (ROWS, "语音消息的录音：主助理私聊里的带走，团队频道里的留下（见 owner_voice）"),
    "members": (SPLIT, "按 MEMBERS 逐项归类"),
    "staff": (SPLIT, "按 STAFF 逐项归类"),
    "logs": (SPLIT, "按 LOGS 逐项归类"),
    "calendar.sqlite3": (ROWS, "日程：每人一份，所有者的（principal = owner）单独导出"),
    "profile-avatars": (ROWS, "头像：每人一个文件，所有者的单独导出"),
    "app_prefs.json": (ROWS, "界面偏好：每人一行，所有者的那行和他登记过的用户名单独导出；团队图留下"),
    "tasks": (ROWS, "任务台账：所有者私下交代的事单独导出（task_belongs）；频道里的、成员交代的留下"),
    **{name: (OWNER, why) for name, why in _OWNER.items()},
    **{name: (TEAM, why) for name, why in _TEAM.items()},
    **{name: (MACHINE, why) for name, why in _MACHINE.items()},
    **{name: (MIXED, why) for name, why in _MIXED.items()},
    **{name: (CREDENTIAL, why) for name, why in _CREDENTIAL.items()},
}


class PrivateSpaceError(ValueError):
    """导出做不了；消息给人看。"""


def classify(name: str) -> str | None:
    """状态目录下一项的归类；清单里没有的返回 None。锁文件一律算机器上的。"""
    found = CATALOG.get(name.rstrip("/"))
    if found is not None:
        return found[0]
    return MACHINE if name.endswith(".lock") else None


SPLITS: Dict[str, Dict[str, tuple]] = {"members": MEMBERS, "logs": LOGS, "staff": STAFF}
# 名字里带 id 的：每个部门一份笔记（``staff/notes-dept-<部门>.json``，只有所有者明确决定才写）
PATTERNS: Dict[str, tuple] = {"staff": ((re.compile(r"notes-dept-[A-Za-z0-9_-]+\.json"), TEAM),)}


def classify_entry(parent: str, name: str) -> str | None:
    """拆开了的项（``members``、``logs``）下一项的归类；清单里没有的返回 None。锁文件一律算机器上的。"""
    found = SPLITS[parent].get(name.rstrip("/"))
    if found is not None:
        return found[0]
    for pattern, kind in PATTERNS.get(parent, ()):
        if pattern.fullmatch(name):
            return kind
    return MACHINE if name.endswith(".lock") else None


def classify_member_entry(name: str) -> str | None:
    """members/ 下一项的归类；清单里没有的返回 None。"""
    return classify_entry("members", name)


def inventory(root: str) -> Dict[str, List[str]]:
    """磁盘上现有的各项，按归类列出（不读内容）。拆开了的项（``split``）展开成下一层，写成 ``members/<名字>``。"""
    found: Dict[str, List[str]] = {OWNER: [], TEAM: [], MACHINE: [], CREDENTIAL: [], MIXED: [], ROWS: [],
                                   "unclassified": []}
    state = state_dir(root)
    if not state.is_dir():
        return found
    for path in sorted(state.iterdir()):
        kind = classify(path.name)
        if kind == SPLIT and path.is_dir() and not path.is_symlink():
            for child in sorted(path.iterdir()):
                found[classify_entry(path.name, child.name) or "unclassified"].append(f"{path.name}/{child.name}")
        elif kind == SPLIT:
            found["unclassified"].append(path.name)          # 该是目录却不是：不猜
        else:
            found[kind or "unclassified"].append(path.name)
    return found


def _owner_inbox_files(state: Path) -> List[Path]:
    """收件箱里所有者的那几个文件（``owner.*``）；成员的不带。"""
    inbox = state / "members" / "inbox"
    if inbox.is_symlink() or not inbox.is_dir():
        return []
    return [path for path in sorted(inbox.iterdir())
            if path.name.startswith(OWNER_PERSON + ".") and path.is_file() and not path.is_symlink()]


def owner_person_dms(state: Path) -> List[Dict[str, Any]]:
    """所有者和成员之间的私信：每个会话一条，带全部消息（含已撤回的标记）。只读打开，不建库。"""
    path = state / "members" / "channel-messages.sqlite3"
    if path.is_symlink() or (state / "members").is_symlink():
        raise PrivateSpaceError("频道记录被换成了链接，不导出，免得交出去的私信不全")
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {"person_direct_messages", "messages"} <= tables:
            return []
        talks = []
        for row in conn.execute(
                "SELECT channel, first, second, creator, opened FROM person_direct_messages"
                " WHERE first = ? OR second = ? ORDER BY opened, channel", (OWNER_KEY, OWNER_KEY)):
            messages = [dict(message) for message in conn.execute(
                "SELECT id, author, body, created, thread, reply_to, media, removed FROM messages"
                " WHERE channel = ? ORDER BY sequence", (row["channel"],))]
            other = row["second"] if row["first"] == OWNER_KEY else row["first"]
            talks.append({"channel": row["channel"], "with": other, "opened": row["opened"], "messages": messages})
        return talks


MEMBER = "member"


def task_belongs(record: Any) -> str | None:
    """一件任务归谁：``owner``（所有者私下交代的）、``member``（成员交代的，跟着成员留下）、
    ``team``（频道与 Mission 里的）。记录写坏了、说不清的返回 None，交接时拦下，不猜。

    口径和「所有者跟 agent 的私聊」一样（``StaffConversations.read``）：不在频道里、也没有成员发起人的，
    都是所有者私下交代的，包括他的例行工作和个人 Codex。频道里只给自己看的确认草稿（``privateDraft``）
    也是发起人自己的。"""
    if not isinstance(record, dict):
        return None
    collaboration = record.get("collaboration", {})
    if not isinstance(collaboration, dict):
        return None
    if not collaboration:
        return OWNER                 # 没有委派信息的老任务：那时只有所有者能交代事
    dispatch = collaboration.get("dispatch")
    if not isinstance(dispatch, dict):
        return None
    initiator = dispatch.get("initiator")
    if initiator is not None:
        if isinstance(initiator, dict) and initiator.get("kind") == MEMBER and is_member_id(initiator.get("id")):
            return MEMBER
        return None
    channel = dispatch.get("channel")
    if channel:
        return OWNER if isinstance(channel, dict) and channel.get("privateDraft") is True else TEAM
    if dispatch.get("mission"):
        return TEAM
    return OWNER


def owner_tasks(state: Path) -> Dict[str, Any]:
    """逐条归类任务台账：所有者的记录和它们的交付文件（``tasks/outputs/<任务>/``）带走，其余数个数。

    认不出的列进 ``unsure``：写坏的记录、链接、不认识的文件、找不到记录的交付文件夹。"""
    directory = state / "tasks"
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise PrivateSpaceError("任务台账被换成了链接或文件，不导出，免得交出去的事不全")
    found: Dict[str, Any] = {"records": [], "files": [], MEMBER: 0, TEAM: 0, "unsure": []}
    if not directory.is_dir():
        return found
    kinds: Dict[str, str] = {}
    for path in sorted(directory.iterdir()):
        if path.name == "outputs" and path.is_dir() and not path.is_symlink():
            continue
        kind = None
        if path.name.endswith(".json") and path.is_file() and not path.is_symlink():
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                record = None
            if isinstance(record, dict) and record.get("id") == path.name[:-5]:
                kind = task_belongs(record)
        if kind is None:
            found["unsure"].append(f"tasks/{path.name}")
            continue
        kinds[path.name[:-5]] = kind
        if kind == OWNER:
            found["records"].append(path)
        else:
            found[kind] += 1
    outputs = directory / "outputs"
    if outputs.is_symlink():
        found["unsure"].append("tasks/outputs")
    elif outputs.is_dir():
        for folder in sorted(outputs.iterdir()):
            if folder.is_symlink() or not folder.is_dir() or folder.name not in kinds:
                found["unsure"].append(f"tasks/outputs/{folder.name}")
            elif kinds[folder.name] == OWNER:
                for path in sorted(folder.iterdir()):
                    if path.is_symlink() or not path.is_file():
                        found["unsure"].append(f"tasks/outputs/{folder.name}/{path.name}")
                    else:
                        found["files"].append(path)
    reviews = state / "task_reviews"
    if reviews.is_symlink():
        raise PrivateSpaceError("任务评审被换成了链接，不导出")
    if reviews.is_dir():
        for path in sorted(reviews.iterdir()):
            kind = kinds.get(path.name[:-5]) if path.name.endswith(".json") else None
            if path.is_symlink() or not path.is_file() or kind is None:
                found["unsure"].append(f"task_reviews/{path.name}")
            elif kind == OWNER:
                found["files"].append(path)
    found["files"] = found["records"] + found["files"]
    return found


# assistant.json 里的键：主助理的归所有者；shareChannelContext 决定团队背景给不给成员和频道看，是团队的
_ASSISTANT_OWNER_KEYS = frozenset({"name", "model", "harness", "appearance"})
_ASSISTANT_TEAM_KEYS = frozenset({"shareChannelContext"})


def owner_assistant(state: Path) -> Dict[str, Any]:
    """主助理设置按键拆：所有者的键带走，团队开关留下，不认识的键和读不了的文件列进 ``unsure``。"""
    path = state / "assistant.json"
    found: Dict[str, Any] = {"settings": {}, "stays": [], "unsure": []}
    if path.is_symlink():
        raise PrivateSpaceError("主助理设置被换成了链接，不导出")
    if not path.exists():
        return found
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        value = None
    if not isinstance(value, dict):
        found["unsure"].append("assistant.json")
        return found
    for key, item in value.items():
        if key in _ASSISTANT_OWNER_KEYS:
            found["settings"][key] = item
        elif key in _ASSISTANT_TEAM_KEYS:
            found["stays"].append(key)
        else:
            found["unsure"].append(f"assistant.json#{key}")
    return found


_VOICE_INDEX = "main_index.json"    # 主助理私聊里语音条的索引（只有所有者能和主助理说话）


def owner_voice(state: Path) -> Dict[str, Any]:
    """语音录音逐条归类：每条录音一份记录（``<id>.json``）和音频（``<id>.audio``）。``scope`` 是 ``main``
    的是主助理私聊里的（只有所有者能发），连同索引带走；``team`` 且在团队频道里的留下。认不出的列进 ``unsure``。"""
    directory = state / "voice"
    found: Dict[str, Any] = {"files": [], "stays": 0, "unsure": []}
    if directory.is_symlink():
        raise PrivateSpaceError("语音目录被换成了链接，不导出")
    if not directory.is_dir():
        return found
    names = {path.name for path in directory.iterdir()}
    for path in sorted(directory.iterdir()):
        name = path.name
        if name.startswith(".") and (name.endswith(".tmp") or name == ".lock"):
            continue
        if path.is_symlink() or not path.is_file():
            found["unsure"].append(f"voice/{name}")
        elif name == _VOICE_INDEX:
            found["files"].append(path)
        elif name.endswith(".audio"):
            if f"{name[:-6]}.json" not in names:
                found["unsure"].append(f"voice/{name}")
        elif not name.endswith(".json"):
            found["unsure"].append(f"voice/{name}")
        else:
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                record = None
            audio = directory / f"{name[:-5]}.audio"
            if not isinstance(record, dict) or record.get("id") != name[:-5]:
                found["unsure"].append(f"voice/{name}")
            elif record.get("scope") == "main":
                found["files"].append(path)
                if audio.is_file() and not audio.is_symlink():
                    found["files"].append(audio)
            elif record.get("scope") == "team" and is_team_channel(str(record.get("channel") or "")):
                found["stays"] += 1
            else:
                found["unsure"].append(f"voice/{name}")
    return found


def owner_dm_attachments(state: Path, owner_dms: set) -> Dict[str, Any]:
    """私信附件逐个归类：所有者和成员之间私信里的（``owner_dms``）带走，团队频道里的、成员之间私信里的数个数。

    认不出的列进 ``unsure``：索引读不了、索引里没有的文件、链接、不认识的对话（比如和 agent 的私聊）。"""
    directory = state / "members" / "channel_attachments"
    found: Dict[str, Any] = {"records": [], "files": [], "stays": 0, "unsure": []}
    if directory.is_symlink() or (state / "members").is_symlink():
        raise PrivateSpaceError("附件目录被换成了链接，不导出，免得交出去的私信不全")
    if not directory.is_dir():
        return found
    index = directory / "index.json"
    items: Any = None
    if index.is_file() and not index.is_symlink():
        try:
            raw = json.loads(index.read_text(encoding="utf-8"))
            items = raw.get("items") if isinstance(raw, dict) else None
        except (OSError, ValueError):
            items = None
    elif not index.exists():
        items = {}
    if not isinstance(items, dict):
        found["unsure"].append("members/channel_attachments/index.json")
        items = {}
    for path in sorted(directory.iterdir()):
        name = f"members/channel_attachments/{path.name}"
        if path.name in {"index.json", ".lock"}:
            continue
        entry = items.get(path.name[:-4]) if path.name.endswith(".bin") else None
        channel = entry.get("channel_id") if isinstance(entry, dict) else None
        if path.is_symlink() or not path.is_file() or not isinstance(channel, str) or entry.get("id") != path.name[:-4]:
            found["unsure"].append(name)
        elif channel in owner_dms:
            found["records"].append(entry)
            found["files"].append(path)
        elif is_team_channel(channel) or is_person_dm(channel):
            found["stays"] += 1
        else:
            found["unsure"].append(name)
    return found


def owner_context_proposals(state: Path) -> Dict[str, Any]:
    """团队背景提议逐条归类：所有者私聊里让 agent 提的（没有发起成员，也不是从频道里来的）带走；
    频道里来的、成员发起的数个数。文件读不了、发起人写坏的列进 ``unsure``。"""
    path = state / "members" / "context_proposals.json"
    found: Dict[str, Any] = {"records": [], "stays": 0, "unsure": []}
    if path.is_symlink() or (state / "members").is_symlink():
        raise PrivateSpaceError("团队背景提议被换成了链接，不导出")
    if not path.exists():
        return found
    try:
        proposals = json.loads(path.read_text(encoding="utf-8")).get("proposals")
    except (OSError, ValueError, AttributeError):
        proposals = None
    if not isinstance(proposals, list):
        found["unsure"].append("members/context_proposals.json")
        return found
    for item in proposals:
        initiator = item.get("initiator") if isinstance(item, dict) else ""
        if not isinstance(item, dict) or not (initiator is None or is_member_id(initiator)):
            found["unsure"].append(f"members/context_proposals.json#{item.get('id') if isinstance(item, dict) else '?'}")
        elif initiator is None and not item.get("source"):
            found["records"].append(item)
        else:
            found["stays"] += 1
    return found


_UNREADABLE = object()


def _staff_json(state: Path, name: str, what: str) -> Any:
    """读 ``staff/<name>``：没有返回 None，读不了返回 ``_UNREADABLE``；目录或文件被换成链接直接拒绝。"""
    path = state / "staff" / name
    if (state / "staff").is_symlink() or path.is_symlink():
        raise PrivateSpaceError(f"{what}被换成了链接，不导出")
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _UNREADABLE


def owner_routines(state: Path) -> Dict[str, Any]:
    """例行工作逐条归类：没有发起人的是所有者建的，带走；发起人是成员的留下；发起人写坏的列进 ``unsure``。"""
    found: Dict[str, Any] = {"records": [], "stays": 0, "unsure": []}
    value = _staff_json(state, "routines.json", "例行工作")
    if value is None:
        return found
    routines = value.get("routines") if isinstance(value, dict) else None
    if not isinstance(routines, list):
        found["unsure"].append("staff/routines.json")
        return found
    for item in routines:
        initiator = item.get("initiator") if isinstance(item, dict) else ""
        if not isinstance(item, dict) or not (initiator is None or is_member_id(initiator)):
            found["unsure"].append(f"staff/routines.json#{item.get('id') if isinstance(item, dict) else '?'}")
        elif initiator is None:
            found["records"].append(item)
        else:
            found["stays"] += 1
    return found


_CLI_OWNER = "owner"                # cli_sessions.owner_key：所有者是 owner，成员是 member:<id>


def owner_cli_sessions(state: Path) -> Dict[str, Any]:
    """本机 Claude Code agent 的会话指针逐条归类：键是 ``<agent>\\0<发起人>``。所有者的带走，成员的留下，
    认不出的列进 ``unsure``。会话正文在 CLI 自己的目录里（家外面），这里只有指针。"""
    found: Dict[str, Any] = {"records": {}, "stays": 0, "unsure": []}
    value = _staff_json(state, "cli_sessions.json", "Claude Code 会话")
    if value is None:
        return found
    if not isinstance(value, dict):
        found["unsure"].append("staff/cli_sessions.json")
        return found
    for key, item in value.items():
        agent, sep, who = key.partition("\0")
        if not sep or not agent:
            found["unsure"].append(f"staff/cli_sessions.json#{agent or '?'}")
        elif who == _CLI_OWNER:
            found["records"][key] = item
        elif who.startswith("member:") and is_member_id(who[len("member:"):]):
            found["stays"] += 1
        else:
            found["unsure"].append(f"staff/cli_sessions.json#{agent}")
    return found


_CALENDAR_OWNER = "owner"           # private_calendar.PrivateCalendar 给所有者记的 principal


def owner_calendar(state: Path) -> Dict[str, Any]:
    """日程逐条归类：所有者的日程和重复日程的例外带走，成员的（``member:<id>``）数个数，别的列进 ``unsure``。"""
    path = state / "calendar.sqlite3"
    found: Dict[str, Any] = {"events": [], "exceptions": [], "stays": 0, "unsure": []}
    if path.is_symlink():
        raise PrivateSpaceError("日程被换成了链接，不导出")
    if not path.exists():
        return found
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "events" not in tables:
                return found
            for principal, event_id, content in conn.execute(
                    "SELECT principal, id, content FROM events ORDER BY principal, start, id"):
                if principal == _CALENDAR_OWNER:
                    found["events"].append({"id": event_id, "content": json.loads(content)})
                elif isinstance(principal, str) and principal.startswith("member:") and is_member_id(principal[7:]):
                    found["stays"] += 1
                else:
                    found["unsure"].append(f"calendar.sqlite3#{principal}/{event_id}")
            if "series_exceptions" in tables:
                found["exceptions"] = [
                    {"series_id": series, "original_day": day, "event_id": event}
                    for series, day, event in conn.execute(
                        "SELECT series_id, original_day, event_id FROM series_exceptions WHERE principal = ?"
                        " ORDER BY series_id, original_day", (_CALENDAR_OWNER,))]
    except (sqlite3.Error, ValueError):
        return {"events": [], "exceptions": [], "stays": 0, "unsure": ["calendar.sqlite3"]}
    return found


def owner_avatar(state: Path, owner_id: str) -> Dict[str, Any]:
    """头像按人一个文件（``<人的 id>.image``）：所有者的带走，别人的留下；链接和不认识的文件列进 ``unsure``。"""
    directory = state / "profile-avatars"
    found: Dict[str, Any] = {"files": [], "stays": 0, "unsure": []}
    if directory.is_symlink():
        raise PrivateSpaceError("头像目录被换成了链接，不导出")
    if not directory.is_dir():
        return found
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_file() or not path.name.endswith(".image"):
            found["unsure"].append(f"profile-avatars/{path.name}")
        elif path.name == f"{owner_id}.image":
            found["files"].append(path)
        else:
            found["stays"] += 1
    return found


def owner_preferences(state: Path, owner_id: str) -> Dict[str, Any]:
    """界面偏好：所有者那一行（侧栏、语言、用户名、时区、状态）和登记在他名下的用户名带走，别人的和团队图留下。"""
    path = state / "app_prefs.json"
    found: Dict[str, Any] = {"person": None, "handles": [], "unsure": []}
    if path.is_symlink():
        raise PrivateSpaceError("界面偏好被换成了链接，不导出")
    if not path.exists():
        return found
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    people = data.get("people") if isinstance(data, dict) else None
    handles = data.get("handleOwners", {}) if isinstance(data, dict) else None
    if not isinstance(people, dict) or not isinstance(handles, dict):
        found["unsure"].append("app_prefs.json")
        return found
    found["person"] = people.get(owner_id)
    found["handles"] = sorted(handle for handle, who in handles.items() if who == owner_id)
    return found


def _owner_files(state: Path) -> tuple:
    files: List[Path] = []
    skipped: List[str] = []
    names = [n for n, (kind, _) in CATALOG.items() if kind == OWNER]
    names += [f"{parent}/{n}" for parent, entries in SPLITS.items() for n, (kind, _) in entries.items() if kind == OWNER]
    for name in sorted(names):
        top = state / name
        if top.is_symlink() or (top.parent != state and top.parent.is_symlink()):
            if os.path.lexists(top):
                skipped.append(name)
            continue
        if top.is_file():
            files.append(top)
            continue
        if not top.is_dir():
            continue
        for path in sorted(top.rglob("*")):
            if path.is_symlink() or any(parent.is_symlink() for parent in path.relative_to(state).parents
                                        if str(parent) != "."):
                skipped.append(path.relative_to(state).as_posix())
            elif path.is_file():
                files.append(path)
    return files, skipped


def _add_json(archive: tarfile.TarFile, name: str, value: Any) -> None:
    data = json.dumps(value, ensure_ascii=False, indent=1).encode("utf-8")
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = len(data), int(time.time()), 0o600
    archive.addfile(info, io.BytesIO(data))


def export_owner_space(root: str, destination: str) -> Dict[str, Any]:
    """把所有者私人的各项打成一个包（还不存在的 .tar.gz），交给他本人。要先停服务。

    只带 ``owner`` 一类；``mixed`` 与清单外的项不带，在清单里如实列出，留给后面逐条拆开。符号链接一律不带。"""
    try:
        with home_maintenance(root, require_stopped=True):
            return _export(root, destination)
    except (HomeIdentityError, HomeMaintenanceError) as error:
        raise PrivateSpaceError("导出前无法确认服务已停止") from error


def _export(root: str, destination: str) -> Dict[str, Any]:
    state = state_dir(root)
    if not state.is_dir():
        raise PrivateSpaceError("这里还没有家")
    target = Path(destination)
    if not target.name.endswith(".tar.gz"):
        raise PrivateSpaceError("导出包的文件名要以 .tar.gz 结尾")
    if os.path.lexists(target):
        raise PrivateSpaceError("目标文件已经存在，换个名字")
    if target.resolve().is_relative_to(state.resolve()):
        raise PrivateSpaceError("导出包不能放在家的状态目录里")
    files, skipped = _owner_files(state)
    files += _owner_inbox_files(state)
    tasks = owner_tasks(state)
    files += tasks["files"]
    voice = owner_voice(state)
    files += voice["files"]
    assistant = owner_assistant(state)
    try:
        dms = owner_person_dms(state)
    except sqlite3.Error as error:
        raise PrivateSpaceError("频道记录读不了，没法导出私信") from error
    attachments = owner_dm_attachments(state, {talk["channel"] for talk in dms})
    files += attachments["files"]
    proposals = owner_context_proposals(state)
    routines = owner_routines(state)
    cli_sessions = owner_cli_sessions(state)
    owner_id = workspace_owner_id(root)
    calendar = owner_calendar(state)
    avatar = owner_avatar(state, owner_id)
    files += avatar["files"]
    preferences = owner_preferences(state, owner_id)
    present = inventory(root)
    manifest = {
        "format": FORMAT, "version": VERSION, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": len(files), "bytes": sum(path.stat().st_size for path in files),
        "included": present[OWNER], "skipped_links": skipped,
        "person_dms": {"conversations": len(dms), "messages": sum(len(talk["messages"]) for talk in dms),
                       "attachments": len(attachments["records"])},
        "tasks": {"owner": len(tasks["records"]), "member": tasks[MEMBER], "team": tasks[TEAM]},
        "context_proposals": len(proposals["records"]),
        "routines": len(routines["records"]), "cli_sessions": len(cli_sessions["records"]),
        "calendar": {"events": len(calendar["events"]), "exceptions": len(calendar["exceptions"])},
        "avatar": bool(avatar["files"]),
        "preferences": preferences["person"] is not None or bool(preferences["handles"]),
        "not_included": {"mixed": present[MIXED], "unclassified": present["unclassified"],
                         "credentials_revoked_at_handover": present[CREDENTIAL],
                         "tasks_unsure": tasks["unsure"], "voice_unsure": voice["unsure"],
                         "assistant_unsure": assistant["unsure"],
                         "attachments_unsure": attachments["unsure"],
                         "context_proposals_unsure": proposals["unsure"],
                         "routines_unsure": routines["unsure"], "cli_sessions_unsure": cli_sessions["unsure"],
                         "calendar_unsure": calendar["unsure"], "avatars_unsure": avatar["unsure"],
                         "preferences_unsure": preferences["unsure"]},
    }
    try:
        with private_archive(target) as output, tarfile.open(fileobj=output, mode="w:gz") as archive:
            _add_json(archive, "manifest.json", manifest)
            _add_json(archive, "person-dms.json", {"conversations": dms, "attachments": attachments["records"]})
            _add_json(archive, "context-proposals.json", {"proposals": proposals["records"]})
            _add_json(archive, "assistant.json", {"settings": assistant["settings"]})
            _add_json(archive, "routines.json", {"routines": routines["records"]})
            _add_json(archive, "cli-sessions.json", {"sessions": cli_sessions["records"]})
            _add_json(archive, "calendar.json", {"events": calendar["events"], "exceptions": calendar["exceptions"]})
            _add_json(archive, "preferences.json", {"person": preferences["person"], "handles": preferences["handles"]})
            for path in files:
                add_regular_file(archive, path, f".vortoone/{PurePosixPath(path.relative_to(state).as_posix())}")
    except FileExistsError as error:
        raise PrivateSpaceError("目标文件已经存在，换个名字") from error
    except (OSError, ValueError) as error:
        raise PrivateSpaceError("导出失败") from error
    return {**manifest, "path": str(target)}


# ── 清除（第 6 节第 5 项的第一部分）──────────────────────────────────────────────

def _unsure(root: str, state: Path) -> List[str]:
    """拆分时认不出的项。有一项，清除就不动手：认不出的不能当成「不是所有者的」留下，也不能当成「是」删掉。"""
    present = inventory(root)
    found = list(present[MIXED]) + list(present["unclassified"])
    found += owner_tasks(state)["unsure"] + owner_voice(state)["unsure"]
    owner_id = workspace_owner_id(root)
    found += owner_avatar(state, owner_id)["unsure"] + owner_preferences(state, owner_id)["unsure"]
    found += owner_context_proposals(state)["unsure"] + owner_calendar(state)["unsure"]
    found += owner_routines(state)["unsure"] + owner_cli_sessions(state)["unsure"] + owner_assistant(state)["unsure"]
    try:
        channels = {talk["channel"] for talk in owner_person_dms(state)}
    except sqlite3.Error:
        return found + ["members/channel-messages.sqlite3"]
    return found + owner_dm_attachments(state, channels)["unsure"]


def _whole_entries(state: Path) -> List[str]:
    """整项要删的：所有者的、凭据。拆开目录下面的所有者项写成 ``logs/notices.jsonl``。"""
    names = [n for n, (kind, _) in CATALOG.items() if kind in (OWNER, CREDENTIAL)]
    names += [f"{parent}/{n}" for parent, entries in SPLITS.items() for n, (kind, _) in entries.items() if kind == OWNER]
    return sorted(name for name in names if os.path.lexists(state / name))


def _inside(state: Path, path: Path) -> bool:
    """路径的每一级上层都在家里、都不是链接（链接本身可以删，删的是链接不是它指向的东西）。"""
    relative = path.relative_to(state)
    return all(not (state / parent).is_symlink() for parent in relative.parents if str(parent) != ".")


def _remove(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        path.unlink()
    else:
        shutil.rmtree(path)


def _clear(root: str) -> Dict[str, Any]:
    state = state_dir(root)
    if not state.is_dir() or state.is_symlink():
        raise PrivateSpaceError("这里还没有家")
    unsure = _unsure(root, state)
    if unsure:
        raise PrivateSpaceError("还有认不出归谁的项，不清除：" + "、".join(unsure[:10]))
    entries = _whole_entries(state)
    tasks = owner_tasks(state)
    rows = tasks["files"] + owner_voice(state)["files"] + owner_avatar(state, workspace_owner_id(root))["files"]
    rows += _owner_inbox_files(state)
    targets = [state / name for name in entries] + rows
    outside = [path.relative_to(state).as_posix() for path in targets if not _inside(state, path)]
    if outside:
        raise PrivateSpaceError("要删的东西有一层是链接，确定不了删的是家里的：" + "、".join(outside[:10]))
    rows_cleared = _clear_rows(root, state)
    for path in targets:
        if os.path.lexists(path):
            _remove(path)
    outputs = state / "tasks" / "outputs"
    for path in tasks["records"]:
        folder = outputs / path.name[:-5]
        if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
            folder.rmdir()
    return {"entries": entries, "files": len(rows), "rows": rows_cleared}


def _rewrite_json(path: Path, value: Any) -> None:
    """原地换掉一个 JSON 文件：同目录临时文件写好再替换，权限不变。"""
    mode = path.stat().st_mode & 0o777
    temporary = path.with_name(f".{path.name}.{os.getpid()}.clear.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=1)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _clear_rows(root: str, state: Path) -> Dict[str, int]:
    """共用文件里所有者的那几条删掉，别人的原样留下。前面已经确认过没有拿不准的。"""
    owner_id = workspace_owner_id(root)
    cleared: Dict[str, int] = {}

    channels = sorted({talk["channel"] for talk in owner_person_dms(state)})
    attachments = owner_dm_attachments(state, set(channels))
    if channels:
        with closing(sqlite3.connect(state / "members" / "channel-messages.sqlite3")) as conn:
            conn.execute("PRAGMA foreign_keys = ON")       # 表情、置顶、共识跟着消息一起删
            with conn:
                for channel in channels:
                    for table in ("messages", "read_markers", "channel_mutes", "person_direct_messages"):
                        conn.execute(f"DELETE FROM {table} WHERE channel = ?", (channel,))
    cleared["person_dms"] = len(channels)
    if attachments["records"]:
        index = state / "members" / "channel_attachments" / "index.json"
        value = _load_json(index)
        for record in attachments["records"]:
            value["items"].pop(record["id"], None)
        _rewrite_json(index, value)
        for path in attachments["files"]:
            path.unlink()
    cleared["attachments"] = len(attachments["records"])

    proposals = owner_context_proposals(state)["records"]
    if proposals:
        path = state / "members" / "context_proposals.json"
        value = _load_json(path)
        value["proposals"] = [item for item in value["proposals"] if item not in proposals]   # 按整条记录比对
        _rewrite_json(path, value)
    cleared["context_proposals"] = len(proposals)

    calendar = owner_calendar(state)
    if calendar["events"] or calendar["exceptions"]:
        with closing(sqlite3.connect(state / "calendar.sqlite3")) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            with conn:
                conn.execute("DELETE FROM series_exceptions WHERE principal = ?", (_CALENDAR_OWNER,))
                conn.execute("DELETE FROM events WHERE principal = ?", (_CALENDAR_OWNER,))
    cleared["calendar_events"] = len(calendar["events"])

    preferences = owner_preferences(state, owner_id)
    if preferences["person"] is not None or preferences["handles"]:
        path = state / "app_prefs.json"
        value = _load_json(path)
        value["people"].pop(owner_id, None)
        for handle in preferences["handles"]:
            value["handleOwners"].pop(handle, None)
        _rewrite_json(path, value)
    cleared["preferences"] = int(preferences["person"] is not None) + len(preferences["handles"])

    routines = owner_routines(state)["records"]
    if routines:
        path = state / "staff" / "routines.json"
        value = _load_json(path)
        mine = {item["id"] for item in routines}
        value["routines"] = [item for item in value["routines"] if item.get("id") not in mine]
        _rewrite_json(path, value)
    cleared["routines"] = len(routines)

    sessions = owner_cli_sessions(state)["records"]
    if sessions:
        path = state / "staff" / "cli_sessions.json"
        value = _load_json(path)
        for key in sessions:
            value.pop(key, None)
        _rewrite_json(path, value)
    cleared["cli_sessions"] = len(sessions)

    settings = owner_assistant(state)["settings"]
    if settings:
        path = state / "assistant.json"
        value = _load_json(path)
        for key in settings:
            value.pop(key, None)
        _rewrite_json(path, value)
    cleared["assistant_settings"] = len(settings)
    return cleared


def clear_owner_space(root: str) -> Dict[str, Any]:
    """交接时从家里删掉所有者私人的东西和凭据（导出之后）。要先停服务。

    整项删 ``owner`` 与 ``credential`` 两类，再删按条拆出来的所有者文件（任务与交付、任务评审、主助理私聊的语音、
    头像、收件箱）；``team``、``machine`` 不动。有认不出的项、要删的东西有一层是链接，都不动手。
    共用文件里所有者的那几条（私信、日程、偏好……）在第二部分删。"""
    try:
        with home_maintenance(root, require_stopped=True):
            return _clear(root)
    except (HomeIdentityError, HomeMaintenanceError) as error:
        raise PrivateSpaceError("清除前无法确认服务已停止") from error
