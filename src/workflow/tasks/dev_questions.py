"""Read the question state kept on historical development tasks.

The development pipeline that asked and answered these questions was retired (ADR-015 W3);
old records stay readable.
"""
from __future__ import annotations


from src.workflow.tasks.errors import CollaborationConflict
from src.workflow.tasks.tasks import BackgroundTask
from src.utils.ids import typed_id

_LIMITS = {"max_steps": 16, "max_attempts": 2, "max_rounds": 3, "max_questions": 2}


def development_state(task: BackgroundTask) -> dict:
    state = task.development
    if not state:
        return {"version": 1, "round": 1, "owner_session": task.owner_session,
                "plan_id": task.plan_id, "root_task_id": task.id, "questions": [], "tainted": False,
                "limits": dict(_LIMITS)}
    if (not isinstance(state, dict) or type(state.get("version")) is not int or state.get("version") != 1
            or type(state.get("round")) is not int or not 1 <= state["round"] <= 3
            or state.get("owner_session") != task.owner_session or state.get("plan_id") != task.plan_id
            or not typed_id(state.get("root_task_id"), "task") or type(state.get("tainted")) is not bool
            or state.get("limits") != _LIMITS
            or not isinstance(state.get("questions"), list) or len(state["questions"]) > 2
            or any(not isinstance(q, dict) for q in state["questions"])):
        raise CollaborationConflict("开发问答合同损坏或归属已变化")
    return state
