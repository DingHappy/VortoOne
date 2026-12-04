"""Read the lineage between historical development tasks and their resumptions.

Creating resumptions was retired with the development pipeline (ADR-015 W3).
"""
from __future__ import annotations

import hashlib
import json
from typing import Iterable

from src.workflow.tasks.tasks import BackgroundTask, TaskLedger

_KINDS = {"dev", "dev-resume"}
_STOPPED = {"paused", "interrupted", "failed", "cancelled"}


class RecoveryConflict(ValueError):
    pass


def recovery_task_id(source_id: str) -> str:
    return "task-resume-" + hashlib.sha256(source_id.encode()).hexdigest()[:32]


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def source_revision(task: BackgroundTask) -> str:
    fields = [task.id, task.kind, task.prompt, task.owner_session, task.goal_id,
              task.plan_id, task.branch, task.status, task.result, task.error]
    if task.development:
        fields.append(task.development)
    return _digest(fields)


def plan_revision(plan) -> str:
    data = plan.to_dict()
    data.pop("updated", None)
    return _digest(data)


def _matches(child: BackgroundTask, source: BackgroundTask) -> bool:
    contract = child.recovery
    return not (source.kind not in _KINDS or source.status not in _STOPPED
            or child.id != recovery_task_id(source.id)
            or child.kind != "dev-resume" or child.parent_task_id != source.id
            or child.owner_session != source.owner_session or child.goal_id != source.goal_id
            or child.prompt != source.prompt or child.plan_id != source.plan_id
            or not isinstance(contract, dict) or contract.get("source_task_id") != source.id
            or contract.get("source_revision") != source_revision(source)
            or not isinstance(contract.get("plan_revision"), str) or len(contract["plan_revision"]) != 64)


def recovery_links(tasks: Iterable[BackgroundTask]) -> dict[str, str]:
    """Project validated lineage without hiding unmatched historical failures."""
    by_id = {task.id: task for task in tasks if isinstance(task, BackgroundTask)}
    links = {}
    for child in by_id.values():
        source = by_id.get(child.parent_task_id)
        if source is not None and _matches(child, source):
            links[source.id] = child.id
    return links


def resumed_task(ledger: TaskLedger, source: BackgroundTask) -> BackgroundTask | None:
    """Read the exact owned child; corrupt or mismatched records never grant work."""
    child = ledger.load(recovery_task_id(source.id))
    if child is None:
        if ledger.has_record(recovery_task_id(source.id)):
            raise RecoveryConflict("恢复记录已存在但不可读取，不能重新执行")
        return None
    if not _matches(child, source):
        raise RecoveryConflict("恢复记录与原任务合同不一致，请检查任务台账")
    return child
