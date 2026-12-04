"""Durable delegation lifecycle on the existing task ledger.

Execution completion and parent acceptance are independent. This service has
no model, client, scheduler or WebSocket dependency. Each update reloads the
ledger under a lock and rejects stale rounds, including late worker results.
"""
from __future__ import annotations

import logging
from typing import Callable

from src.gateway.audit import _clip_text
from src.workflow.tasks.errors import CollaborationConflict
from src.workflow.tasks.task_chain_budget import prepare, reserve, validate_reserved
from src.workflow.tasks.task_dependencies import (
    dependency_state, has_dependencies, invalidate, resolve, validate_consumed,
)
from src.workflow.tasks.task_questions import answer, ask, cancel_open_questions, validate_answer
from src.workflow.tasks.tasks import BackgroundTask, TaskLedger, TASK_STATE_LOCK, _now, is_private_channel_draft
from src.utils.ids import typed_id

_LOCK = TASK_STATE_LOCK
_MAX_ROUNDS = 3
_MAX_MESSAGES = 32
logger = logging.getLogger(__name__)


def _text(value: object, limit: int = 4000) -> str:
    return _clip_text(value, limit)


class CollaborationService:
    def __init__(self, repo_root: str, owner: str | Callable[[], str], *,
                 on_update: Callable[[BackgroundTask], None] | None = None):
        self.ledger = TaskLedger(repo_root)
        self._owner = owner
        self._on_update = on_update

    def owner_identity(self) -> str:
        """Resolve the current caller identity without exposing service internals."""
        owner = self._owner() if callable(self._owner) else self._owner
        if not isinstance(owner, str) or not owner.strip():
            raise CollaborationConflict("任务缺少发起 Agent 身份")
        return owner

    def _save(self, task: BackgroundTask) -> BackgroundTask:
        if not self.ledger.save(task):
            raise OSError("任务状态未能持久化；未继续执行")
        self.notify_update(task)
        return task

    def notify_update(self, task: BackgroundTask) -> None:
        """Best-effort transport notification after an independently durable save."""
        if self._on_update is not None:
            try:
                self._on_update(task)
            except Exception:  # noqa: BLE001 - transport failures do not undo durable state.
                pass

    def update_staff_action(self, task_id: str, expected_round: int, update: Callable) -> BackgroundTask:
        """Trusted staff approval adapter: mutate the existing owned task in one transaction."""
        with _LOCK:
            task = self._load(task_id, expected_round)
            from src.workflow.staff.team_roster import is_managed
            if not is_managed(task):
                raise CollaborationConflict('不是专员任务，不能写入审批状态')
            update(task)
            return self._save(task)

    def _load(self, task_id: str, expected_round: int | None = None) -> BackgroundTask:
        if not typed_id(task_id, "task"):
            raise CollaborationConflict("无效任务 ID")
        task = self.ledger.load(task_id)
        if task is None or task.kind != "delegation" or task.owner_session != self.owner_identity():
            raise CollaborationConflict("任务不存在或不属于当前发起 Agent")
        if expected_round is not None and (
            type(expected_round) is not int or expected_round != task.collaboration.get("round")
        ):
            raise CollaborationConflict("任务轮次已变化，请重新读取任务")
        return task

    def _round(self, expected_round: int) -> None:
        if type(expected_round) is not int or expected_round < 1:
            raise CollaborationConflict("必须提供当前执行轮次整数")

    def _message(self, task: BackgroundTask, kind: str, sender: str, body: str) -> None:
        state = task.collaboration
        seq = state.get("message_seq", 0) + 1
        state["message_seq"] = seq
        # A followup clears task.result. Keep the same bounded saved draft here,
        # rather than silently reducing an 8000-character result to 4000.
        limit = 8000 if kind == "submitted" else 4000
        state["messages"] = (state.get("messages", []) + [{
            "id": f"{task.id}-message-{seq}", "kind": kind, "sender": sender,
            "round": state["round"], "body": _text(body, limit), "created": _now(),
            **({"truncated": len(body) > limit} if kind == "submitted" else {}),
            **({'output': dict(state['output'])} if kind in {'submitted', 'failed', 'cancelled', 'interrupted'}
               and state.get('output', {}).get('round') == state['round'] else {}),
        }])[-_MAX_MESSAGES:]

    def create(self, prompt: str, assignee: str = "", acceptance: list[str] | None = None, *,
               task_id: str | None = None, dispatch: dict | None = None,
               dependencies: dict | None = None, chain_limits: dict | None = None,
               task_type: str = "analysis", prompt_limit: int = 4000) -> BackgroundTask:
        """``prompt_limit``：要求的长度上限。任务小组交叉审查开发改动时要带 diff，会传更大的值（≤16000）。"""
        from src.workflow.tasks.model_evidence import TASK_TYPES
        if not isinstance(task_type, str) or task_type not in TASK_TYPES:
            raise CollaborationConflict("任务类型无效")
        if not prompt.strip():
            raise CollaborationConflict("任务目标不能为空")
        if acceptance is not None and (
            not isinstance(acceptance, list) or len(acceptance) > 20
            or any(not isinstance(item, str) or not item.strip() for item in acceptance)
        ):
            raise CollaborationConflict("验收标准必须是最多 20 项的非空字符串列表")
        with _LOCK:
            if task_id and (not typed_id(task_id, "task") or self.ledger.load(task_id) is not None):
                raise CollaborationConflict("任务 ID 无效或已存在")
            task = BackgroundTask.new("delegation", _text(prompt, max(1, min(int(prompt_limit), 16000))), tid=task_id,
                                      owner_session=self.owner_identity())
            task.collaboration = {
                "assignee": assignee, "round": 1, "review": "not_submitted",
                "acceptance": [_text(item, 500) for item in acceptance or []],
                "messages": [], "message_seq": 0, "tainted": False,
                "task_type": task_type,
            }
            if dispatch is not None:
                task.collaboration["dispatch"] = dispatch
            if dependencies:
                task.dependencies = dependencies
                task.status = "waiting"
            if chain_limits is not None or (dispatch and dispatch.get("source") == "api"):
                task.chain_budget = prepare(task, self.ledger, (dependencies or {}).get("requires", []), chain_limits)
            self._message(task, "assigned", task.owner_session, prompt)
            return self._save(task)

    def get(self, task_id: str) -> BackgroundTask:
        with _LOCK:
            return self._load(task_id)

    def read_output(self, task_id: str, number: int, *, offset=0, limit=8000) -> dict:
        """Read only a saved output belonging to this caller's original task and round."""
        from src.workflow.tasks.task_outputs import TaskOutputs
        with _LOCK:
            task = self._load(task_id)
            if type(number) is not int or number < 1:
                raise CollaborationConflict('交付轮次无效')
            references = [task.collaboration.get('output'),
                          *(item.get('output') for item in task.collaboration.get('messages', []))]
            reference = next((item for item in references if isinstance(item, dict) and item.get('round') == number), None)
            if reference is None:
                raise CollaborationConflict('此轮没有完整交付文件；旧截断稿不会被当成全文')
            return TaskOutputs(self.ledger.repo_root).read(task_id, reference, offset=offset, limit=limit)

    def output_text(self, task_id: str, number: int) -> str:
        """Trusted context assembly only; the model-facing reader remains paginated."""
        from src.workflow.tasks.task_outputs import TaskOutputs
        with _LOCK:
            page = self.read_output(task_id, number, limit=1)
            return TaskOutputs(self.ledger.repo_root).text(task_id, page['output'])

    def list(self) -> list[BackgroundTask]:
        with _LOCK:
            owner = self.owner_identity()
            return [task for task in self.ledger.list()
                    if task.kind == "delegation" and task.owner_session == owner
                    and not is_private_channel_draft(task)][:100]

    def start(self, task_id: str, expected_round: int) -> BackgroundTask:
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id, expected_round)
            if task.status != "queued":
                raise CollaborationConflict("任务已经开始或结束，不能重复执行")
            if has_dependencies(task):
                validate_consumed(task, self.ledger)
            validate_reserved(task, self.ledger)
            task.collaboration.pop('queue_proof', None)
            task.status = "running"
            self._message(task, "started", task.collaboration["assignee"], "已领取任务")
            return self._save(task)

    def record_model_target(self, task_id: str, expected_round: int, target: dict) -> BackgroundTask:
        """Persist selected request metadata, not completion or provider-response proof."""
        self._round(expected_round)
        if not isinstance(target, dict) or set(target) != {"model", "provider", "evidence"} \
                or target.get("evidence") != "selected_request_target" \
                or any(not isinstance(target[key], str) or len(target[key]) > 160 for key in ("model", "provider")):
            raise CollaborationConflict("模型目标记录无效")
        from src.memory.write_policy import redact_secret_like
        with _LOCK:
            task = self._load(task_id, expected_round)
            if task.status != "running":
                raise CollaborationConflict("任务不在执行中，拒绝模型目标记录")
            task.collaboration["model_target"] = {**{key: redact_secret_like(value)[0] for key, value in target.items()},
                                                   "round": expected_round}
            return self._save(task)

    def finish(self, task_id: str, expected_round: int, result: str, *,
               error: str = "", cancelled: bool = False, tainted: bool = False,
               model_observation: dict | None = None, result_summary: str | None = None) -> BackgroundTask:
        """Save the full delivery and an optional host-generated result for the conversation."""
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id, expected_round)
            if task.status != "running":
                raise CollaborationConflict("任务不在运行中，拒绝重复提交结果")
            if has_dependencies(task):
                invalidate(task, self.ledger)
                if task.dependencies["resolution"] == "invalidated":
                    result, error, cancelled = "", task.dependencies["invalidation"]["reason"], False
                    result_summary = None
            source = task.collaboration.get('dispatch', {}).get('source')
            if result and (source == 'team' or result_summary is not None):
                from src.workflow.tasks.task_outputs import TaskOutputs
                try:
                    task.collaboration['output'] = TaskOutputs(self.ledger.repo_root).store(
                        task.id, expected_round, result, tainted=task.collaboration.get('tainted', False) or tainted)
                except (CollaborationConflict, OSError):
                    if result_summary is None:
                        raise
                    logger.warning("Could not save developer notes for task %s round %d", task.id, expected_round)
            task.status = "cancelled" if cancelled else "failed" if error or not result.strip() else "done"
            task.result = _text(result if result_summary is None else result_summary, 8000)
            task.error = _text(error, 1000)
            task.collaboration["tainted"] = task.collaboration.get("tainted", False) or tainted
            task.collaboration["review"] = "pending" if task.status == "done" else "not_submitted"
            if model_observation is not None:
                from src.workflow.tasks.model_evidence import observation
                records = task.collaboration.setdefault("model_observations", [])
                records.append(observation(task, model_observation))
                task.collaboration["model_observations"] = records[-_MAX_ROUNDS:]
            self._message(task, "submitted" if task.status == "done" else task.status,
                          task.collaboration["assignee"], task.error or task.result)
            return self._save(task)

    def review(self, task_id: str, expected_round: int, verdict: str, note: str, *, owner_approved: bool = False) -> BackgroundTask:
        self._round(expected_round)
        if verdict not in {"accept", "rework"} or not note.strip():
            raise CollaborationConflict("验收必须提供 accept/rework 和具体理由")
        with _LOCK:
            task = self._load(task_id, expected_round)
            dispatch = task.collaboration.get("dispatch", {})
            if (dispatch.get("source") == "staff" and dispatch.get("delivery") == "review"
                    and verdict == "accept" and not owner_approved):
                raise CollaborationConflict("专员的要验收任务必须由主人确认通过")
            desired = "accepted" if verdict == "accept" else "rework_requested"
            if task.status != "done":
                raise CollaborationConflict("执行未成功提交结果，不能验收")
            self._check_consumed(task)
            if task.collaboration["review"] == desired:
                return task  # Replay of the same decision has no extra side effects.
            if task.collaboration["review"] != "pending":
                raise CollaborationConflict("本轮已经验收，请勿重复改变决策")
            task.collaboration["review"] = desired
            for item in task.collaboration.get("model_observations", []):
                if item["round"] == expected_round:
                    item["review"] = desired
            self._message(task, verdict, task.owner_session, note)
            return self._save(task)

    def model_profiles(self, *, exclude: str = "") -> dict:
        from src.workflow.tasks.model_evidence import profiles
        with _LOCK:
            return profiles(self.ledger, self.owner_identity(), exclude=exclude)

    def record_model_progress(self, task_id: str, expected_round: int, metrics: dict) -> BackgroundTask:
        """Keep spent effort when a worker durably yields for an answer."""
        from src.workflow.tasks.model_evidence import observation
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id, expected_round)
            records = task.collaboration.setdefault("model_observations", [])
            if task.status != "blocked" or any(item["round"] == expected_round for item in records):
                raise CollaborationConflict("只能记录当前等待回答轮次的一次用量")
            task.collaboration["model_observations"] = (records + [observation(task, metrics)])[-_MAX_ROUNDS:]
            return self._save(task)

    def model_assessment_snapshot(self, task_id: str, expected_round: int) -> dict:
        from src.workflow.tasks.model_evidence import snapshot
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id, expected_round)
            return snapshot(task)

    def record_model_comparison(self, task_id: str, expected_round: int, expected_revision: str, report: dict) -> dict:
        """Save derived advice on the original task, never an execution authorization."""
        from src.workflow.tasks.model_evidence import revision, snapshot
        self._round(expected_round)
        if (not isinstance(report, dict) or report.get("automatic_execution") is not False
                or not isinstance(report.get("candidates"), list) or len(report["candidates"]) > 65):
            raise CollaborationConflict("模型比较记录无效")
        with _LOCK:
            task = self._load(task_id, expected_round)
            if revision(snapshot(task)) != expected_revision:
                raise CollaborationConflict("模型比较期间任务证据已变化")
            record = {**report, "revision": expected_revision, "round": expected_round, "observed_at": _now()}
            task.collaboration["model_comparison"] = record
            self._save(task)
            return record

    def model_assessment_attempt(self, task_id: str, expected_round: int) -> dict | None:
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id, expected_round)
            return next((item for item in task.collaboration.get("model_assessment_attempts", [])
                         if item["round"] == expected_round), None)

    def claim_model_assessment(self, task_id: str, expected_round: int, expected_revision: str,
                               decision: dict) -> tuple[dict, bool]:
        """Persist one claim per result revision before an optional paid judgment."""
        from src.workflow.tasks.model_evidence import revision, snapshot
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id, expected_round)
            if revision(snapshot(task)) != expected_revision:
                raise CollaborationConflict("任务证据已变化，请重新评估")
            previous = task.collaboration.get("model_assessment", {})
            if previous.get("revision") == expected_revision:
                return previous, False
            attempts = task.collaboration.setdefault("model_assessment_attempts", [])
            if decision["action"] == "judge_needed":
                attempted = next((item for item in attempts if item["round"] == expected_round), None)
                if attempted is not None:
                    return {**attempted, "action": "evidence_needed", "stale": True,
                            "reason": "本轮已经尝试评判且证据已变化；保留原记录，不自动重复调用"}, False
            record = {**decision, "revision": expected_revision, "round": expected_round,
                      "state": "running" if decision["action"] == "judge_needed" else "complete"}
            task.collaboration["model_assessment"] = record
            if decision["action"] == "judge_needed":
                task.collaboration["model_assessment_attempts"] = (attempts + [record])[-_MAX_ROUNDS:]
            self._save(task)
            return record, True

    def finish_model_assessment(self, task_id: str, expected_round: int, expected_revision: str,
                                decision: dict) -> dict:
        from src.workflow.tasks.model_evidence import revision, snapshot
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id)
            attempts = task.collaboration.get("model_assessment_attempts", [])
            attempt = next((item for item in attempts if item["round"] == expected_round
                            and item["revision"] == expected_revision), {})
            if attempt.get("state") != "running":
                raise CollaborationConflict("评估结果已过期或已经提交")
            stale = revision(snapshot(task)) != expected_revision
            record = {**decision, "revision": expected_revision, "round": expected_round, "state": "complete"}
            if stale:
                record.update(stale=True, action="evidence_needed", reason="评判期间任务证据已变化，保留计量但不应用旧建议")
            if task.collaboration.get("model_assessment", {}).get("revision") == expected_revision:
                task.collaboration["model_assessment"] = record
            task.collaboration["model_assessment_attempts"] = [
                record if item["revision"] == expected_revision else item for item in attempts]
            self._save(task)
            return record

    def ask_question(self, task_id: str, expected_round: int, question: str,
                     options: list[str] | None = None, context: str = "", *, tainted: bool = False) -> BackgroundTask:
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id, expected_round)
            self._check_consumed(task)
            item = ask(task, question, [] if options is None else options, context, tainted=tainted)
            self._message(task, "question", task.collaboration["assignee"], item["question"])
            return self._save(task)

    def answer_question(self, task_id: str, expected_round: int, question_id: str,
                        text: str) -> tuple[BackgroundTask, bool]:
        with _LOCK:
            task = self._load(task_id)
            _, replayed = validate_answer(task, expected_round, question_id, text)
            if replayed:
                return task, True
            if has_dependencies(task):
                validate_consumed(task, self.ledger)
            reserve(task, self.ledger, task.collaboration["round"] + 1)
            replayed = answer(task, expected_round, question_id, text)
            if not replayed:
                self._message(task, "answer", task.owner_session, text)
                self._save(task)
            return task, replayed

    def abort(self, task_id: str, expected_round: int, *, error: str = "", cancelled: bool = False,
              timed_out: bool = False) -> BackgroundTask:
        """Terminate queued/running external work, including cancellation before its first timeslice."""
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id, expected_round)
            if task.status not in {"waiting", "queued", "running", "blocked"} and not (timed_out and task.status == "cancelled"):
                return task
            cancel_open_questions(task)
            if isinstance(task.dependencies, dict) and task.dependencies.get("resolution") == "invalidated":
                error, cancelled = task.dependencies["invalidation"]["reason"], False
            task.status = "cancelled" if cancelled else "failed"
            task.error = _text(error, 1000)
            task.collaboration["review"] = "not_submitted"
            self._message(task, task.status, task.owner_session, task.error or "任务已取消")
            return self._save(task)

    def _check_consumed(self, task: BackgroundTask) -> None:
        if has_dependencies(task):
            if invalidate(task, self.ledger):
                self._message(task, "dependencies_invalidated", task.owner_session, task.dependencies["invalidation"]["reason"])
                self._save(task)
            validate_consumed(task, self.ledger)

    def check_execution_dependencies(self, task_id: str, expected_round: int) -> None:
        """Injected request/tool checkpoint; no model or scheduler dependency."""
        with _LOCK:
            self._check_consumed(self._load(task_id, expected_round))

    def reconcile_dependencies(self, task_id: str, expected_round: int) -> tuple[BackgroundTask, bool]:
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id, expected_round)
            changed = invalidate(task, self.ledger)
            if changed:
                self._message(task, "dependencies_invalidated", task.owner_session, task.dependencies["invalidation"]["reason"])
                self._save(task)
            return task, changed

    def followup(self, task_id: str, expected_round: int, message: str) -> BackgroundTask:
        self._round(expected_round)
        if not message.strip():
            raise CollaborationConflict("补充要求不能为空")
        with _LOCK:
            task = self._load(task_id, expected_round)
            if task.status not in {"done", "failed", "interrupted", "cancelled"}:
                raise CollaborationConflict("任务仍在执行，不能启动后续轮次")
            return self._next_round(task, "followup", message)

    def retry(self, task_id: str, expected_round: int) -> BackgroundTask:
        """Start a new ledger round for a failed attempt without adding user input."""
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id, expected_round)
            if task.status != "failed":
                raise CollaborationConflict("只能重试未完成的任务")
            return self._next_round(task, "retried", "主人重试原消息")

    def _next_round(self, task: BackgroundTask, kind: str, message: str) -> BackgroundTask:
        number = task.collaboration["round"]
        if task.collaboration["review"] == "accepted":
            raise CollaborationConflict("任务已验收；新的工作请创建新任务")
        if number >= _MAX_ROUNDS:
            raise CollaborationConflict("已达到 3 轮执行上限，请交由用户决策")
        if has_dependencies(task):
            validate_consumed(task, self.ledger)
        reserve(task, self.ledger, number + 1)
        task.collaboration["round"] = number + 1
        task.collaboration["review"] = "not_submitted"
        task.status, task.result, task.error = "queued", "", ""
        self._message(task, kind, task.owner_session, message)
        return self._save(task)

    def release_dependencies(self, task_id: str, expected_round: int) -> tuple[BackgroundTask, bool]:
        """Persist a single explicit release; failed requirements never start work."""
        self._round(expected_round)
        with _LOCK:
            task = self._load(task_id)
            state = dependency_state(task)
            if state["released_round"] == expected_round and state["resolution"] in {"consumed", "failed", "invalidated"}:
                return task, True
            if task.status != "waiting" or task.collaboration["round"] != expected_round:
                raise CollaborationConflict("任务不在等待依赖或轮次已变化")
            inputs, failure, pending = resolve(task, self.ledger)
            if pending and not failure:
                raise CollaborationConflict("前置任务尚未完成并验收；未推进")
            if not failure:
                reserve(task, self.ledger, expected_round)
            state.update(inputs=inputs if not failure else [], released_round=expected_round,
                         resolution="failed" if failure else "consumed")
            task.collaboration["tainted"] |= any(item["tainted"] for item in inputs)
            task.status = "failed" if failure else "queued"
            task.error = _text(failure, 1000)
            self._message(task, "dependency_failed" if failure else "dependencies_consumed", task.owner_session,
                          failure or "已固定并消费前置任务的验收结果版本")
            return self._save(task), False
