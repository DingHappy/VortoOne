"""Callable task dispatch service; HTTP and model execution are injected adapters.

Request identity is durable in the existing task record. One runtime owns the
ledger and the shared TaskRunner pool; this is not multi-tenant authentication.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Awaitable, Callable

from src.workflow.tasks.collaboration import CollaborationService
from src.workflow.tasks.errors import CollaborationConflict
from src.workflow.tasks.tasks import BackgroundTask, TaskRunner, TASK_STATE_LOCK
from src.utils.async_ops import run_with_timeout

_LOCK = TASK_STATE_LOCK
_IDENTIFIER = re.compile(r"[A-Za-z0-9._-]{1,120}")
_LOGGER = logging.getLogger(__name__)


class DispatchBusy(ValueError):
    pass


def session_identity(session: str) -> str:
    if not isinstance(session, str):
        raise ValueError("必须提供 session")
    value = session[4:] if session.startswith("sid-") else session
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError("session 必须为 1 到 120 位字母、数字、点、下划线或连字符")
    return "sid-" + value


class DispatchService:
    def __init__(self, repo_root: str, runner: TaskRunner, *,
                 execute: Callable[[BackgroundTask, CollaborationService], Awaitable[None]],
                 validate_agent: Callable[[str], None],
                 on_update: Callable[[BackgroundTask], None] | None = None):
        if Path(repo_root).resolve() != Path(runner.ledger.repo_root).resolve():
            raise ValueError("下派服务与后台台账必须属于同一工作区")
        self.repo_root = repo_root
        self.runner = runner
        self.execute = execute
        self.validate_agent = validate_agent
        self.on_update = on_update

    def collaboration(self, session: str) -> CollaborationService:
        return CollaborationService(self.repo_root, session_identity(session), on_update=self.notify_update)

    def notify_update(self, task: BackgroundTask) -> None:
        """Saved collaboration events also coordinate descendants without a client."""
        try:
            if self.on_update is not None:
                self.on_update(task)
        except Exception:  # noqa: BLE001 - transport cannot prevent domain coordination.
            _LOGGER.warning("Task update transport failed: %s", task.id, exc_info=True)

    def get(self, session: str, task_id: str) -> BackgroundTask:
        task = self.collaboration(session).get(task_id)
        if task.collaboration.get("dispatch", {}).get("source") != "api":
            raise CollaborationConflict("该任务不属于下派服务入口")
        return task

    def list(self, session: str) -> list[BackgroundTask]:
        return [task for task in self.collaboration(session).list()
                if task.collaboration.get("dispatch", {}).get("source") == "api"]

    def submit(self, *, session: str, request_id: str, prompt: str, agent: str = "",
               acceptance: list[str] | None = None, max_steps: int = 12,
               timeout_seconds: int = 300) -> tuple[BackgroundTask, bool]:
        owner = session_identity(session)
        if not isinstance(request_id, str) or not _IDENTIFIER.fullmatch(request_id):
            raise ValueError("必须提供 1 到 120 位的 request_id（字母、数字、点、下划线或连字符）")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
            raise ValueError("prompt 必须为 1 到 4000 字符的非空文本")
        if not isinstance(agent, str) or len(agent) > 120:
            raise ValueError("agent 必须为不超过 120 字符的角色名")
        if type(max_steps) is not int or not 1 <= max_steps <= 12:
            raise ValueError("max_steps 必须为 1 到 12 的整数")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 600:
            raise ValueError("timeout_seconds 必须为 1 到 600 的整数")
        acceptance = [] if acceptance is None else acceptance
        if (not isinstance(acceptance, list) or len(acceptance) > 20
                or any(not isinstance(item, str) or not item.strip() or len(item) > 500 for item in acceptance)):
            raise ValueError("acceptance 必须为最多 20 项、每项 1 到 500 字符的非空文本列表")
        contract = {"prompt": prompt.strip(), "agent": agent.strip(), "acceptance": acceptance,
                    "max_steps": max_steps, "timeout_seconds": timeout_seconds}
        digest = hashlib.sha256(json.dumps(contract, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        key = hashlib.sha256(json.dumps([owner, request_id]).encode()).hexdigest()[:32]
        task_id = "task-dispatch-" + key
        service = self.collaboration(owner)
        with _LOCK:
            existing = service.ledger.load(task_id)
            if existing is not None:
                task = self.get(owner, task_id)
                if task.collaboration["dispatch"].get("fingerprint") != digest:
                    raise CollaborationConflict("request_id 已用于不同的任务合同")
                # A replay never schedules again, including after a process crash.
                return task, True
            if service.ledger.has_record(task_id):
                raise CollaborationConflict("请求对应的持久记录损坏，拒绝重新创建")
            self.validate_agent(contract["agent"])
            if self.runner.active_count >= 100:
                raise DispatchBusy("后台任务队列已满，请稍后重试")
            task = service.create(contract["prompt"], contract["agent"], acceptance, task_id=task_id,
                                  dispatch={"source": "api", "fingerprint": digest,
                                            "max_steps": max_steps, "timeout_seconds": timeout_seconds})
            self._schedule(task, service)
            return task, False

    def _schedule(self, task: BackgroundTask, service: CollaborationService) -> None:
        round_number = task.collaboration["round"]

        async def execute():
            current = service.get(task.id)
            self.validate_agent(current.collaboration["assignee"])
            timeout = current.collaboration["dispatch"]["timeout_seconds"]
            await run_with_timeout(self.execute(current, service), timeout)

        self.runner.enqueue_existing(
            task.id, execute,
            on_cancel=lambda: service.abort(task.id, round_number, cancelled=True),
            on_failure=lambda error: service.abort(
                task.id, round_number, timed_out=isinstance(error, TimeoutError),
                error="下派任务超过执行时限" if isinstance(error, TimeoutError)
                else f"下派执行失败：{type(error).__name__}: {error}"),
        )

    def review(self, session: str, task_id: str, round_number: int, verdict: str, note: str) -> BackgroundTask:
        self.get(session, task_id)
        return self.collaboration(session).review(task_id, round_number, verdict, note)

    def followup(self, session: str, task_id: str, round_number: int, message: str) -> BackgroundTask:
        with _LOCK:
            previous = self.get(session, task_id)
            self.validate_agent(previous.collaboration["assignee"])
            if self.runner.is_active(task_id):
                raise CollaborationConflict("任务仍在执行，请稍后重新读取")
            if self.runner.active_count >= 100:
                raise DispatchBusy("后台任务队列已满，请稍后重试")
            service = self.collaboration(session)
            task = service.followup(task_id, round_number, message)
            self._schedule(task, service)
            return task

    async def cancel(self, session: str, task_id: str, round_number: int) -> BackgroundTask:
        service = self.collaboration(session)
        task = self.get(session, task_id)
        if type(round_number) is not int or round_number != task.collaboration["round"]:
            raise CollaborationConflict("任务轮次已变化，请重新读取")
        if task.status not in {"waiting", "queued", "running", "blocked", "cancelled"}:
            raise CollaborationConflict("任务已结束，不能取消")
        if self.runner.cancel(task_id):
            await self.runner.join(task_id)
        return service.abort(task_id, round_number, cancelled=True)

    def answer_question(self, session: str, task_id: str, round_number: int, question_id: str,
                        answer: str) -> tuple[BackgroundTask, bool]:
        from src.workflow.tasks.task_questions import validate_answer
        with _LOCK, TASK_STATE_LOCK:
            previous = self.get(session, task_id)
            _, replayed = validate_answer(previous, round_number, question_id, answer)
            if replayed:
                return previous, True
            self.validate_agent(previous.collaboration["assignee"])
            if self.runner.is_active(task_id):
                raise CollaborationConflict("任务正在结束提问前的执行，请稍后重试")
            if self.runner.active_count >= 100:
                raise DispatchBusy("后台任务队列已满，请稍后重试")
            service = self.collaboration(session)
            task, replayed = service.answer_question(task_id, round_number, question_id, answer)
            if not replayed:
                self._schedule(task, service)
            return task, replayed
