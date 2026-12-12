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


_FAILURES = {
    "rate_limited": "quota", "login_required": "login", "model_unavailable": "model",
    "unavailable": "unavailable", "timeout": "timeout", "session_busy": "busy",
}
_TERMINAL_BLOCKERS = {
    "failed": (*_FAILURES.values(), "no_changes", "context", "failed"),
    "interrupted": ("interrupted",), "replied": ("verification",),
}


def _delivery(state):
    delivery = state.get("delivery")
    if (isinstance(delivery, dict) and type(delivery.get("round")) is int
            and delivery["round"] == state.get("round")):
        return delivery
    return {}


def _work(progress, state, snapshot, delivery):
    # The original request stays in the channel. An agent report is display-only,
    # never evidence of a submission, successful check or pending human decision.
    dispatch = state.get("dispatch") or {}
    if not isinstance(dispatch, dict) or not dispatch.get("channel_mention_by"):
        return
    if progress["phase"] == "running":
        where = dispatch.get("channel") or {}
        if not isinstance(where, dict) or where.get("privateDraft"):
            return
        intent = dispatch.get("channel_expectation")
        if where.get("continuationOf"):
            progress["intent"] = "followup"
        elif intent in ("answer", "result", "open"):
            progress["intent"] = intent
        report = snapshot.get("progress", {}).get("reported_stage")
        if report in ("checking", "investigating", "planning", "implementing", "fixing", "reviewing"):
            progress["reportedStage"] = report
    elif (progress["phase"] == "replied" and delivery.get("branch") and delivery.get("head")
          and not delivery.get("error") and isinstance(delivery.get("files"), list) and delivery["files"]):
        progress["outcome"] = "checked" if delivery.get("verified") is True else "submitted"


def _blocker(task, snapshot, delivery, approval_pending):
    state = task.collaboration
    if task.status == "blocked":
        quota = state.get("quota")
        if isinstance(quota, dict) and quota.get("status") == "waiting":
            return "quota"
        if approval_pending:
            return "approval"
    if task.status in ("blocked", "running") and snapshot.get("state") == "waiting_user":
        # A decision can already have been made while the worker is re-acquiring its slot.
        if not state.get("approval"):
            return "input"
    if task.status == "interrupted":
        return "interrupted"
    if task.status == "done" and delivery.get("verified") is False:
        return "verification"
    if task.status != "failed":
        return None

    # Only exact, application-defined fallback reasons. Never classify arbitrary CLI text.
    from src.agents.team_delivery import NO_CHANGES
    from src.workflow.staff.channel_context import ChannelEvidenceChanged

    changed = str(ChannelEvidenceChanged())
    if task.error in (changed, f"ChannelEvidenceChanged: {changed}", f"专员执行失败：ChannelEvidenceChanged: {changed}"):
        return "context"
    if task.error == NO_CHANGES and delivery.get("error") == NO_CHANGES:
        return "no_changes"
    if task.error == "专员执行失败：TimeoutError: 专员执行超过登记时限":
        return "timeout"
    if task.error == "Codex：Codex 的订阅额度用完了，等额度恢复后再交给它":
        return "quota"
    if snapshot.get("state") == "failed":
        return _FAILURES.get((snapshot.get("error") or {}).get("code"), "failed")
    return "failed"


def _details(progress, rows, blocker):
    """Copy only public fields, including when reading a historical receipt."""
    phase = progress["phase"]
    if blocker in _TERMINAL_BLOCKERS.get(phase, ()) or (
            phase == "blocked" and blocker in ("input", "approval", "quota")):
        progress["blocker"] = blocker
    if not isinstance(rows, list):
        return progress
    previous = progress.get("engineStartedAt") or progress.get("dispatchedAt") or progress.get("queuedAt") or ""
    end = progress.get("engineFinishedAt") or progress.get("finishedAt") or _stamp(progress.get("repliedAt"))
    for row in rows[-5:]:
        if not isinstance(row, dict):
            continue
        kind, state, at = row.get("kind"), row.get("state"), _stamp(row.get("at"))
        if kind not in ("reading", "searching", "editing", "testing", "command", "tool"):
            continue
        if state not in ("completed", "failed") and not (state == "active" and phase == "running" and row is rows[-1]):
            continue
        if at and at >= previous and (not end or at <= end):
            progress.setdefault("activities", []).append({"kind": kind, "state": state, "at": at})
            previous = at
    return progress


def run_progress(task, *, approval_pending=False):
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
    snapshot = observation["snapshot"] if observation and not observation["stale"] else {}
    progress = {"phase": _phase(task.status, observation), **_times(times)}
    delivery = _delivery(state)
    _work(progress, state, snapshot, delivery)
    return _details(progress, snapshot.get("progress", {}).get("activities"),
                    _blocker(task, snapshot, delivery, approval_pending))


def reply_progress(stored, created):
    """Only expose final phases and known timestamps, even from an old or damaged record."""
    if isinstance(stored, dict) and stored.get("phase") in _END.values():
        progress = {"phase": stored["phase"], **_times(stored), "repliedAt": created}
        if progress["phase"] == "replied" and stored.get("outcome") in ("checked", "submitted"):
            progress["outcome"] = stored["outcome"]
        return _details(progress, stored.get("activities"), stored.get("blocker"))
    return None
