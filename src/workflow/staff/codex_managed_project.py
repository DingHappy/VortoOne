"""File continuity and local-only delivery for a managed Codex project copy."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from src.agents import codex_project_sync, team_delivery
from src.agents.worktree import (
    _DIFF_ARTIFACT_IGNORES, checkout_personal_worktree, collect_diff, personal_git, require_personal_git,
)
from src.utils.paths import is_sensitive_repo_path
from src.workflow.staff import projects

_GIT_ID = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
_MAX_CHECKPOINT_BYTES = 5 * 1024 * 1024


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class ManagedProject:
    def __init__(self, session, role):
        self.session = session
        self.role = role
        self.path = session.directory / "project-copy"
        self.name = role["project"]
        self.repo = Path(role["project_binding"]["repo_root"])

    def record(self):
        try:
            data = json.loads((self.session.directory / "project-checkpoint.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if (not isinstance(data, dict) or data.get("project") != self.role["project_binding"]
                or not isinstance(data.get("base"), str) or not _GIT_ID.fullmatch(data["base"])
                or not isinstance(data.get("diff"), str) or _digest(data["diff"]) != data.get("digest")):
            raise ValueError("Codex 项目检查点无法核对，请检查原副本")
        return data

    def _save(self, record, diff):
        if len(diff.encode()) > _MAX_CHECKPOINT_BYTES:
            raise ValueError("改动超出可保存的检查点大小，原副本已保留供检查")
        record.update(diff=diff, digest=_digest(diff))
        self.session._write("project-checkpoint.json", json.dumps(record, ensure_ascii=False))

    def _paths_safe(self, base):
        entries = personal_git(self.repo, "ls-tree", "-rz", base).stdout.split("\0")
        for entry in filter(None, entries):
            info, filename = entry.split("\t", 1)
            mode = info.split(" ", 1)[0]
            if mode in {"120000", "160000"} or is_sensitive_repo_path(filename):
                raise ValueError("项目基线包含敏感文件、符号链接或子模块，无法验证该副本的读取范围")

    def _check_copy(self, base):
        if self.path.is_symlink() or self.path.resolve() != self.path or not self.path.is_dir():
            raise ValueError("Codex 项目副本路径已变化，请核对原副本")
        require_personal_git(self.path)
        common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        actual = personal_git(self.path, "rev-parse", "--show-toplevel", "HEAD").stdout.splitlines()
        if (actual != [str(self.path), base] or personal_git(self.path, *common).stdout != personal_git(self.repo, *common).stdout
                or personal_git(self.path, "symbolic-ref", "-q", "HEAD", check=False).returncode != 1):
            raise ValueError("Codex 项目副本已偏离登记仓库或基线")

    def _changed_paths(self):
        changes = personal_git(self.path, "diff", "--cached", "--name-only", "-z").stdout.split("\0")
        for name in filter(None, changes):
            child = self.path / name
            if is_sensitive_repo_path(name) or child.is_symlink() or not child.resolve().is_relative_to(self.path):
                raise ValueError("Codex 改动包含敏感文件或未核准的路径，原副本已保留供检查")

    def verify_checkpoint(self):
        record = self.record()
        if not self.path.exists() and not self.path.is_symlink():
            return
        if record is None:
            raise ValueError("原项目副本缺少检查点，请先核对文件")
        self._check_copy(record["base"])
        # collect_diff stages files. A preflight must never overwrite a user's index,
        # even if the working file happens to match the saved checkpoint.
        self._changed_paths()
        flags = ("--no-ext-diff", "--no-textconv")
        diff = personal_git(self.path, "diff", "--cached", "--binary", *flags).stdout
        excludes = [f"--exclude={pattern}" for pattern in _DIFF_ARTIFACT_IGNORES]
        if (_digest(diff) != record["digest"]
                or personal_git(self.path, "diff", "--quiet", *flags, check=False).returncode
                or personal_git(self.path, "ls-files", "--others", "--exclude-standard", "-z", *excludes).stdout):
            raise ValueError("副本中有未确认的文件改动，保留现场供核对")

    def _delivery_parent(self, record):
        # Keep the original receipt for Work review after a sync. Its head stops
        # being the parent for new deliveries once main has absorbed the changes.
        delivery = record.get("delivery")
        if delivery is None:
            return record["base"]
        if (not isinstance(delivery, dict)
                or not all(isinstance(delivery.get(key), str) for key in ("branch", "head", "base"))
                or not re.fullmatch(r"vorto/team-[a-zA-Z0-9_-]+-r1", delivery["branch"])
                or not _GIT_ID.fullmatch(delivery["head"]) or not _GIT_ID.fullmatch(delivery["base"])):
            raise ValueError("最近交付记录无法核对")
        branch, head = delivery["branch"], delivery["head"]
        actual = personal_git(self.repo, "rev-parse", "--verify", f"refs/heads/{branch}", check=False)
        if (actual.returncode or actual.stdout.strip() != head
                or personal_git(self.repo, "rev-list", "-1", "--parents", head).stdout.split() != [head, delivery["base"]]):
            raise ValueError("最近交付分支已更新或移除，请先核对")
        if "absorbedHead" in record:
            if record["absorbedHead"] != head:
                raise ValueError("最近交付记录无法核对")
            return record["base"]
        return head

    def _sync(self, record):
        parent = self._delivery_parent(record)
        base = record["base"]
        # An interrupted turn (including one that reverts a prior delivery) may
        # leave a valid checkpoint that is not the last delivered tree.
        pending = personal_git(self.path, "diff", "--cached", "--quiet", "--no-ext-diff",
                               "--no-textconv", parent, "--", check=False)
        if pending.returncode == 1:
            return
        pending.check_returncode()
        _, target = codex_project_sync.mainline(self.repo)
        staged = parent if parent != base else None
        if target == base or (staged and not codex_project_sync.included(self.repo, staged, target)):
            return
        self._paths_safe(target)
        if codex_project_sync.advance(self.path, base, target, staged_head=staged):
            record["base"] = target
            if staged:
                record["absorbedHead"] = staged
            self._save(record, "")

    def restore(self):
        """Prepare a new turn. Reconciliation and collection must stay on the original base."""
        projects.check(self.role)
        require_personal_git(self.repo)
        record = self.record()
        fresh = record is None
        if fresh:
            if self.session.thread_id() is not None or self.path.exists() or self.path.is_symlink():
                raise ValueError("原线程的项目副本缺少受检基线，请核对后再继续")
            _, base = codex_project_sync.mainline(self.repo)
            self._paths_safe(base)
            record = {"project": self.role["project_binding"], "base": base}
            self._save(record, "")
        base = record["base"]
        if not self.path.exists() and not self.path.is_symlink():
            self._paths_safe(base)
            personal_git(self.repo, "worktree", "add", "--force", "--no-checkout", "--detach", str(self.path), base)
            checkout_personal_worktree(self.path)
            if record["diff"]:
                personal_git(self.path, "apply", "--index", "--whitespace=nowarn", stdin=record["diff"])
        self.verify_checkpoint()
        if not fresh:
            self._sync(record)

    def collect(self, result):
        record = self.record()
        self._check_copy(record["base"])
        diff = collect_diff(self.path, personal=True)
        self._changed_paths()
        self._save(record, diff)
        if result["status"] != "completed":
            return {"checkpoint": record["digest"]}
        projects.check(self.role)
        parent = self._delivery_parent(record)
        delta = personal_git(self.path, "diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", parent).stdout
        if not delta:
            return {"checkpoint": record["digest"]}
        task_id = result["taskId"]
        branch = team_delivery.branch_name(task_id, 1)
        ref = f"refs/heads/{branch}"
        tree = personal_git(self.path, "write-tree").stdout.strip()
        head = personal_git(self.repo, "rev-parse", "--verify", ref, check=False).stdout.strip()
        if not head:
            # The staged tree is already checked. Publish one local ref with Git's compare-and-swap.
            message = team_delivery.delivery_commit_message(task_id, 1, "Codex 项目改动")
            head = personal_git(self.repo, "commit-tree", tree, "-p", parent, "-m", message).stdout.strip()
            personal_git(self.repo, "update-ref", ref, head, "0" * len(head))
        elif personal_git(self.repo, "rev-list", "--parents", "-n", "1", head).stdout.split() != [head, parent] or \
                personal_git(self.repo, "rev-parse", f"{head}^{{tree}}").stdout.strip() != tree:
            raise ValueError("同名交付分支与本轮改动不一致，未覆盖原分支")
        files = personal_git(self.path, "diff", "--cached", "--name-only", "-z", parent).stdout.rstrip("\0").split("\0")
        delivery = {"round": 1, "branch": branch, "head": head, "base": parent, "digest": _digest(delta), "files": files,
                    "verified": None, "verify_output": "等待所有者检查"}
        record.pop("absorbedHead", None)
        record["delivery"] = delivery
        self._save(record, diff)
        return {"checkpoint": record["digest"], **delivery}
