import json
from datetime import datetime, timedelta, timezone

import pytest

from src.agents.agent_loop import MainAgent
from src.workflow.tasks.collaboration import CollaborationService
from src.workflow.tasks.errors import CollaborationConflict
from src.workflow.tasks.handoffs import CompletionInbox, completion_state
from src.workflow.tasks.task_questions import question_views
from src.workflow.tasks.tasks import TaskLedger


def blocked(root, owner="sid-owner"):
    service = CollaborationService(str(root), owner)
    task = service.create("研究部署配置", dispatch={"source": "api", "max_steps": 4, "timeout_seconds": 30})
    service.start(task.id, 1)
    task = service.ask_question(task.id, 1, "应检查哪个环境？", ["测试环境", "生产环境"], "已定位 config.py", tainted=True)
    return service, task, task.collaboration["questions"][0]["id"]


def test_question_and_answer_persist_with_separate_execution_review_and_handling(tmp_path):
    service, task, qid = blocked(tmp_path)
    assert task.status == "blocked" and task.collaboration["review"] == "not_submitted"
    assert completion_state(task) is None
    assert CompletionInbox(str(tmp_path), "sid-owner").pending() == []
    service = CollaborationService(str(tmp_path), "sid-owner")
    assert service.get(task.id).collaboration["questions"][0]["context"] == "已定位 config.py"
    answered, replayed = service.answer_question(task.id, 1, qid, "测试环境")
    assert not replayed and answered.status == "queued" and answered.collaboration["round"] == 2
    assert answered.collaboration["tainted"] is True
    before = answered.to_dict()
    replay, repeated = service.answer_question(task.id, 1, qid, "测试环境")
    assert repeated and replay.to_dict() == before
    with pytest.raises(CollaborationConflict):
        service.answer_question(task.id, 1, qid, "生产环境")
    service.start(task.id, 2)
    finished = service.finish(task.id, 2, "已完成研究")
    assert finished.collaboration["review"] == "pending"
    assert service.answer_question(task.id, 1, qid, "测试环境")[1]
    with pytest.raises(CollaborationConflict):
        service.finish(task.id, 1, "迟到结果")


@pytest.mark.parametrize("change", ["owner", "round", "question", "cancelled", "expired", "corrupt_expiry", "identity"])
def test_invalid_answers_do_not_resume(tmp_path, change):
    service, task, qid = blocked(tmp_path)
    number = 1
    if change == "owner":
        service = CollaborationService(str(tmp_path), "sid-other")
    elif change == "round":
        number = 2
    elif change == "question":
        qid = "question-other"
    elif change == "cancelled":
        service.abort(task.id, 1, cancelled=True)
    else:
        question = task.collaboration["questions"][0]
        if change == "expired":
            question["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        elif change == "corrupt_expiry":
            question["expires_at"] = "broken"
        else:
            question["task_id"] = "task-other"
        service.ledger.save(task)
    before = service.ledger.load(task.id).to_dict()
    with pytest.raises(CollaborationConflict):
        service.answer_question(task.id, number, qid, "测试环境")
    assert service.ledger.load(task.id).to_dict() == before


def test_expiry_projection_cancel_and_question_round_limit(tmp_path):
    service, task, qid = blocked(tmp_path)
    service.answer_question(task.id, 1, qid, "测试")
    service.start(task.id, 2)
    task = service.ask_question(task.id, 2, "目标版本？")
    second = task.collaboration["questions"][-1]["id"]
    service.answer_question(task.id, 2, second, "v2")
    service.start(task.id, 3)
    with pytest.raises(CollaborationConflict, match="轮次"):
        service.ask_question(task.id, 3, "再问一次？")
    other, task, _ = blocked(tmp_path)
    task.collaboration["questions"][0]["expires_at"] = "invalid"
    other.ledger.save(task)
    assert question_views(task)[0]["status"] == "expired"
    cancelled = other.abort(task.id, 1, cancelled=True)
    assert cancelled.status == "cancelled" and cancelled.collaboration["questions"][0]["status"] == "expired"


@pytest.mark.parametrize("field,value", [("question", " "), ("question", True), ("question", "x" * 2001),
                                         ("options", ["x"] * 4), ("options", [False]), ("context", {})])
def test_question_validation_leaves_running_state(tmp_path, field, value):
    service = CollaborationService(str(tmp_path), "sid-owner")
    task = service.create("研究", dispatch={"source": "api"})
    service.start(task.id, 1)
    args = {"question": "环境？", "options": [], "context": ""}
    args[field] = value
    with pytest.raises(CollaborationConflict):
        service.ask_question(task.id, 1, **args)
    assert service.get(task.id).status == "running"


def test_failed_question_and_answer_save_never_publish_success(tmp_path, monkeypatch):
    updates = []
    service, task, qid = blocked(tmp_path)
    service._on_update = updates.append
    with monkeypatch.context() as patch:
        patch.setattr(TaskLedger, "save", lambda *args: False)
        with pytest.raises(OSError):
            service.answer_question(task.id, 1, qid, "测试")
    assert service.get(task.id).status == "blocked" and updates == []
    service.answer_question(task.id, 1, qid, "测试")
    service.start(task.id, 2)
    updates.clear()
    with monkeypatch.context() as patch:
        patch.setattr(TaskLedger, "save", lambda *args: False)
        with pytest.raises(OSError):
            service.ask_question(task.id, 2, "版本？")
    assert service.get(task.id).status == "running" and updates == []


@pytest.mark.asyncio
async def test_native_question_yields_and_permission_denial_never_writes(tmp_path):
    from src.agents.backends.execution import ExecutionState
    from src.agents.permissions import Permissions
    from src.agents.task_questions import build_question_tool
    from src.agents.tool import ToolTurnYield
    service = CollaborationService(str(tmp_path), "sid-owner")
    task = service.create("研究", dispatch={"source": "api"})
    task = service.start(task.id, 1)
    tool = build_question_tool(service, task)
    args = {"question": "环境？", "options": [], "context": "已有证据"}

    class LLM:
        calls = 0

        async def chat(self, messages, tools=None, **kwargs):
            self.calls += 1
            assert tools is not None
            return {"content": "", "tool_calls": [{"id": "question-call", "name": tool.name, "arguments": json.dumps(args)}]}

    denied = MainAgent([tool], permissions=Permissions([(tool.name, None)]))
    result = await denied._run_tool(tool.name, args, "plan", lambda _: None)
    assert "权限拦截" in result and service.get(task.id).status == "running"
    llm = LLM()
    agent = MainAgent([tool], llm=llm, native=True)
    with pytest.raises(ToolTurnYield):
        await agent.run_turn("请研究")
    assert llm.calls == 1 and service.get(task.id).status == "blocked"
    report = agent.execution_report
    assert report.state == ExecutionState.WAITING_USER
    assert report.result is None and report.error is None
    assert report.progress.summary
