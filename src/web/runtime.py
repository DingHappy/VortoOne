"""HTTP/Desktop binding for the shared Runtime lifecycle."""
import asyncio
import contextlib
import logging
import os
from contextlib import asynccontextmanager


_SERVICES = None
_HANDOFF_STATUSES = {"done", "failed", "cancelled", "paused", "interrupted"}


def get_services():
    """Bind one Runtime to the launcher workspace; never redirect its ledger via cwd."""
    global _SERVICES
    if _SERVICES is None:
        from src.gateway.runtime import RuntimeServices
        root = os.getcwd()

        def on_update(task):
            from src.workflow.workbench.goals import sync_goal_from_task
            from src.workflow.tasks.worktree_sessions import task_session_view
            from src.web import task_events
            try:
                sync_goal_from_task(root, task)
            except Exception:  # Goal projection cannot fail the executing task.
                pass
            view = task_session_view(root, task)
            task_events.broadcast_task_update(view)
            if task.owner_session and task.status in _HANDOFF_STATUSES:
                task_events.publish_task_handoff(task.owner_session, view)

        _SERVICES = RuntimeServices(root,
                                    on_update=on_update)
    return _SERVICES


ACCOUNT_DELETION_SWEEP_SECONDS = 3600


async def _finish_account_deletions(root: str, stop: asyncio.Event) -> None:
    """注销到期的成员账号真正移出这个家。失败只记日志，下一轮再试。"""
    from src.web import app_members
    while not stop.is_set():
        try:
            await asyncio.to_thread(app_members.finish_due_deletions, root)
        except Exception:  # noqa: BLE001 —— 读不出账号文件之类：不挡服务
            logging.getLogger(__name__).warning("注销到期的账号没能移出", exc_info=True)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=ACCOUNT_DELETION_SWEEP_SECONDS)


def _collect_unread_by_subject(root: str, issuer: str) -> dict[str, int]:
    """统计本空间所有者及各已绑定成员的未读总数，供瘦登录平台在多空间切换器展示实时红点。"""
    from src.agents.principal import MEMBER, OWNER, Principal
    from src.gateway.platform_client import active_external_member_map, owner_external_subject
    from src.web import app_channels, app_notice_inbox, app_views

    ch_service = app_channels.channels(root)
    result: dict[str, int] = {}

    def _count_for(actor: Principal, member_id: str | None) -> int:
        unread = sum(int(row.get("unreadCount") or 0) for row in ch_service.list(actor) if not row.get("muted"))
        unread += int(ch_service.unread_thread_count(actor) or 0)
        notices = (
            app_notice_inbox.count(root, member_id=member_id)
            if member_id
            else app_notice_inbox.count(root)
        )
        return max(0, unread + int(notices.get("unread") or 0))

    owner_sub = owner_external_subject(root, issuer)
    if owner_sub:
        with contextlib.suppress(Exception):
            result[owner_sub] = _count_for(Principal(OWNER, app_views.owner_id(root), root), None)

    for member_id, sub in active_external_member_map(root, issuer).items():
        with contextlib.suppress(Exception):
            result[sub] = _count_for(Principal(MEMBER, member_id, root), member_id)
    return result


def _prepare_secrets(root: str) -> None:
    """启动时准备凭据加密；主密钥不在、不对或建不出来，记一条通知给所有者（凭据此时读不出来，不会被覆盖）。"""
    from src.utils import secret_box
    try:
        state = secret_box.prepare(root)
    except Exception as error:  # noqa: BLE001 —— 加密准备失败不能拦住服务启动；凭据照旧按读不出来处理
        state = {"state": "error", "problem": f"{type(error).__name__}: {error}"[:300]}
    if state["state"] in ("off", "on") and not state.get("problem"):
        return
    from src.scheduling import notices
    notices.record_notice(root, "🔴 凭据加密出了问题：" + (state.get("problem") or state["state"])
                          + "。模型密钥、邮箱授权码等凭据现在读不出来，也没有被覆盖。找得回原来的主密钥，就放回去后重启服务；"
                          "找不回来，在 Desktop「设置 → 存储」里把读不出来的凭据挪开后重新填（服务器上也可以运行 "
                          "vortoone-runtime secrets-reset）。见 docs/CREDENTIAL_ENCRYPTION.md。", source="ops:secrets")


@asynccontextmanager
async def runtime_lifespan():
    from src.gateway.runtime import runtime_lifespan as host
    from src.web.routers.tasks import get_runner, scheduler_loop
    from src.web.routers.realtime import session_actors
    # 所有者在新界面里加的模型端点：在恢复任务、接 IM 之前登记。晚了的话，恢复的任务会找不到它点名的端点，
    # 先建好的会话也会拿着服务配置的默认端点。
    from src.web.app_credentials import apply as apply_credentials
    # 凭据加密（docs/CREDENTIAL_ENCRYPTION.md）：在读任何凭据之前，需要时生成主密钥、把明文凭据加密
    _prepare_secrets(os.getcwd())
    apply_credentials(os.getcwd())
    async with host(os.getcwd(), runner=get_runner(), scheduler=scheduler_loop,
                    session_actors=session_actors()):
        from src.gateway.workspace_scope import GENERAL, current_workspace_scope
        from src.scheduling.assistant_watch import watch_enabled, watch_loop
        watch, stop = None, asyncio.Event()
        # 有通知通道的常驻助理（General）：跟进派出去的活、推送变化、早晚汇报
        if current_workspace_scope() == GENERAL and watch_enabled():
            watch = asyncio.create_task(watch_loop(os.getcwd(), stop))
        # 成员注销自己的账号，7 天到期后真正移出：启动时一次，之后每小时一次
        deletions = asyncio.create_task(_finish_account_deletions(os.getcwd(), stop))
        # 异地备份（docs/OFFSITE_BACKUP.md）：没配就什么都不做；不依赖 IM，结果进运维心跳与通知
        from src.scheduling.offsite_duty import offsite_loop
        offsite = asyncio.create_task(offsite_loop(os.getcwd(), stop))
        # 已对接瘦登录平台时周期上报在线心跳、未读数并对账成员目录（未对接时为静默空操作）
        from src.gateway.platform_client import platform_heartbeat_loop
        platform_hb = asyncio.create_task(
            platform_heartbeat_loop(
                os.getcwd(),
                stop,
                unread_by_subject_provider=_collect_unread_by_subject,
            )
        )
        # 常驻 agent 的调度（只在通用工作区装配）
        general, continuations, seat_waits = current_workspace_scope() == GENERAL, None, None
        if general:
            from src.scheduling.task_notices import notify_transition
            root = os.getcwd()
            from src.scheduling.staff_runner import set_staff_service
            from src.web import app_channel_agents, app_channel_relays, app_missions

            def staff_update(task):
                from src.workflow.tasks.tasks import is_private_managed_codex
                if is_private_managed_codex(task):
                    return
                notify_transition(root, task)
                app_channel_agents.on_update(root, task)       # 频道里的事结束了：在话题里交回
                app_missions.on_update(root, task)             # Mission 的一步结束了：交回，再接着做或停下
            set_staff_service(root, get_runner(), on_update=staff_update)
            try:
                await asyncio.to_thread(app_channel_agents.sweep, root)    # 重启前结束、还没交回的补上
            except Exception:  # noqa: BLE001 —— 补发失败不挡服务启动
                logging.getLogger(__name__).warning("频道回答补发失败", exc_info=True)
            continuations = asyncio.create_task(app_channel_relays.sweep(root))
            # 频道里额度用完的事：启动补一次换席位，之后到点叫醒挂起的（ADR-038 第 5 步）
            from src.web import app_seat_handover
            seat_waits = asyncio.create_task(app_seat_handover.run_loop(root, stop))
            try:
                await app_missions.sweep(root)                 # Mission 重启前结束、还没处理的一步
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).warning("Mission 补收尾失败", exc_info=True)
            try:
                from src.web import app_discussions
                await app_discussions.sweep(root)              # 研讨重启前结束、还没处理的一步（ADR-038 第 6 步）
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).warning("研讨补收尾失败", exc_info=True)
            # 完整能力的 agent 用主助理那一套工具（装配在会话层，下层不反向导入）
            from src.agents.staff import set_full_toolset
            from src.web.agent_toolset import main_assistant_toolset
            set_full_toolset(main_assistant_toolset)
            from src.agents.staff import set_wiki_tools
            from src.web.wiki_agent_tools import build_wiki_tools
            set_wiki_tools(build_wiki_tools)
        from src.gateway import desktop_workspaces, official_relay
        from src.workflow import desktop_setup
        try:
            if general and desktop_setup.enabled():
                official_relay.home(os.getcwd()).resume()
                try:
                    desktop_workspaces.directory(os.getcwd()).resume()
                except (OSError, ValueError):
                    pass
            yield
        finally:
            await desktop_workspaces.shutdown()
            await official_relay.shutdown()
            from src.workflow.staff.codex_external_shared import disconnect as disconnect_shared_codex
            from src.workflow.staff.codex_session_control import shutdown
            await disconnect_shared_codex()
            await shutdown()
            if general:
                from src.scheduling.staff_runner import set_staff_service
                set_staff_service(os.getcwd())
                from src.agents.staff import set_full_toolset, set_wiki_tools
                set_full_toolset(None)
                set_wiki_tools(None)
            stop.set()
            from src.gateway.remote_access import stop_all_tunnels
            stop_all_tunnels()
            for task in (watch, deletions, offsite, continuations, platform_hb, seat_waits):
                if task is not None:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
