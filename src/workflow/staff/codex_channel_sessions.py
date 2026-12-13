"""Owner-private receipts for native Codex threads created by direct project mentions.

Receipts alone never authorize replay. Only a separately sealed, private Work
runtime may continue a thread alongside the exact previous delivery.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import uuid

from src.agents.backends.execution import ExecutionSnapshot
from src.utils.ids import workspace_owner_id
from src.utils.state_dir import state_dir
from src.workflow.staff.initiators import require_personal_codex_channel
from src.workflow.staff.roles import personal_codex_role


def _native_id(value: str) -> str:
    if not isinstance(value, str) or len(value) != 36 or str(uuid.UUID(value)) != value:
        raise ValueError("无法核对频道 Codex 会话标识")
    return value


def _task_directory(root, task_id):
    digest = hashlib.sha256(task_id.encode()).hexdigest()
    return state_dir(Path(root).resolve()) / "staff" / "channel-codex" / digest


def has_channel_session(root: str, task_id: str) -> bool:
    """Gate marker, never authority to view a session. Losing access cannot turn it into a legacy task."""
    try:
        directory = _task_directory(root, task_id)
        if directory.resolve() != directory:
            return True
        directory.lstat()
    except FileNotFoundError:
        return False
    except (OSError, RuntimeError, ValueError):
        return True
    return True


def _receipt(root, task, member, role, ref):
    dispatch = task.collaboration["dispatch"]
    if (not personal_codex_role(role) or not role.get("project_binding")
            or "channel_mention_agent" in dispatch or task.kind != "delegation"
            or ref.backend_id != "codex" or ref.task_id != task.id):
        raise ValueError("只记录所有者直接发起的频道项目任务")
    require_personal_codex_channel(root, task, member, role)
    source = dispatch["channel"]
    public = {"taskId": task.id, "agent": member["id"], "channelId": source["id"],
              "thread": source["thread"], "messageId": source["message"], "project": role["project"]}
    binding = [public, task.collaboration["round"], ref.key, role["personal_codex_owner"],
               role["id"], role["project_binding"]]
    digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    directory = _task_directory(root, task.id)
    if directory.resolve() != directory:
        raise ValueError("频道会话目录不可用")
    return directory / (digest + ".json"), public


def _private(path: Path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or (not directory and (info.st_nlink != 1 or info.st_size > 4096))):
        raise ValueError("频道会话记录不可用")


class ChannelCodexSession:
    """A single execution may issue exactly one native thread receipt, never a resume token."""

    def __init__(self, root, task, member, role, execution):
        self.execution = execution
        self.path, _ = _receipt(root, task, member, role, execution.ref)
        try:
            self.path.parent.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            _private(self.path.parent.parent, directory=True)
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            _private(self.path.parent, directory=True)
        except OSError:
            raise ValueError("无法创建本机频道会话记录") from None
        self.model = member.get("model", "")
        self.effort = member.get("reasoning_effort", "")
        self._thread = None
        self.continuity = None

    def remember(self, thread_id, *, model="", effort=""):
        thread_id = _native_id(thread_id)
        if self._thread and self._thread != thread_id:
            raise ValueError("频道任务的原生会话已变化")
        model, effort = model or self.model, effort or self.effort
        if self._thread and (self.model, self.effort) == (model, effort):
            return
        # The worker may resolve CLI defaults at launch. Atomically complete the live receipt at exit.
        record = {"threadId": thread_id, "model": model, "reasoningEffort": effort}
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             delete=False) as output:
                temporary = Path(output.name)
                try:
                    json.dump(record, output)
                    output.flush()
                    temporary.replace(self.path)
                finally:
                    temporary.unlink(missing_ok=True)
        except OSError:
            raise ValueError("未能保存本机频道会话记录") from None
        self._thread, self.model, self.effort = thread_id, model, effort

    def publish(self, snapshot):
        # The native UUID is not part of the shared task ledger or channel progress.
        if snapshot.ref.key != self.execution.ref.key or snapshot.ref.task_id != self.execution.ref.task_id:
            return False
        redacted = replace(snapshot, ref=replace(snapshot.ref, session_id="", turn_id=""))
        if self.continuity is not None and redacted.result is not None:
            usage = self.continuity.turn_usage(redacted.result.usage)
            redacted = replace(redacted, result=replace(redacted.result, usage=usage))
        accepted = self.execution.publish(redacted)
        if accepted and snapshot.ref.session_id:
            self.remember(snapshot.ref.session_id)
        return accepted


def session_for_task(root: str, task_id: str) -> dict | None:
    """Local-owner endpoints only. Recheck current access and the exact task attempt, never search private chats."""
    from src.workflow.members.channels import TeamChannels
    from src.workflow.staff.projects import check
    from src.workflow.staff.registry import StaffRegistry
    from src.workflow.tasks.tasks import TaskLedger

    try:
        task = TaskLedger(root).load(task_id)
        if task is None or task.id != task_id:
            return None
        state = task.collaboration
        execution = state.get("execution") or {}
        if execution.get("round") != state.get("round"):
            return None
        ref = ExecutionSnapshot.from_dict(execution["snapshot"]).ref
        registry = StaffRegistry(root)
        member = registry.member(state["dispatch"]["member"])
        role = registry.role(member["role"], persist_defaults=False)
        if member["status"] != "active" or not role["enabled"]:
            return None
        path, public = _receipt(root, task, member, role, ref)
        _private(path.parent, directory=True)
        _private(path)
        check(role)
        TeamChannels(root, workspace_owner_id(root)).check_task_mention(task)
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record["model"], str) or not isinstance(record["reasoningEffort"], str):
            return None
        return {**public, "threadId": _native_id(record["threadId"]), "model": record["model"],
                "reasoningEffort": record["reasoningEffort"], "round": state["round"],
                "head": (state.get("delivery") or {}).get("head", "")}
    except (OSError, ValueError, TypeError, LookupError, AttributeError, RuntimeError):
        return None
