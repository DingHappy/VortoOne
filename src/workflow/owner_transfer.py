"""所有者转让：``vortoone-runtime owner-handover``（ADR-039 第 3 步，docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 4 节、第 6 节第 5 项）。

只在服务器本机、服务停着的时候做，整个过程在一把维护锁里，顺序是：

1. 预检：还有以所有者身份在跑的事（例行工作、Mission、任务、电脑、没批完的批准）就不做；
2. 归类核对：还有认不出归谁的项（未归类、按条拆时拿不准的）就不做——认不出的既不能交出去也不能删；
3. 整个家先做一份备份（``home-backup``，含凭据，0600），出了问题能整个退回去；
4. 团队审计写一条「开始转让」，写不进就不做；
5. 导出所有者私人的东西，交给前任本人；
6. 从家里清掉所有者私人的东西和凭据；
7. 交出座位：撤所有者的手机、清所有者账号、收电脑权限、开给新所有者的认领链接、生成新的主人令牌；
8. 前任在频道里以所有者身份留下的发言、置顶、表情、确认的共识，改记到给他预留的成员标识下，不再显示成新所有者的；
9. 给前任发一份普通成员的邀请（只认他原来的邮箱，进「所有人」，不给管理员），预留的标识跟着邀请走，他接受后
   原来的发言归回他名下。座位已经交出去了，邀请发不出来不退回前面几步，如实报出来，新所有者之后可以自己再邀请；
10. 审计再写一条，只记类别和数量。

认领链接、新令牌、给前任的邀请链接都是密钥，只返回给调用方打在发起人的终端里，不进日志、不进审计。
``plan`` 是演练：只列出会做什么，什么都不改。
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from src.utils.home_maintenance import HomeMaintenanceError, home_maintenance
from src.utils.ids import workspace_owner_id
from src.workflow.home_identity import HomeIdentityError

INVITE_DAYS = 14


class HandoverError(RuntimeError):
    """不能转让，``details`` 里是原因。"""

    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.details = details or {}


def _checks(root: str) -> Dict[str, Any]:
    from src.workflow import owner_private_space as space
    from src.workflow.owner_handover import running_as_owner

    running = running_as_owner(root)
    state = space.state_dir(root)
    unsure = space._unsure(root, state) if state.is_dir() else ["这里还没有家"]
    return {"running": running, "unsure": unsure, "ready": running["clear"] and not unsure}


def plan(root: str) -> Dict[str, Any]:
    """演练：列出预检结果、会带走什么、会删什么、会作废什么。只读。"""
    from src.workflow import owner_private_space as space

    checks = _checks(root)
    present = space.inventory(root)
    return {"ready": checks["ready"], "running": checks["running"], "unsure": checks["unsure"],
            "export": present[space.OWNER], "rows": present[space.ROWS], "revoke": present[space.CREDENTIAL],
            "keep": {"team": len(present[space.TEAM]), "machine": len(present[space.MACHINE])},
            "seat": ["所有者账号", "所有者的手机", "电脑与本机浏览器证明", "主人令牌"]}


def _invite_former_owner(root: str, email: str, member_id: str) -> str:
    from src.agents.principal import OWNER, Principal
    from src.workflow.members.registry import MemberRegistry

    actor = Principal(OWNER, workspace_owner_id(root), root)
    _invitation, token = MemberRegistry(root).invite(actor, email=email, days=INVITE_DAYS, note="前任所有者",
                                                     member_id=member_id)
    return token


def _audit(root: str, operation: str, **details: Any) -> bool:
    from src.gateway.audit import append_audit

    return append_audit(root, {"category": "event", "operation": operation, "actor_kind": "owner",
                               "via": "owner-handover", **details}, durable=True)


def hand_over(root: str, *, export_to: str, backup_dir: str) -> Dict[str, Any]:
    """转让所有者。返回 ``claim``（给新所有者的认领令牌）、``token``（新的主人令牌）、``invite``（给前任的邀请令牌，
    他原来没有邮箱账号时为 None）和各步的数量。不能转让时报 ``HandoverError``，家里什么都没改。"""
    from src.workflow import owner_private_space as space
    from src.workflow.home_backup import BackupError, backup
    from src.workflow.members.channel_history import hand_over_authorship
    from src.workflow.members.owner_account import OwnerAccount
    from src.workflow.owner_seat import hand_over_seat

    if Path(export_to).resolve().is_relative_to(Path(backup_dir).resolve()):
        raise HandoverError("导出包不要放进备份目录：备份目录会按份数自动清理")
    try:
        with home_maintenance(root, require_stopped=True):
            checks = _checks(root)
            if not checks["ready"]:
                raise HandoverError("还不能转让", {"running": checks["running"], "unsure": checks["unsure"]})
            former = OwnerAccount(root).profile()
            try:
                saved = backup(root, backup_dir, reason="handover")
            except (BackupError, OSError) as error:
                raise HandoverError(f"备份没做成，没有转让：{error}") from error
            if not _audit(root, "所有者转让：开始"):
                raise HandoverError("团队审计写不进去，没有转让")
            exported = space._export(root, export_to)
            history_id = f"m_{uuid.uuid4().hex[:12]}"
            try:
                cleared = space._clear(root)
                seat = hand_over_seat(root)
                history = hand_over_authorship(space.state_dir(root) / "members" / "channel-messages.sqlite3",
                                               history_id)
            except Exception as error:
                raise HandoverError("转让做到一半停了，家已经备份，可以用 home-restore 整个退回去",
                                    {"backup": saved["path"], "export": exported["path"]}) from error
            invite, invite_error = None, None
            if former and former.get("email"):
                try:
                    invite = _invite_former_owner(root, former["email"], history_id)
                except (ValueError, OSError, PermissionError) as error:
                    invite_error = str(error)
            recorded = _audit(root, "所有者转让：完成", exported_files=exported["files"],
                              cleared_entries=len(cleared["entries"]), cleared_files=cleared["files"],
                              cleared_rows=cleared["rows"], phones_revoked=seat["phones_revoked"],
                              history_rekeyed=history, former_owner_invited=invite is not None)
    except space.PrivateSpaceError as error:
        raise HandoverError(str(error)) from error
    except (HomeIdentityError, HomeMaintenanceError) as error:
        raise HandoverError("无法确认服务已停止，没有转让") from error
    return {"claim": seat["claim"], "token": seat["token"], "invite": invite, "invite_error": invite_error,
            "backup": saved["path"], "export": exported["path"],
            "exported_files": exported["files"], "cleared": cleared, "history": history,
            "phones_revoked": seat["phones_revoked"],
            "audit_recorded": recorded}
