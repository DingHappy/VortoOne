"""Thin authenticated HTTP adapter for the durable dispatch service."""
from __future__ import annotations

import os
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from src.workflow.tasks.errors import CollaborationConflict
from src.workflow.tasks.dispatch import DispatchBusy
from src.web.task_dispatch import get_dispatch_service

router = APIRouter(prefix="/api/delegations", tags=["Task dispatch"])


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session: str = Field(min_length=1, max_length=124)
    request_id: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=4000)
    agent: str = Field(default="", max_length=120)
    acceptance: list[str] = Field(default_factory=list, max_length=20)
    max_steps: int = Field(default=12, ge=1, le=12)
    timeout_seconds: int = Field(default=300, ge=1, le=600)


class RoundAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session: str = Field(min_length=1, max_length=124)
    round: int = Field(ge=1, le=3)


class Review(RoundAction):
    verdict: Literal["accept", "rework"]
    note: str = Field(min_length=1, max_length=2000)


class Followup(RoundAction):
    message: str = Field(min_length=1, max_length=4000)


class QuestionAnswer(RoundAction):
    question_id: str = Field(min_length=1, max_length=80, pattern=r"^question-[A-Za-z0-9_-]+$")
    answer: str = Field(min_length=1, max_length=2000)


def _http_error(error):
    status = 429 if isinstance(error, DispatchBusy) else 409 if isinstance(error, CollaborationConflict) else 503 if isinstance(error, OSError) else 400
    return HTTPException(status_code=status, detail=str(error))


def _view(task) -> dict:
    from src.workflow.tasks.handoffs import completion_state
    from src.workflow.tasks.task_questions import question_views
    return {"id": task.id, "status": task.status, "session": task.owner_session,
            "prompt": task.prompt, "agent": task.collaboration["assignee"],
            "round": task.collaboration["round"], "review": task.collaboration["review"],
            "acceptance": task.collaboration["acceptance"], "result": task.result, "error": task.error,
            "messages": task.collaboration["messages"], "created": task.created, "updated": task.updated,
            "handling": completion_state(task),
            "questions": question_views(task),
            "limits": {key: task.collaboration["dispatch"][key] for key in ("max_steps", "timeout_seconds")},
            "result_url": f"/api/delegations/{task.id}?session={task.owner_session}"}


@router.get("/capabilities")
async def capabilities():
    from dataclasses import asdict
    from src.agents.subagents import registry_for
    from src.llm.client import LLMClient
    from src.llm.hard_budget import CheckLimits, check_budget_support
    roles = registry_for(os.getcwd()).specs.values()
    # The production factory still returns the generic client. Never infer a
    # reliable token bound from context_usage or SDK/OpenAI compatibility.
    check_support = check_budget_support(LLMClient)
    from src.agents.external_workers import workers_summary
    from src.utils.async_ops import await_thread
    external = await await_thread(workers_summary)   # 登录检查要起子进程：丢线程，且有缓存
    return {"version": 1, "mode": "read", "default_agent": "read-only researcher",
            "external_workers": external,
            "questions": {"available": True, "max_questions": 2, "expires_seconds": 86400,
                          "answer_uses_next_round": True, "answerer": "owner"},
            "automatic_check": {**check_support, "available": False,
                                "limits": asdict(CheckLimits()),
                                "integration": "qualified_provider_required"},
            "agents": [{"name": role.name, "description": role.description}
                       for role in roles if role.tools == "read"],
            "limits": {"max_steps": 12, "timeout_seconds": 600, "max_rounds": 3,
                       "active_tasks": 100}}


@router.post("", status_code=202)
async def submit(body: Submission):
    try:
        task, replayed = get_dispatch_service().submit(**body.model_dump())
        return {**_view(task), "replayed": replayed}
    except (ValueError, OSError) as error:
        raise _http_error(error) from error


@router.get("")
async def list_delegations(session: str = Query(min_length=1, max_length=124)):
    try:
        return {"tasks": [_view(task) for task in get_dispatch_service().list(session)]}
    except ValueError as error:
        raise _http_error(error) from error


@router.get("/{task_id}")
async def get(task_id: str, session: str = Query(min_length=1, max_length=124)):
    try:
        return _view(get_dispatch_service().get(session, task_id))
    except CollaborationConflict as error:
        raise HTTPException(status_code=404, detail="任务不存在或不属于该会话") from error
    except ValueError as error:
        raise _http_error(error) from error


@router.post("/{task_id}/review")
async def review(task_id: str, body: Review):
    try:
        return _view(get_dispatch_service().review(body.session, task_id, body.round, body.verdict, body.note))
    except (ValueError, OSError) as error:
        raise _http_error(error) from error


@router.post("/{task_id}/cancel")
async def cancel(task_id: str, body: RoundAction):
    try:
        return _view(await get_dispatch_service().cancel(body.session, task_id, body.round))
    except (ValueError, OSError) as error:
        raise _http_error(error) from error


@router.post("/{task_id}/answer", status_code=202)
async def answer_question(task_id: str, body: QuestionAnswer):
    try:
        task, replayed = get_dispatch_service().answer_question(
            body.session, task_id, body.round, body.question_id, body.answer)
        return {**_view(task), "replayed": replayed, "answered_question_id": body.question_id}
    except (ValueError, OSError) as error:
        raise _http_error(error) from error


