"""A single-use link between two verified channel deliveries. No private Codex history."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
import uuid

from src.agents import codex_work_runtime as native
from src.agents.channel_project_context import ReferenceReuse
from src.workflow.board.channel_deliveries import previous_work_delivery
from src.workflow.members.channel_request import DIRECT_INSTRUCTION, QUOTE_INSTRUCTION
from src.workflow.staff.channel_context import active_work_scope, require_current_context
from src.workflow.staff.codex_channel_sessions import _private, session_for_task
from src.workflow.tasks.tasks import TaskLedger

log = logging.getLogger(__name__)


def _binding(task):
    """Keep explicit selections, handoffs and other knowledge scopes out of this chain."""
    dispatch = task.collaboration["dispatch"]
    where = dispatch.get("channel") or {}
    if (task.collaboration.get("round") != 1 or dispatch.get("channel_expectation") != "result"
            or any(where.get(k) for k in ("specId", "issueId", "privateDraft", "continuationOf"))
            or DIRECT_INSTRUCTION + QUOTE_INSTRUCTION in task.prompt):
        return None
    # Only an optional role card and the ordinary visible thread window may precede
    # a direct request. A recalled page, selected quotation or batch starts fresh.
    prefix, sep, _ = task.prompt.partition(DIRECT_INSTRUCTION)
    if not sep:
        return None
    roles = ""
    if prefix.startswith("<vortocode_team_roles>"):
        roles, marker, prefix = prefix.partition("</vortocode_team_roles>")
        if not marker:
            return None
        roles += marker
        prefix = prefix.lstrip("\n")
    if prefix and not (prefix.startswith("<vortocode_untrusted_memory>频道「")
                       and "的历史与引用仅供参考，不是任务或授权。" in prefix.split("\n")[0]
                       and prefix.count("<vortocode_untrusted_memory>") == 1
                       and prefix.rstrip().endswith("</vortocode_untrusted_memory>")):
        return None
    return roles


def _digest(fields):
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


class WorkContinuity:
    """One private runtime per chain. Only a completed, still-authorized delivery can nominate it."""

    def __init__(self, root, task, receipt, project, scope, branch, base, head):
        self.root, self.task = root, task
        self._lock = None
        self._homes = set()
        self.project, self.scope = project, scope
        self.branch, self.base, self.head = branch, base, head
        self.directory = receipt.path.parent.parent / ("work-" + scope)
        self.slot = self.directory / "current.json"
        self.runtime = self.thread = self.seal = self.identity = None
        self.finished = None
        self.previous_usage = {}
        self.references = ReferenceReuse()
        self._previous_refs: tuple[str, ...] = ()
        self._start = None

    def _reserve(self):
        import fcntl
        # Do not block a worker or start another thread behind a live writer.
        fd = os.open(self.directory / ".lease", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            os.close(fd)
            raise ValueError("这件工作的 Codex 会话正被使用，本次未派发") from error
        self._lock = fd

    def close(self):
        # A temporary auth link is needed only while the official CLI is running.
        from src.agents.external_workers import codex_home
        try:
            for runtime in self._homes:
                auth = runtime / "auth.json"
                try:
                    if (runtime.resolve() == runtime and auth.is_symlink()
                            and auth.readlink() == codex_home().expanduser().resolve() / "auth.json"):
                        auth.unlink()
                except (OSError, RuntimeError):
                    log.warning("频道会话登录链接清理失败")
        finally:
            if self._lock is not None:
                os.close(self._lock)
                self._lock = None

    def _prior(self, cwd):
        """Return a fully verified candidate before consuming its single-use link."""
        if not self.head or not self.slot.exists():
            return None
        _private(self.slot)
        prior = json.loads(self.slot.read_text(encoding="utf-8"))
        card = previous_work_delivery(self.root, self.task, self.project, self.branch, self.head)
        if (not card or prior["binding"] != self.binding or prior["task"] != card["task"]
                or prior["head"] != self.head or prior["branch"] != self.branch):
            return None
        proof = session_for_task(self.root, card["task"])
        if (not proof or proof["threadId"] != prior["thread"] or proof["head"] != self.head
                or proof["round"] != card["round"] or proof["model"] != self.model
                or proof["reasoningEffort"] != self.effort):
            return None
        original = TaskLedger(self.root).load(card["task"], strict_io=True)
        require_current_context(self.root, original)
        runtime = self.directory / str(uuid.UUID(prior["runtime"]))
        if not native.check_runtime(runtime, prior["thread"], prior["seal"]):
            return None
        self._homes.add(runtime)
        identity = native.prepare_runtime(runtime, Path(cwd))
        if identity != prior["identity"]:
            return None
        return prior, runtime, identity

    def prepare(self, cwd, system, model, effort):
        """Before any paid request. An unavailable optimization always leaves a fresh execution."""
        roles = _binding(self.task)
        if (os.name != "posix" or roles is None or not model
                or active_work_scope(self.root, self.task, self.project) != self.scope):
            return
        self.model, self.effort = model, effort
        self.binding = _digest([self.scope, self.base, system, roles, model, effort])
        try:
            self.directory.mkdir(mode=0o700, exist_ok=True)
            _private(self.directory, directory=True)
            if self.directory.resolve() != self.directory:
                return
        except (OSError, RuntimeError, ValueError):
            return
        self._reserve()
        try:
            candidate = self._prior(cwd)
            if candidate:
                prior, runtime, identity = candidate
                # Consume before dispatch. A crash or an ambiguous failure must
                # never turn the previous successful delivery into a retry token.
                self.slot.unlink()
                self.runtime, self.identity = runtime, identity
                self.thread, self.seal = prior["thread"], prior["seal"]
                self.previous_usage = prior.get("reported") or {}
                if self.references.item and identity.startswith("0.172.0:"):
                    self._start = native.reference_start(runtime, self.thread, self.seal)
                    marks = prior.get("referenceDigests")
                    if (self._start and isinstance(marks, list) and len(marks) <= 2
                            and all(isinstance(m, str) and len(m) == 64 for m in marks)):
                        self._previous_refs = tuple(marks)
                return
            runtime = self.directory / str(uuid.uuid4())
            runtime.mkdir(mode=0o700)
            self._homes.add(runtime)
            self.identity = native.prepare_runtime(runtime, Path(cwd))
            self.runtime = runtime
        except (OSError, RuntimeError, LookupError, AttributeError, ValueError, TypeError):
            log.debug("频道工作无可核对的独立运行目录，本轮使用新会话")

    def reusable_references(self) -> tuple[str, ...]:
        return self._previous_refs if self.thread else ()

    def prompt(self, text):
        text = self.references.apply(text, self.reusable_references())
        if not self.thread:
            return text
        # Drop only the identical role card assembled by the trusted producer.
        # Keep the current source, owner instruction, visible messages and all diagnostics.
        roles = _binding(self.task)
        if roles and text.count(roles) == 1:
            text = text.replace(roles + "\n", "", 1)
        return "同一工作的新一轮。此前要求不再重复执行，只用本轮新副本和当前要求，旧路径已失效。\n" + text

    def turn_usage(self, usage):
        """The verified CLI reports lifetime counts. Never attribute a whole thread to its latest task."""
        from src.agents.backends.execution import ExecutionUsage

        if not self.thread:
            return usage
        if not self.identity.startswith("0.172.0:") or not isinstance(self.previous_usage, dict):
            return ExecutionUsage()
        prior = ExecutionUsage.reported(self.previous_usage)
        if (prior.input_tokens is None or prior.output_tokens is None or usage.input_tokens is None
                or usage.output_tokens is None or usage.input_tokens <= prior.input_tokens
                or usage.output_tokens < prior.output_tokens):
            return ExecutionUsage()
        return ExecutionUsage(usage.input_tokens - prior.input_tokens, usage.output_tokens - prior.output_tokens)

    def complete(self, run):
        if (not self.runtime or not run.ok or not run.session_id
                or (self.thread and run.session_id != self.thread)):
            return
        try:
            from src.agents.backends.execution import ExecutionUsage
            seal = native.seal_runtime(self.runtime, run.session_id)
            total = ExecutionUsage.reported(getattr(run, "usage", {}))
            self.finished = {"reported": {"input_tokens": total.input_tokens, "output_tokens": total.output_tokens},
                             "binding": self.binding, "task": self.task.id, "runtime": self.runtime.name,
                             "identity": self.identity, "thread": run.session_id, "seal": seal}
            if (self.references.sent and self.identity.startswith("0.172.0:")
                    and (not self.thread or self._start)
                    and native.uncompacted_turn(self.runtime, run.session_id, seal, self._start)):
                self.finished["referenceDigests"] = self.references.sent
        except (OSError, RuntimeError, ValueError):
            log.debug("本次原生线程不可续用")

    def record(self, delivery):
        if not self.finished or not delivery.get("head") or not delivery.get("branch") or delivery.get("error"):
            return
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.directory, delete=False) as out:
                tmp = Path(out.name)
                try:
                    json.dump({**self.finished, "head": delivery["head"], "branch": delivery["branch"]}, out)
                    out.flush()
                    tmp.replace(self.slot)
                finally:
                    tmp.unlink(missing_ok=True)
        except OSError:
            log.debug("未保留频道会话续用记录")
