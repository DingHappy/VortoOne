"""A channel-safe view of one staff attempt. No command, model output or private identifiers."""
from __future__ import annotations

from datetime import datetime, timezone

from src.workflow.staff.executions import channel_execution_times, execution_projection

_EVENTS = {
    "assigned": "queuedAt", "retried": "queuedAt", "followup": "queuedAt",
    "started": "dispatchedAt", "submitted": "finishedAt", "failed": "finishedAt", "cancelled": "finishedAt",
}
_TIMES = ("queuedAt", "dispatchedAt", "engineStartedAt", "firstOutputAt", "engineFinishedAt", "finishedAt")
_END = {"done": "replied", "cancelled": "cancelled", "failed": "failed", "interrupted": "interrupted"}


def _stamp(value):
    try:
        if isinstance(value, str):
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return None
        elif type(value) in (int, float):
            stamp = datetime.fromtimestamp(value, timezone.utc)
        else:
            return None
        return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError, OSError):
        return None


def _times(data):
    # Ignore missing or out-of-order observations, including across a wall-clock correction.
    result = {}
    previous = ""
    for key in _TIMES:
        stamp = _stamp(data.get(key))
        if stamp and stamp >= previous:
            result[key] = previous = stamp
    return result


def _phase(status, observation):
    if status in _END:
        return _END[status]
    if status == "queued":
        return "queued"
    if status == "blocked":
        return "blocked"
    if not observation or observation["stale"]:
        return "preparing"
    state = observation["snapshot"]["state"]
    if state == "waiting_user":
        return "blocked"
    if state in {"finished", "failed", "cancelled"}:
        return "finishing"
    return "running" if state == "running" else "waiting"


def run_progress(task):
    """Use only the current round's committed events. Recovery time is not a finish time."""
    state = task.collaboration
    number = state.get("round")
    times = {}
    events = state.get("messages")
    if type(number) is int and isinstance(events, list):
        for event in events:
            if (isinstance(event, dict) and type(event.get("round")) is int and event["round"] == number
                    and isinstance(event.get("kind"), str) and event["kind"] in _EVENTS):
                times[_EVENTS[event["kind"]]] = event.get("created")
    if task.status == "queued":
        times = {"queuedAt": times.get("queuedAt")}
        observation = None
    else:
        observation = execution_projection(task)
        times.update(channel_execution_times(observation))
    return {"phase": _phase(task.status, observation), **_times(times)}


def reply_progress(stored, created):
    """Only expose final phases and known timestamps, even from an old or damaged record."""
    if isinstance(stored, dict) and stored.get("phase") in _END.values():
        return {"phase": stored["phase"], **_times(stored), "repliedAt": created}
    return None
