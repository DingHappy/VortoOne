"""Owner-local routes for native Codex sessions without an Agent."""
from __future__ import annotations

import asyncio
import json
import socket
from hashlib import sha256
from uuid import UUID

from fastapi import Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse, Response, StreamingResponse

from src.web import member_auth
from src.workflow.home_identity import ensure_home_identity
from src.workflow.staff.codex_external_catalog import ExternalCodexCatalog, ExternalCodexError
from src.workflow.staff.codex_session_control import ControlError, enabled

from ._common import _ORG, _NotThisHome, _error, _local_personal_codex_owner, _personal_codex_sessions, _root
from .agents import _CodexWorkSource

_EXTERNAL = _ORG + "/personal-codex/external"
_SESSIONS = _EXTERNAL + "/sessions"
_SESSION = _SESSIONS + "/{ref}"
_PRIVATE = {"Cache-Control": "no-store"}


class _PrivateRoute(APIRoute):
    def get_route_handler(self):
        route = super().get_route_handler()

        async def handle(request):
            try:
                response = await route(request)
            except RequestValidationError:
                response = _error(422, "invalid", "本机 Codex 操作参数无效")
            response.headers.update(_PRIVATE)
            return response

        return handle


router = member_auth.MemberAPIRouter(route_class=_PrivateRoute)


class _Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    commandId: UUID


class _ConnectSession(_Command):
    sourceVersion: str = Field(min_length=1, max_length=256)


class _Association(_ConnectSession):
    agentId: str | None = Field(default=None, min_length=1, max_length=120)
    work: _CodexWorkSource | None = None
    summary: str | None = Field(default=None, min_length=1, max_length=12000)


def _owner_scope(root: str, request: Request) -> tuple[str, str]:
    if not _local_personal_codex_owner(root, request):
        raise ControlError("local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区", status=403)
    home = ensure_home_identity(root)
    scope = "\0".join((home["home_instance_id"], home["trust_epoch"], socket.gethostname()))
    return member_auth.principal(request, root).id, sha256(scope.encode()).hexdigest()


async def _run(org_id, request, action, *, status=200):
    try:
        root = _root(org_id)
        owner, device = _owner_scope(root, request)
        catalog = ExternalCodexCatalog(root, owner, device)

        def authorize():
            if _owner_scope(root, request) != (owner, device):
                raise ControlError("local_owner_required", "工作区所有者授权已变化", status=403)

        result = await action(root, catalog, authorize)
        authorize()
        if isinstance(result, Response):
            return result
        return JSONResponse(result, status_code=status, headers=_PRIVATE)
    except _NotThisHome:
        result = _error(404, "not_found", "没有这个空间")
    except (ControlError, ExternalCodexError) as error:
        result = _error(error.status, error.code, str(error))
    except PermissionError:
        result = _error(403, "forbidden", "当前操作已失去授权")
    except (LookupError, ValueError, OSError):
        result = _error(409, "unavailable", "当前会话或授权已变化，请刷新后核对")
    result.headers.update(_PRIVATE)
    return result


def _write_authorization(catalog, record, authorize):
    def check():
        authorize()
        catalog.assert_current(record)
        if not enabled():
            raise ControlError("runtime_disabled", "本机尚未启用实时 Codex 会话")

    return check


@router.get(_EXTERNAL)
async def external_codex_status(org_id: str, request: Request):
    async def action(_, catalog, authorize):
        from src.workflow.staff.codex_external_shared import shared_available

        return {**await catalog.status(), "sharedAvailable": enabled() and shared_available(),
                "associationAvailable": enabled()}

    return await _run(org_id, request, action)


@router.post(_EXTERNAL + "/connect")
async def connect_external_codex(org_id: str, request: Request):
    async def action(root, catalog, authorize):
        from src.workflow.staff.codex_external_control import external_mutation
        from src.workflow.staff.codex_external_shared import shared_available

        async with external_mutation(root):
            authorize()
            return {**await catalog.connect(), "sharedAvailable": enabled() and shared_available(),
                    "associationAvailable": enabled()}

    return await _run(org_id, request, action)


@router.post(_EXTERNAL + "/disconnect")
async def disconnect_external_codex(org_id: str, request: Request):
    async def action(root, catalog, authorize):
        from src.workflow.staff import codex_external_shared as shared
        from src.workflow.staff.codex_external_control import external_mutation, prepare_disconnect

        async with external_mutation(root):
            await prepare_disconnect(root, catalog, authorize)
            await shared.disconnect(root)
            authorize()
            return await catalog.disconnect()

    return await _run(org_id, request, action)


@router.get(_SESSIONS)
async def list_external_codex(org_id: str, request: Request, cursor: str | None = Query(None, max_length=4096),
                              project: str | None = Query(None, max_length=250)):
    async def action(_, catalog, authorize):
        return await catalog.list_sessions(cursor=cursor, project=project)

    return await _run(org_id, request, action)


@router.get(_SESSION + "/history")
async def external_codex_history(org_id: str, ref: str, request: Request,
                                 cursor: str | None = Query(None, max_length=4096)):
    async def action(root, catalog, authorize):
        from src.workflow.staff import codex_external_shared as shared
        from src.workflow.staff.codex_external_control import control_mode

        result, record = await catalog.history_with_record(ref, cursor=cursor)
        mode = "shared" if shared.attached(root, record) else control_mode(root, record)
        return {**result, "control": mode}

    return await _run(org_id, request, action)


@router.post(_SESSION + "/continue")
async def continue_external_codex(org_id: str, ref: str, body: _ConnectSession, request: Request):
    async def action(root, catalog, authorize):
        from src.workflow.staff import codex_external_shared as shared
        from src.workflow.staff.codex_external_control import continue_session, external_mutation

        async with external_mutation(root):
            record = await catalog.resolve(ref)
            if shared.attached(root, record):
                raise ControlError("shared_session", "请先断开共享操作")
            return await continue_session(root, record, command_id=str(body.commandId),
                                          expected_version=body.sourceVersion,
                                          authorize=_write_authorization(catalog, record, authorize))

    return await _run(org_id, request, action)


@router.post(_SESSION + "/shared")
async def share_external_codex_control(org_id: str, ref: str, body: _ConnectSession, request: Request):
    async def action(root, catalog, authorize):
        from src.workflow.staff import codex_external_shared as shared
        from src.workflow.staff.codex_external_control import control_mode, external_mutation

        async with external_mutation(root):
            record = await catalog.resolve(ref)
            if control_mode(root, record) == "controlled":
                raise ControlError("already_controlled", "请先将会话归还 Codex")
            return await shared.attach(root, record, command_id=str(body.commandId),
                                       expected_version=body.sourceVersion,
                                       authorize=_write_authorization(catalog, record, authorize))

    return await _run(org_id, request, action)


@router.post(_SESSION + "/return-to-codex")
async def return_external_codex(org_id: str, ref: str, body: _Command, request: Request):
    async def action(root, catalog, authorize):
        from src.workflow.staff import codex_external_shared as shared
        from src.workflow.staff.codex_external_control import external_mutation, return_session

        async with external_mutation(root):
            record = await catalog.resolve(ref)

            def check():
                authorize()
                catalog.assert_current(record)

            if shared.attached(root, record) or shared.has_return_receipt(root, record, str(body.commandId)):
                return await shared.detach(root, record, command_id=str(body.commandId), authorize=check)
            return await return_session(root, record, command_id=str(body.commandId), authorize=check)

    return await _run(org_id, request, action)


async def _controlled(org_id, ref, request, action, *, status=200):
    async def run(root, catalog, authorize):
        from src.workflow.staff import codex_external_shared as shared
        from src.workflow.staff.codex_external_control import session_control

        record = await catalog.resolve(ref)
        connection = shared.attached(root, record)
        control, config = (connection, None) if connection else session_control(root, record)

        def check_read():
            authorize()
            catalog.assert_current(record)

        result = await action(control, config, check_read, _write_authorization(catalog, record, authorize))
        check_read()
        return result

    return await _run(org_id, request, run, status=status)


@router.get(_SESSION + "/runtime")
async def external_codex_runtime(org_id: str, ref: str, request: Request):
    async def action(control, config, check_read, check_write):
        return await control.runtime()

    return await _controlled(org_id, ref, request, action)


@router.get(_SESSION + "/events")
async def external_codex_events(org_id: str, ref: str, request: Request, after: int = Query(0, ge=0)):
    async def action(control, config, check_read, check_write):
        if "text/event-stream" not in request.headers.get("accept", ""):
            return await control.events(after)

        async def stream():
            sequence = after
            while not await request.is_disconnected():
                try:
                    check_read()
                    page = await control.events(sequence)
                except (ControlError, ExternalCodexError, OSError, ValueError):
                    return
                events = page.get("events", [])
                if events:
                    sequence = events[-1]["seq"]
                yield f"id: {sequence}\ndata: {json.dumps(page, ensure_ascii=False)}\n\n"
                if page.get("gap") or page.get("reset"):
                    return
                await asyncio.sleep(0.6)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={**_PRIVATE, "X-Accel-Buffering": "no"})

    return await _controlled(org_id, ref, request, action)


@router.get(_SESSION + "/control-history")
async def external_codex_control_history(org_id: str, ref: str, request: Request,
                                         cursor: str | None = Query(None, max_length=4096)):
    async def action(control, config, check_read, check_write):
        return await control.history(int(cursor) if cursor and cursor.isdecimal() else cursor)

    return await _controlled(org_id, ref, request, action)


@router.post(_SESSION + "/commands", status_code=202)
async def external_codex_command(org_id: str, ref: str, request: Request, body: dict):
    async def action(control, config, check_read, check_write):
        check_write()
        return await control.command(body, authorize=check_write, config=config)

    return await _controlled(org_id, ref, request, action, status=202)


@router.get(_SESSION + "/commands/{command_id}")
async def external_codex_receipt(org_id: str, ref: str, command_id: UUID, request: Request):
    async def action(control, config, check_read, check_write):
        return await control.receipt(str(command_id))

    return await _controlled(org_id, ref, request, action)


@router.get(_SESSION + "/association")
async def external_codex_association(org_id: str, ref: str, request: Request):
    async def action(root, catalog, authorize):
        from src.workflow.staff.codex_external_associations import read_association

        record = await catalog.resolve(ref)
        return await asyncio.to_thread(read_association, root, member_auth.principal(request, root), record)

    return await _run(org_id, request, action)


@router.post(_SESSION + "/association")
async def associate_external_codex(org_id: str, ref: str, body: _Association, request: Request):
    async def action(root, catalog, authorize):
        from src.utils.async_ops import await_thread
        from src.workflow.staff.codex_external_associations import set_association
        from src.workflow.staff.codex_external_control import external_mutation

        async with external_mutation(root):
            record = await catalog.resolve(ref)
            return await await_thread(set_association, root, member_auth.principal(request, root), record,
                                      str(body.commandId), body.sourceVersion, agent_id=body.agentId,
                                      work=body.work.model_dump(exclude_none=True) if body.work else None,
                                      summary=body.summary, sessions=lambda agent: _personal_codex_sessions(root, agent),
                                      authorize=_write_authorization(catalog, record, authorize))

    return await _run(org_id, request, action)


@router.delete(_SESSION + "/association")
async def unlink_external_codex(org_id: str, ref: str, commandId: UUID, request: Request):
    async def action(root, catalog, authorize):
        from src.utils.async_ops import await_thread
        from src.workflow.staff.codex_external_associations import unlink_association
        from src.workflow.staff.codex_external_control import external_mutation

        async with external_mutation(root):
            record = await catalog.resolve(ref)

            def check():
                authorize()
                catalog.assert_current(record)

            return await await_thread(unlink_association, root, member_auth.principal(request, root), record,
                                      str(commandId), authorize=check)

    return await _run(org_id, request, action)
