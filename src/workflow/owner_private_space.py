"""所有者的个人空间：哪些是他私人的，转让前打包交给他本人（ADR-039 第 3 步，docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 4 节第 2 项）。

成员的私人助理各有自己的目录（``members/spaces/<成员 id>/``，ADR-032）；所有者的主助理用的是家的状态目录本身，
所以所有者私人的东西和团队的东西摆在同一层。这里给状态目录下的每一项归类：

- ``owner``：整项都是所有者私人的（主助理的会话与记忆、他的开发计划与检查点、个人 Codex……）。导出给他，交接时清掉；
- ``team``：团队的，原样留下，跟着座位归新所有者；
- ``machine``：绑在这台电脑、这个部署上的（锁、日志、配对、身份、密钥）。不导出；交接时由第 3 步作废或保留；
- ``mixed``：一项里既有所有者私人的、也有团队或成员的（任务台账、频道记录、审计……）。不整项导出，也不整项清掉；
  要逐条拆开，留给后面的 PR。拆开之前，交接按「还有没拆开的」拦下。

拿不准的一律归 ``mixed``。磁盘上出现清单里没有的项，记为 ``unclassified``，同样拦下，不猜。

导出只读：要先停服务（和搬家同一把维护锁），不改家里任何东西。
"""
from __future__ import annotations

import io
import json
import os
import tarfile
import time
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List

from src.utils.home_archive import add_regular_file, private_archive
from src.utils.home_maintenance import HomeMaintenanceError, home_maintenance
from src.utils.state_dir import state_dir
from src.workflow.home_identity import HomeIdentityError

OWNER, TEAM, MACHINE, MIXED = "owner", "team", "machine", "mixed"
FORMAT = "vortoone-owner-private-space"
VERSION = 1

_OWNER = {
    "sessions.db": "主助理的会话、消息与长期记忆（成员的在各自的个人空间里）",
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
}
_TEAM = {
    "board.sqlite3": "看板",
    "wiki": "Wiki",
    "workspace-branding": "空间的名字与 Logo",
    "feedback": "空间的反馈收件箱",
    "cron_state.json": "例行工作的排期状态",
    "products": "流水线产出物",
    "pipeline_runs": "流水线运行记录",
    "published_urls.json": "渠道数据",
    "signals_state.json": "信号采集状态",
}
_MACHINE = {
    ".gitignore": "状态目录自己的忽略清单",
    "runtime.lock": "运行锁",
    "logs": "日志",
    "worktrees": "git 工作副本",
    "worktree_bindings.json": "工作副本的路径绑定",
    "isolated_deliveries": "交付用的临时副本",
    "shadow.git": "影子仓库",
    "ai_apps": "AI 应用的连接（绑在这个地址上）",
    "workspaces": "AI 应用的工作区",
    "mobile-devices": "手机配对与设备钥匙",
    "phone_push.json": "所有者手机的推送登记",
    "connected-computers": "电脑授权",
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
    "harness_quotas.json": "外部 harness 的额度",
    "ops_heartbeats.json": "运维心跳",
    "moved.json": "搬走标记",
    "upgrade-notice.json": "升级提示",
}
_MIXED = {
    "members": "成员与身份组、频道记录（含所有者和 agent 的私聊）、成员个人空间、收件箱",
    "staff": "agent 与岗位登记（团队），以及所有者批准的提议",
    "tasks": "任务台账：所有者私聊里派的活、频道里的活、成员派的活都在这里",
    "audit.log": "审计：团队审计和所有者个人的操作记在一起",
    "audit-archive": "审计归档",
    "artifacts": "制品：可能来自私聊，也可能来自频道",
    "desktop-artifacts": "Desktop 制品",
    "artifact-trash": "制品回收站",
    "desktop-artifact-trash": "Desktop 制品回收站",
    "calendar.sqlite3": "日程：每个人一份私人日程",
    "profile-avatars": "每个人的头像",
    "app_prefs.json": "每个人的界面偏好",
    "notices.jsonl": "通知台账",
    "session_events": "会话事件（所有者和成员的会话都有）",
    "goals": "目标",
    "decisions.json": "任务里的决定",
    "followups.json": "跟进事项",
    "dispatches": "巡视派发记录",
    "runs": "运行记录",
    "duty": "值班记录",
    "projects": "登记的项目",
    "task_scans": "任务扫描",
    "task_reviews": "任务评审",
    "review_threads.json": "评审话题",
    "teams": "旧的任务小组",
    "states": "旧的状态记录",
    "voice": "语音",
    "settings.json": "外部 harness 的设置",
    "web_advanced_agents.json": "高级 agent 设置",
    # 用户手写的配置：影响整个家，也影响主助理
    "permissions.yaml": "权限配置", "hooks.yaml": "Hook 配置", "review-policy.yaml": "评审策略",
    "verify.yaml": "验证配置", "cron.yaml": "例行配置", "pipelines": "流水线配置", "skills": "技能",
    "commands": "命令", "agents": "自定义角色", "AGENTS.md": "agent 说明", "BACKLOG.md": "待办",
    "HEARTBEAT.md": "心跳说明",
}

CATALOG: Dict[str, tuple] = {
    **{name: (OWNER, why) for name, why in _OWNER.items()},
    **{name: (TEAM, why) for name, why in _TEAM.items()},
    **{name: (MACHINE, why) for name, why in _MACHINE.items()},
    **{name: (MIXED, why) for name, why in _MIXED.items()},
}


class PrivateSpaceError(ValueError):
    """导出做不了；消息给人看。"""


def classify(name: str) -> str | None:
    """状态目录下一项的归类；清单里没有的返回 None。锁文件一律算机器上的。"""
    found = CATALOG.get(name.rstrip("/"))
    if found is not None:
        return found[0]
    return MACHINE if name.endswith(".lock") else None


def inventory(root: str) -> Dict[str, List[str]]:
    """磁盘上现有的各项，按归类列出（只看状态目录第一层，不读内容）。"""
    found: Dict[str, List[str]] = {OWNER: [], TEAM: [], MACHINE: [], MIXED: [], "unclassified": []}
    state = state_dir(root)
    if not state.is_dir():
        return found
    for path in sorted(state.iterdir()):
        found[classify(path.name) or "unclassified"].append(path.name)
    return found


def _owner_files(state: Path) -> tuple:
    files: List[Path] = []
    skipped: List[str] = []
    for name in sorted(n for n, (kind, _) in CATALOG.items() if kind == OWNER):
        top = state / name
        if top.is_symlink():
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
    present = inventory(root)
    manifest = {
        "format": FORMAT, "version": VERSION, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": len(files), "bytes": sum(path.stat().st_size for path in files),
        "included": present[OWNER], "skipped_links": skipped,
        "not_included": {"mixed": present[MIXED], "unclassified": present["unclassified"]},
    }
    try:
        with private_archive(target) as output, tarfile.open(fileobj=output, mode="w:gz") as archive:
            data = json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8")
            info = tarfile.TarInfo("manifest.json")
            info.size, info.mtime, info.mode = len(data), int(time.time()), 0o600
            archive.addfile(info, io.BytesIO(data))
            for path in files:
                add_regular_file(archive, path, f".vortoone/{PurePosixPath(path.relative_to(state).as_posix())}")
    except FileExistsError as error:
        raise PrivateSpaceError("目标文件已经存在，换个名字") from error
    except (OSError, ValueError) as error:
        raise PrivateSpaceError("导出失败") from error
    return {**manifest, "path": str(target)}
