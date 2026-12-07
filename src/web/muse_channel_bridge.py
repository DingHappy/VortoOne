"""Isolated HTTPS ingress for the personal Muse channel trial."""
from __future__ import annotations

import asyncio
import os
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from src.web import app_personal_muse_channel as channel
from src.web.routers.computers import direct_local_request


def enabled() -> bool:
    return os.getenv("VORTOONE_MUSE_CHANNEL_TRIAL") == "1"


def public_origin() -> str | None:
    try:
        url = urlsplit(os.getenv("VORTOONE_MUSE_CHANNEL_PUBLIC_URL", ""))
        if (not url.hostname or url.username is not None or url.password is not None
                or url.path not in ("", "/") or url.query or url.fragment):
            return None
        _ = url.port
    except ValueError:
        return None
    if url.scheme == "https" or (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1")):
        return f"{url.scheme}://{url.netloc}"
    return None


def connector_url() -> str | None:
    origin = public_origin()
    return f"{origin}/openapi.json" if origin else None


app = FastAPI(title="VortoOne private channel for Muse", docs_url=None, redoc_url=None, openapi_url=None)
_bearer = HTTPBearer(auto_error=False)


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=channel.MAX_TEXT)


class _Task(BaseModel):
    taskId: str
    title: str
    prompt: str


class _Inbox(BaseModel):
    tasks: list[_Task]


class _Receipt(BaseModel):
    taskId: str
    issueId: str
    status: str
    replyId: str


def _response(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def _available(request: Request) -> bool:
    return enabled() and (request.url.scheme == "https" or direct_local_request(request))


async def _call(request: Request, auth: HTTPAuthorizationCredentials | None, action, *args):
    if not _available(request):
        return _response({"error": "not_found"}, 404)
    if auth is None or len(auth.credentials) > 120:
        return _response({"error": "unauthorized"}, 401)
    try:
        result = await asyncio.to_thread(action, os.getcwd(), auth.credentials, *args)
    except channel.MuseChannelError as exc:
        return _response({"error": exc.code}, exc.status)
    return _response({"tasks": result} if isinstance(result, list) else result)


@app.get("/openapi.json", include_in_schema=False)
async def schema(request: Request):
    if not _available(request) or not (origin := public_origin()):
        return _response({"error": "not_found"}, 404)
    return _response({**app.openapi(), "servers": [{"url": origin}]})


@app.get("/tasks", operation_id="list_channel_tasks", response_model=_Inbox,
         summary="Read only tasks explicitly assigned to this Muse connection")
async def pending(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
    return await _call(request, auth, channel.pending)


@app.post("/tasks/{task_id}/reply", operation_id="reply_to_channel_task", response_model=_Receipt,
          summary="Return a text result to its original VortoOne thread")
async def reply(task_id: str, body: _Reply, request: Request,
                auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
    return await _call(request, auth, channel.reply, task_id, body.text)
