"""Owner-confirmed handoff from a private managed turn to the shared Work review."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import PurePosixPath

from src.agents.worktree import personal_git, require_personal_git
from src.gateway.main_conversation import main_chat_key
from src.utils.paths import is_sensitive_repo_path
from src.workflow.board.channel_tasks import managed_delivery_preview, submit_managed_delivery
from src.workflow.board.store import Board
from src.workflow.staff import codex_session_control as controls, projects
from src.workflow.staff.codex_managed import _work_binding, _work_context, role_for, task_work_source
from src.workflow.staff.codex_managed_project import ManagedProject
from src.workflow.staff.initiators import require_personal_codex_owner
from src.workflow.staff.personal_codex_sessions import task_codex_session
from src.workflow.tasks.tasks import TaskLedger, is_private_managed_codex

_GIT_HASH = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_PRIVATE_BRANCH = re.compile(r"vorto/team-(task-[0-9a-f]{24})-r1")


def _scope(root, actor, member, session):
    binding = _work_binding(session)
    if not actor or not actor.is_owner or not binding or binding["actorId"] != actor.id:
        raise controls.ControlError("work_unavailable", "当前会话没有可提交的工作来源", status=404)
    return role_for(root, member), binding


def _authoritative_task(task, *, owner_session, owner, member, session, work_source):
    if (not is_private_managed_codex(task) or task.status != "done" or not owner_session
            or task.owner_session != owner_session or task.collaboration.get("round") != 1):
        return False
    dispatch = task.collaboration["dispatch"]
    return (dispatch.get("member") == member["id"] and dispatch.get("personal_codex_owner") == owner
            and task_codex_session(dispatch) == session.id and all(dispatch.get(key) == value for key, value in work_source.items()))


def _project_artifact(root, member, role, session, owner):
    try:
        project = ManagedProject(session, role)
        checkpoint = project.record() or {}
        delivery = checkpoint.get("delivery") or {}
        if not delivery:
            return None
        branch = delivery.get("branch", "")
        pattern = _PRIVATE_BRANCH.fullmatch(branch)
        head, base, digest = (delivery.get(key, "") for key in ("head", "base", "digest"))
        if not (pattern and _GIT_HASH.fullmatch(head) and _GIT_HASH.fullmatch(base) and _DIGEST.fullmatch(digest)):
            raise ValueError("私有交付记录无效")
        task = TaskLedger(root).load(pattern[1], strict_io=True)
        if (not _authoritative_task(task, owner_session=main_chat_key(root), owner=owner,
                                    member=member, session=session, work_source=task_work_source(session))
                or (task.collaboration.get("delivery") or {}).get("head") != head):
            raise ValueError("找不到已经完成并保存的原私有交付")
        repo = projects.check(role)["repo_root"]
        require_personal_git(repo)
        if (personal_git(repo, "rev-parse", "--verify", f"refs/heads/{branch}").stdout.strip() != head
                or personal_git(repo, "rev-list", "--parents", "-n", "1", head).stdout.split() != [head, base]):
            raise ValueError("本地交付分支已变更")
        diff_args = ("--binary", "--no-textconv", "--no-ext-diff")
        delta = personal_git(repo, "diff", *diff_args, base, head).stdout
        files = personal_git(repo, "diff", "--name-only", "-z", *diff_args, base, head).stdout.rstrip("\0").split("\0")
        if (hashlib.sha256(delta.encode()).hexdigest() != digest or files != delivery.get("files") or len(files) > 256
                or not all(_shareable_path(path) for path in files)):
            raise ValueError("交付文件列表或内容与检查点不符")
    except (KeyError, TypeError, OSError, ValueError, subprocess.CalledProcessError) as error:
        raise controls.ControlError("delivery_changed", "本地交付已变化或无法核对，请在项目中检查当前分支") from error
    artifact = {"project": project.name, "head": head, "base": base, "digest": digest, "files": files, "verified": None}
    return pattern[1], branch, artifact


def _shareable_path(name):
    path = PurePosixPath(name)
    return (0 < len(name) <= 512 and not path.is_absolute() and ".." not in path.parts
            and ".git" not in path.parts and not is_sensitive_repo_path(name)
            and all(char.isprintable() for char in name))


def _candidate(root, member, role, session):
    owner = require_personal_codex_owner(root, role)
    artifact = None
    branch = None
    if role.get("project_binding"):
        project_delivery = _project_artifact(root, member, role, session, owner)
        if project_delivery is None:
            return None, None
        task_id, branch, artifact = project_delivery
    else:
        owner_session = main_chat_key(root)
        source = task_work_source(session)
        tasks = TaskLedger(root).scan().tasks
        task = max((row for row in tasks if _authoritative_task(row, owner_session=owner_session, owner=owner,
                                                             member=member, session=session, work_source=source)),
                   key=lambda row: (row.updated, row.id), default=None)
        if task is None:
            return None, None
        task_id = task.id
    key = [session.key, task_id, artifact and artifact["head"], artifact and artifact["digest"]]
    delivery_id = hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()
    preview = {"id": delivery_id, "branch": branch, "head": None, "digest": None, "files": [], "verified": None}
    if artifact:
        preview.update({field: artifact[field] for field in ("head", "digest", "files", "verified")})
    return preview, artifact


def work_submission_preview(root, actor, member, session, *, settled):
    role, binding = _scope(root, actor, member, session)
    context, basis = _work_context(root, actor, binding["where"])
    current = managed_delivery_preview(root, actor, member, binding["where"])
    work = context["facts"]["work"]
    output = {"work": {"id": work["id"], "number": work["number"], "title": work["title"], "version": context["version"]},
              "current": {key: current[key] for key in ("taskId", "revision", "state", "requestedChanges") if key in current}
              if current.get("taskId") else None,
              "delivery": None, "canSubmit": False, "reason": current.get("reason")}
    if not controls.enabled() or session.archived():
        output["reason"] = "当前会话已暂停或归档"
    elif basis != binding["revision"]:
        output["reason"] = "工作依据已改变，请重新核对授权和范围"
    elif not settled:
        output["reason"] = "请等待当前轮结果和项目交付保存完成"
    else:
        try:
            output["delivery"], _ = _candidate(root, member, role, session)
        except controls.ControlError as error:
            output["reason"] = str(error)
        else:
            output["canSubmit"] = bool(current["canSubmit"] and output["delivery"])
            if not output["delivery"] and not output["reason"]:
                output["reason"] = "还没有可提交的已完成交付"
            elif output["canSubmit"] and output["delivery"]["id"] in current.get("deliveryIds", ()):
                output.update(canSubmit=False, reason="请完成新的交付后再提交修订")
    return output


def confirm_work_submission(root, actor, member, session, *, command_id, delivery_id, work_version,
                            expected_task_id, expected_revision, summary):
    role, binding = _scope(root, actor, member, session)

    def validate(state, *, repairing=False):
        context, basis = _work_context(root, actor, binding["where"], state=state)
        if (_work_binding(session) != binding or basis != binding["revision"]
                or not repairing and context["version"] != work_version):
            raise controls.ControlError("work_changed", "工作依据已变化，请重新预览")
        preview, artifact = _candidate(root, member, role, session)
        if not preview or preview["id"] != delivery_id:
            raise controls.ControlError("delivery_changed", "交付版本已变化，请重新预览")
        return context, artifact

    result = submit_managed_delivery(root, actor, member, role, binding["where"], work_version=work_version,
                                     expected_task_id=expected_task_id, expected_revision=expected_revision,
                                     command_id=command_id, delivery_id=delivery_id, summary=summary, validate=validate)
    work_id = binding["where"]["issueId"]
    work = Board(root).read_issue(work_id)
    return {**result, "issueId": work_id, "issueNumber": work["number"] if work else None}
