"""HTTP/Desktop binding for the shared Runtime lifecycle."""
import asyncio
import contextlib
import logging
import os
from contextlib import asynccontextmanager


_SERVICES = None
_HANDOFF_STATUSES = {"done", "failed", "cancelled", "paused", "interrupted"}


def make_development_worker(root):
    from src.agents.main_agent import build_dev_tools
    from src.agents.dev_plan import load_plan
    from src.workflow.tasks.development_worker import execute_development
    from src.web.task_dispatch import get_development_questions

    async def worker(task, on_progress):
        return await execute_development(
            root, task, on_progress, build_tools=build_dev_tools, load_plan=load_plan,
            questions_factory=lambda: get_development_questions(root))
    return worker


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
            from src.web.task_dispatch import observe_dependency_change
            try:
                sync_goal_from_task(root, task)
            except Exception:  # Goal projection cannot fail the executing task.
                pass
            view = task_session_view(root, task)
            task_events.broadcast_task_update(view)
            if task.owner_session and task.status in _HANDOFF_STATUSES:
                task_events.publish_task_handoff(task.owner_session, view)
            observe_dependency_change(root, task)

        _SERVICES = RuntimeServices(root, development_worker=make_development_worker(root),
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


@asynccontextmanager
async def runtime_lifespan():
    from src.gateway.runtime import runtime_lifespan as host
    from src.web.routers.tasks import get_runner, scheduler_loop, register_im_worker
    from src.web.task_dispatch import get_dispatch_service
    from src.web.routers.runs import get_run_manager
    from src.web.routers.terminals import get_terminal_manager
    from src.web.routers.realtime import session_actors
    # 所有者在新界面里加的模型端点：在恢复任务、接 IM 之前登记。晚了的话，恢复的任务会找不到它点名的端点，
    # 先建好的会话也会拿着服务配置的默认端点。
    from src.web.app_credentials import apply as apply_credentials
    apply_credentials(os.getcwd())
    async with host(os.getcwd(), runner=get_runner(), scheduler=scheduler_loop,
                    audit_dependencies=lambda: get_dispatch_service().audit_dependencies(),
                    make_run_manager=get_run_manager, make_terminal_manager=get_terminal_manager,
                    register_im_worker=register_im_worker, session_actors=session_actors()):
        from src.gateway.workspace_scope import GENERAL, current_workspace_scope
        from src.scheduling.assistant_watch import watch_enabled, watch_loop
        watch, stop = None, asyncio.Event()
        # 有通知通道的常驻助理（General）：跟进派出去的活、推送变化、早晚汇报
        if current_workspace_scope() == GENERAL and watch_enabled():
            watch = asyncio.create_task(watch_loop(os.getcwd(), stop))
        # Mac 上的本机引擎：Desktop 注入了常驻助理的地址和令牌，就看着 Codex、把进度报过去
        from src.scheduling.codex_observer import observe_loop, observer_enabled
        observer = asyncio.create_task(observe_loop(stop)) if observer_enabled() else None
        # 成员注销自己的账号，7 天到期后真正移出：启动时一次，之后每小时一次
        deletions = asyncio.create_task(_finish_account_deletions(os.getcwd(), stop))
        # 任务上下文（ADR-014）：常驻助理开的大任务，成员交回就叫醒协调人；启动时恢复被打断的回合
        team_runner, continuations = None, None
        if current_workspace_scope() == GENERAL:
            from src.scheduling.task_notices import notify_transition
            from src.scheduling.team_runner import TeamRunner, set_team_runner
            root = os.getcwd()
            team_runner = TeamRunner(root, get_runner(), on_update=lambda task: notify_transition(root, task))
            set_team_runner(team_runner)
            from src.scheduling.staff_runner import set_staff_service
            from src.web import app_channel_agents, app_channel_relays, app_missions

            def staff_update(task):
                notify_transition(root, task)
                app_channel_agents.on_update(root, task)       # 频道里的事结束了：在话题里交回
                app_missions.on_update(root, task)             # Mission 的一步结束了：交回，再接着做或停下
            set_staff_service(root, get_runner(), on_update=staff_update)
            try:
                await asyncio.to_thread(app_channel_agents.sweep, root)    # 重启前结束、还没交回的补上
            except Exception:  # noqa: BLE001 —— 补发失败不挡服务启动
                logging.getLogger(__name__).warning("频道回答补发失败", exc_info=True)
            continuations = asyncio.create_task(app_channel_relays.sweep(root))
            try:
                await app_missions.sweep(root)                 # Mission 重启前结束、还没处理的一步
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).warning("Mission 补收尾失败", exc_info=True)
            # 完整能力的 agent 用主助理那一套工具（装配在会话层，下层不反向导入）
            from src.agents.staff import set_full_toolset
            from src.web.agent_toolset import main_assistant_toolset
            set_full_toolset(main_assistant_toolset)
            from src.agents.staff import set_wiki_tools
            from src.web.wiki_agent_tools import build_wiki_tools
            set_wiki_tools(build_wiki_tools)
            try:
                await team_runner.recover()
            except Exception:  # noqa: BLE001 —— 恢复失败不挡住服务启动；坏掉的任务在列表里可见
                logging.getLogger(__name__).warning("任务上下文恢复失败", exc_info=True)
        try:
            yield
        finally:
            if team_runner is not None:
                from src.scheduling.team_runner import set_team_runner
                set_team_runner(None)
                from src.scheduling.staff_runner import set_staff_service
                set_staff_service(os.getcwd())
                from src.agents.staff import set_full_toolset, set_wiki_tools
                set_full_toolset(None)
                set_wiki_tools(None)
                await team_runner.close()
            stop.set()
            for task in (watch, observer, deletions, continuations):
                if task is not None:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
