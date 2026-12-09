"""双 harness 协作流的后台执行与「等额度恢复后接着做」。

- ``spawn``：协作流在后台跑，界面看运行记录里的进度；关掉 Desktop 不影响它。
- 编码或审查引擎额度用完时，运行记录进入 ``waiting_quota``（副本里的改动存成检查点，副本本身清掉），
  ``run_loop`` 到预计恢复时间把它叫醒：先按额度台账确认真的恢复了、引擎还就绪、项目还登记着，
  再在新副本上恢复检查点接着做；没恢复就按新的刷新时间继续等，等满 24 小时停下（``interrupted``）。
- 等待状态全部写在磁盘上，服务重启后照样接着等；重启时正在跑的那次标成 ``interrupted``，
  做到一半的改动存成检查点，主人可以点「接着做」（可换引擎）。
- 自动接着做与主人当初发起时的权限一致：照样过项目校验与交叉审查，最后「推送并开 PR」仍要主人来点，
  无人值守的这段时间不会对外发布任何东西。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Coroutine, Dict, Optional

logger = logging.getLogger(__name__)

_MAX_SLEEP_SECONDS = 300.0
_tasks: Dict[str, "asyncio.Task[Any]"] = {}
_wake: Optional[asyncio.Event] = None


def poke() -> None:
    """有运行刚进入等额度：让唤醒循环重新算下一次醒来的时间。"""
    if _wake is not None:
        _wake.set()


def is_running(run_id: str) -> bool:
    task = _tasks.get(run_id)
    return task is not None and not task.done()


def spawn(workspace_root: str, run_id: str, coro: Coroutine[Any, Any, Any]) -> None:
    """在当前事件循环里后台跑一次协作流（或接着做的那一段）。"""
    task = asyncio.get_running_loop().create_task(coro)
    _tasks[run_id] = task

    def finished(done: "asyncio.Task[Any]") -> None:
        if _tasks.get(run_id) is done:
            _tasks.pop(run_id, None)
        if done.cancelled():
            return
        error = done.exception()
        if error is not None:
            logger.warning("后台协作流 %s 出错", run_id, exc_info=error)
            _mark_if_active(workspace_root, run_id, "failed", f"协作流出错：{type(error).__name__}: {str(error)[:300]}")

    task.add_done_callback(finished)


def _mark_if_active(workspace_root: str, run_id: str, stage: str, error: str) -> None:
    from src.agents import harness_routing

    def change(item: Dict[str, Any]) -> None:
        if item.get("stage") in harness_routing.ACTIVE_STAGES:
            item.update(stage=stage, ok=False, error=error)

    harness_routing.mutate_pipeline_run(workspace_root, run_id, change)


def _repo_root(project: str) -> str:
    """接着做之前重新核对项目还登记着（主人可能已经移除了它）。"""
    from src.workflow.staff.projects import target

    try:
        return str(target(project)["repo_root"])
    except ValueError as error:
        raise ValueError(f"项目「{project}」已经不在登记里，不能接着做") from error


async def resume(
    workspace_root: str,
    run_id: str,
    *,
    builder_harness_id: str = "",
    reviewer_harness_id: str = "",
    run_tests: Any = None,
) -> Dict[str, Any]:
    """接着做一条等额度/已中断的运行（可换引擎），在后台跑；返回认领后的运行记录。"""
    from src.agents import harness_routing
    from src.agents.harness_review import claim_dual_pipeline, drive_dual_pipeline

    if is_running(run_id):
        raise ValueError("这条协作流正在进行")
    record = harness_routing.get_pipeline_run(workspace_root, run_id)
    if record is None:
        raise ValueError("没有这条协作流记录")
    repo_root = await asyncio.to_thread(_repo_root, str(record.get("project") or ""))
    run, phase = claim_dual_pipeline(
        workspace_root, run_id, repo_root, builder_harness_id=builder_harness_id,
        reviewer_harness_id=reviewer_harness_id, run_tests=run_tests,
    )
    spawn(workspace_root, run_id, drive_dual_pipeline(run, phase))
    return harness_routing.get_pipeline_run(workspace_root, run_id) or {}


def cancel(workspace_root: str, run_id: str) -> Dict[str, Any]:
    """取消一条进行中、等额度或已中断的运行：停掉后台任务，丢掉检查点；已落的交付分支不删。"""
    from src.agents import harness_routing
    from src.agents.harness_review import PipelineRun, clear_checkpoint

    def change(item: Dict[str, Any]) -> None:
        if item.get("stage") not in harness_routing.ACTIVE_STAGES | harness_routing.RESUMABLE_STAGES:
            raise ValueError("这条协作流已经结束，不能取消")
        item["lastWaiting"] = item.pop("waiting", None) or item.get("lastWaiting")
        item.update(stage="cancelled", ok=False, error="主人取消了这次协作流")

    updated = harness_routing.mutate_pipeline_run(workspace_root, run_id, change)
    if updated is None:
        raise ValueError("没有这条协作流记录")
    task = _tasks.get(run_id)
    if task is not None and not task.done():
        task.cancel()
    clear_checkpoint(_bare_run(workspace_root, updated, PipelineRun))
    return updated


def _bare_run(workspace_root: str, record: Dict[str, Any], cls: Any, repo_root: str = "") -> Any:
    """只用来定位检查点与副本的最小上下文。"""
    return cls(
        repo_root=repo_root, task="", builder=None, reviewer=None, focus="", timeout=0.0,
        workspace_root=workspace_root, project=str(record.get("project") or ""), max_fix_rounds=0,
        run_tests=None, child_id=str(record.get("childId") or ""), base_branch="", run_id=str(record.get("id") or ""),
    )


def recover(workspace_root: str) -> int:
    """服务启动时对账：上次进程里正在跑的运行标成已中断，副本里做到一半的改动存成检查点。"""
    from src.agents import harness_routing
    from src.agents.harness_review import PipelineRun, checkpoint_worktree

    count = 0
    stages = sorted(harness_routing.ACTIVE_STAGES | {"interrupted"})
    for record in harness_routing.pipeline_runs_in(workspace_root, stages):
        run_id = str(record.get("id") or "")
        if is_running(run_id):
            continue
        try:
            # 停服务时来不及收尾的副本（已标中断的也算）：改动存成检查点再清掉
            if record.get("childId"):
                repo_root = _repo_root(str(record.get("project") or ""))
                checkpoint_worktree(_bare_run(workspace_root, record, PipelineRun, repo_root))
        except Exception:  # noqa: BLE001 —— 项目没了或副本坏了也照样标中断
            logger.warning("对账协作流 %s 的副本失败", run_id, exc_info=True)
        if record.get("stage") in harness_routing.ACTIVE_STAGES:
            _mark_if_active(workspace_root, run_id, "interrupted",
                            "服务重启时这次协作流正在进行，已经停下；做到一半的改动保留着（如有），可以接着做")
            count += 1
    return count


async def _wake_one(workspace_root: str, record: Dict[str, Any]) -> None:
    """到点了：确认额度真的恢复、引擎还就绪，再接着做；否则按新的刷新时间再等或停下。"""
    from src.agents import harness_routing
    from src.agents.harness_quotas import estimate_resume_at, harness_block_reason
    from src.agents.harness_registry import inspect_harness

    run_id = str(record.get("id") or "")
    waiting = dict(record.get("waiting") or {})
    harness_id = str(waiting.get("harnessId") or "")
    name = str(waiting.get("harnessName") or harness_id)
    now = time.time()
    deadline = float(waiting.get("deadline") or now)

    def stop(reason: str) -> None:
        def change(item: Dict[str, Any]) -> None:
            if item.get("stage") == "waiting_quota":
                item["lastWaiting"] = item.pop("waiting", None)
                item.update(stage="interrupted", ok=False, error=reason)
        harness_routing.mutate_pipeline_run(workspace_root, run_id, change)

    if await asyncio.to_thread(harness_block_reason, workspace_root, harness_id, name=name):
        if now >= deadline:
            stop(f"等了 24 小时，{name} 的额度还没恢复，已经停下；做到一半的改动保留着，可以换一个引擎接着做")
            return
        later = min(max(await asyncio.to_thread(estimate_resume_at, workspace_root, harness_id), now + 60), deadline)

        def postpone(item: Dict[str, Any]) -> None:
            if item.get("stage") == "waiting_quota" and isinstance(item.get("waiting"), dict):
                item["waiting"]["resumeAt"] = int(later)
        harness_routing.mutate_pipeline_run(workspace_root, run_id, postpone)
        return
    info = await inspect_harness(harness_id)
    if not info or not info.get("ready"):
        stop(f"{name} 现在不可用（可能退出登录了），没有接着做；可以换一个引擎接着做")
        return
    try:
        await resume(workspace_root, run_id)
    except (ValueError, KeyError) as error:
        stop(f"没能接着做：{str(error)[:200]}")


async def run_loop(workspace_root: str, stop: asyncio.Event) -> None:
    """服务生命周期内常驻：对账一次，然后在每条等额度运行的预计恢复时间把它叫醒。"""
    from src.agents import harness_routing

    global _wake
    _wake = asyncio.Event()
    try:
        recovered = await asyncio.to_thread(recover, workspace_root)
        if recovered:
            logger.info("对账 %d 条中断的双 harness 协作流", recovered)
        while not stop.is_set():
            _wake.clear()
            now = time.time()
            next_at: Optional[float] = None
            for record in harness_routing.pipeline_runs_in(workspace_root, ["waiting_quota"]):
                run_id = str(record.get("id") or "")
                at = float((record.get("waiting") or {}).get("resumeAt") or now)
                if is_running(run_id):
                    continue
                if at <= now:
                    try:
                        await _wake_one(workspace_root, record)
                    except Exception:  # noqa: BLE001 —— 一条出错不影响别的等待
                        logger.warning("唤醒协作流 %s 失败", run_id, exc_info=True)
                else:
                    next_at = at if next_at is None else min(next_at, at)
            delay = _MAX_SLEEP_SECONDS if next_at is None else min(_MAX_SLEEP_SECONDS, max(1.0, next_at - now))
            waiters = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(_wake.wait())]
            try:
                await asyncio.wait(waiters, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in waiters:
                    waiter.cancel()
    finally:
        _wake = None
        shutdown(workspace_root)


def shutdown(workspace_root: str) -> None:
    """服务停止：正在跑的标成已中断（可接着做），再取消后台任务（编码段会把改动存成检查点）。"""
    for run_id, task in list(_tasks.items()):
        if task.done():
            continue
        _mark_if_active(workspace_root, run_id, "interrupted",
                        "服务停止时这次协作流正在进行，已经停下；做到一半的改动保留着（如有），可以接着做")
        task.cancel()
