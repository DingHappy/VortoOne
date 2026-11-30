"""测试用的旧 /api/staff 薄层。

旧 v0.2 Desktop 的 /api/staff 接口已随它停发删除（ADR-015 W2，2026-11-30）。这些接口只是专员逻辑
（提议审批、动作卡、成员对话、恢复、例行、部门笔记、额度）的一层薄包装，底下的逻辑新版 Desktop 仍在用。
为了让原有测试继续断这些逻辑的行为，这里把同样的薄层原样留在测试里，挂在一个只给测试用的应用上：
``app`` 先过同一个鉴权中间件，``/api/staff`` 由这里处理，其余请求转给真实服务。产品里不再有这组接口。
"""
import os
from typing import Literal

from fastapi import APIRouter, HTTPException, Depends, Request
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, Field

from src.workflow.staff.approvals import StaffApprovals
from src.workflow.staff.registry import StaffRegistry
from src.workflow.staff.service import staff_directory
from src.workflow.staff.owner_confirmation import owner_route

router = APIRouter()


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    approve: StrictBool
    digest: str
    nonce: str
    round: StrictInt
    instance: str


class ActionDecision(Decision):
    runtime: str
    reason: str = ''


class NoteChoice(BaseModel):
    model_config = ConfigDict(extra='forbid')
    approve: StrictBool
    digest: str


class NotesDecision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: StrictInt = 0
    selected: dict[str, NoteChoice] = Field(default_factory=dict)
    owner_text: str = ''
    public: StrictBool = False
    resume: str | None = None
    cancel_save: str | None = None


class Budgets(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: StrictInt
    daily_tokens: StrictInt
    task_tokens: StrictInt


class Status(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: str
    revision: StrictInt


class RoleMessage(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    prompt: str = Field(min_length=1, max_length=4000)
    acceptance: list[str] = Field(default_factory=list, max_length=20)
    delivery: Literal['review', 'notify'] = 'review'
    member_revision: int = Field(ge=1)
    role_revision: int = Field(ge=1)
    instance: str = Field(min_length=1, max_length=64)
    identity_digest: str = Field(pattern=r'^[a-f0-9]{64}$')


class RoleTaskDecision(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    verdict: Literal['accept', 'rework', 'stop']
    note: str = Field(min_length=1, max_length=2000)
    digest: str = Field(pattern=r'^[a-f0-9]{64}$')
    round: int = Field(ge=1, le=3)
    instance: str = Field(min_length=1, max_length=64)


class MemberProposal(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    name: str = Field(min_length=1, max_length=80)
    role: str = Field(min_length=1, max_length=64)
    role_revision: int = Field(ge=1)
    engine: str = Field(min_length=1, max_length=64)
    model: str = Field(default='', max_length=160)
    instance: str = Field(min_length=1, max_length=64)
    role_digest: str = Field(pattern=r'^[a-f0-9]{64}$')


class RoutineChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: str
    data: dict


class DevelopmentProposal(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['role', 'member']
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    project: str = ''
    role: str = ''


class RecoveryTask(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    digest: str


class RecoveryDecision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    selected: list[RecoveryTask] = Field(min_length=1, max_length=100)
    action: Literal['rework', 'abandon']
    instance: str


def _apply(action):
    try:
        return action()
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.get('/api/staff')
def directory():
    from src.workflow.staff.owner_confirmation import owner_instance
    from src.workflow.staff.approvals import digest
    approvals = StaffApprovals(os.getcwd())
    value = _apply(lambda: staff_directory(os.getcwd(), include_prompts=True))
    return {**value, 'proposals': _apply(approvals.list),
            'conversation_version': 1, 'owner_instance': owner_instance(os.getcwd()),
            'role_digests': {role['id']: digest(role) for role in value['roles']}}


def _decision_owner(request: Request):
    from src.web.auth import get_api_token, ct_eq
    token = get_api_token()
    authorization = request.headers.get('authorization', '')
    if not token or not authorization.startswith('Bearer ') or not ct_eq(authorization[7:].strip(), token):
        raise HTTPException(status_code=403, detail='审批需要携带主人令牌的 owner 写入路由')


def _conversations():
    from src.workflow.staff.conversations import StaffConversations
    return StaffConversations(os.getcwd())


@router.get('/api/staff/members/{member_id}/conversation', dependencies=[Depends(_decision_owner)])
def member_conversation(member_id: str, before: str = '', limit: int = 30, request_id: str = ''):
    return _apply(lambda: _conversations().read(member_id, before=before, limit=limit, request_id=request_id))


@router.post('/api/staff/members/{member_id}/conversation', dependencies=[Depends(_decision_owner)])
async def send_member_message(member_id: str, body: RoleMessage):
    with owner_route(os.getcwd()):
        return _apply(lambda: _conversations().submit(member_id, body.model_dump()))


@router.post('/api/staff/members/{member_id}/tasks/{task_id}/review', dependencies=[Depends(_decision_owner)])
async def review_member_task(member_id: str, task_id: str, body: RoleTaskDecision):
    with owner_route(os.getcwd()):
        return _apply(lambda: _conversations().act(member_id, task_id, body.model_dump()))


@router.post('/api/staff/member-proposals', dependencies=[Depends(_decision_owner)])
def propose_member(body: MemberProposal):
    with owner_route(os.getcwd()):
        return _apply(lambda: _conversations().propose_member(body.model_dump()))


@router.get('/api/staff/approval-stats', dependencies=[Depends(_decision_owner)])
def approval_stats(days: int = 7):
    from src.workflow.staff.approval_stats import approval_statistics
    return _apply(lambda: approval_statistics(os.getcwd(), days=days))


def _recovery():
    from src.scheduling.staff_runner import get_staff_service
    from src.workflow.staff.recovery import StaffRecovery
    return StaffRecovery(get_staff_service(os.getcwd()))


@router.get('/api/staff/recovery')
def recovery_snapshot():
    return _apply(lambda: _recovery().snapshot())


@router.post('/api/staff/recovery/decision', dependencies=[Depends(_decision_owner)])
def recovery_decision(body: RecoveryDecision):
    with owner_route(os.getcwd()):
        result = _apply(lambda: _recovery().decide([item.model_dump() for item in body.selected], body.action, body.instance))
    if body.action == 'rework':
        from src.scheduling.team_runner import get_team_runner
        from src.workflow.tasks.tasks import TaskLedger
        for item in result['results']:
            if item['status'] == 'applied':
                task = TaskLedger(os.getcwd()).load(item['id'])
                root_id = task.collaboration['dispatch'].get('root')
                if root_id:
                    runner = get_team_runner()
                    if runner:
                        runner.kick(root_id)
    return result


@router.post('/api/staff/proposals/{proposal_id}/decision', dependencies=[Depends(_decision_owner)])
def decide(proposal_id: str, body: Decision):
    with owner_route(os.getcwd()):
        result = _apply(lambda: StaffApprovals(os.getcwd()).decide(proposal_id, body.approve,
            body.digest, nonce=body.nonce, round=body.round, instance=body.instance))
    _wake_limits()
    return result


@router.post('/api/staff/development-proposals')
def propose_development(body: DevelopmentProposal):
    _owner_write()
    from src.gateway.main_conversation import main_chat_key
    from src.workflow.staff.projects import propose_development as propose
    def apply():
        owner = main_chat_key(os.getcwd())
        if not owner:
            raise ValueError('先在 Desktop 登记主要聊天，再提议开发专员')
        return propose(os.getcwd(), owner, **body.model_dump())
    return _apply(apply)


@router.put('/api/staff/members/{member_id}/status')
def set_status(member_id: str, body: Status):
    return _apply(lambda: StaffRegistry(os.getcwd()).set_member_status(member_id, body.status, body.revision))


def _actions():
    from src.scheduling.staff_runner import get_staff_service
    return get_staff_service(os.getcwd()).actions


@router.get('/api/staff/actions/{task_id}')
def action_card(task_id: str):
    return _apply(lambda: _actions().view(task_id))


@router.post('/api/staff/actions/{task_id}/{action_id}/decision', dependencies=[Depends(_decision_owner)])
def decide_action(task_id: str, action_id: str, body: ActionDecision):
    with owner_route(os.getcwd()):
        return _apply(lambda: _actions().decide(task_id, action_id, approve=body.approve,
            expected_digest=body.digest, reason=body.reason, nonce=body.nonce,
            round=body.round, instance=body.instance, runtime=body.runtime))


def _owner_write():
    from src.web.auth import get_api_token
    if not get_api_token():
        raise HTTPException(status_code=403, detail='部门笔记和额度设置需要已认证的主人连接')


@router.get('/api/staff/routines')
def routine_list(migration_timezone: str = ''):
    from datetime import datetime, timezone
    from src.scheduling.routine_schedule import RoutineSchedule
    from src.workflow.staff.routines import Routines
    from src.workflow.staff.routine_migration import RoutineMigration
    from src.workflow.tasks.tasks import TaskLedger
    def read():
        routines = Routines(os.getcwd())
        value, items = routines.read(), []
        for item in value['routines']:
            following = RoutineSchedule(item['schedule'], item['timezone']).next(datetime.now(timezone.utc), item['state']['cursor'])
            previous = TaskLedger(os.getcwd()).load(item['state']['last_task']) if item['state'].get('last_task') else None
            items.append({**{k: v for k, v in item.items() if k not in {'binding', 'owner'}},
                'member_name': item['binding']['member']['name'], 'role_title': item['binding']['role']['title'],
                'next': following.isoformat() if following and item['enabled'] and not item['retired'] and not item['state'].get('error') else None,
                'last_delivery': {'id': previous.id, 'status': previous.status, 'created': previous.created,
                                  'result': previous.result, 'error': previous.error} if previous else None})
        return {'revision': value['revision'], 'timezone': value['timezone'],
                'items': items, 'migrations': value['migrations'],
                'migration': RoutineMigration(os.getcwd()).plan(migration_timezone) if migration_timezone else None,
                'scheduler_enabled': os.getenv('VORTOONE_CRON', '').lower() in {'1', 'true', 'yes', 'on'}}
    return _apply(read)


@router.put('/api/staff/routines')
def change_routine(body: RoutineChange):
    _owner_write()
    from src.workflow.staff.routines import Routines
    from src.gateway.main_conversation import main_chat_key
    routines, data = Routines(os.getcwd()), body.data
    def apply():
        if body.action == 'timezone' and set(data) == {'timezone', 'revision'}:
            return routines.configure_timezone(data['timezone'], data['revision'])
        if body.action == 'status' and set(data) == {'id', 'revision', 'enabled'}:
            return routines.control(data['id'], data['revision'], enabled=data['enabled'])
        if body.action == 'delete' and set(data) == {'id', 'revision'}:
            return routines.control(data['id'], data['revision'], retire=True)
        if body.action in {'propose', 'migration'} and set(data) == {'definition', 'reason'}:
            owner = main_chat_key(os.getcwd())
            if owner is None:
                raise ValueError('先在 Desktop 登记主要聊天，再提议例行工作')
            return StaffApprovals(os.getcwd()).propose(owner,
                'routine' if body.action == 'propose' else 'routine_migration', data['definition'], data['reason'])
        raise ValueError('操作或参数不匹配；不能经管理接口直接增加权限或跳过批准')
    return _apply(apply)


def _wake_limits():
    from src.scheduling.staff_runner import get_staff_service
    try:
        get_staff_service(os.getcwd()).wake_budgets()
    except ValueError:
        pass


@router.get('/api/staff/departments/{department_id}')
def department_detail(department_id: str):
    from src.workflow.staff.notes import StaffNotes
    from src.workflow.staff.budgets import StaffBudgets
    from src.workflow.tasks.tasks import TaskLedger, is_private_channel_draft
    def read():
        registry = StaffRegistry(os.getcwd())
        department = registry.department(department_id)
        records = TaskLedger(os.getcwd()).list(limit=501)
        tasks = [t for t in records[:500]
                 if t.collaboration.get('dispatch', {}).get('department') == department_id
                 and not is_private_channel_draft(t)]
        budgets = StaffBudgets(os.getcwd())
        notes = StaffNotes(os.getcwd()).inspect(department_id)
        department['notes_revision'] = notes['current']['revision']
        try:
            usage = budgets.usage()
        except (OSError, ValueError):
            usage = {'error': '用量不可核对，不能推断为零'}
        return {'department': department, 'members': [registry.member(x) for x in department['members']],
            'roles': [registry.role(registry.member(x)['role']) for x in department['members']],
            'tasks': [{**t.to_dict(), 'created_at': t.created, 'updated_at': t.updated} for t in tasks],
            'tasks_complete': len(records) < 501,
            'notes': notes, 'usage': usage,
            'budget_settings': budgets.settings()}
    return _apply(read)


@router.post('/api/staff/departments/{department_id}/notes/decision')
def notes_decision(department_id: str, body: NotesDecision):
    from src.workflow.staff.notes import StaffNotes
    _owner_write()
    def apply():
        notes = StaffNotes(os.getcwd())
        if body.resume or body.cancel_save:
            if body.selected or body.owner_text or body.public or body.revision:
                raise ValueError('完成原保存时不能附加新决定')
            if body.resume and body.cancel_save:
                raise ValueError('完成和取消不能同时选择')
            if body.cancel_save:
                return notes.cancel_save(department_id, body.cancel_save)
            return notes.resume(department_id, body.resume)
        return notes.decide(department_id, {key: value.model_dump() for key, value in body.selected.items()},
            body.revision, owner_text=body.owner_text, public=body.public)
    return _apply(apply)


@router.put('/api/staff/budgets')
def configure_budgets(body: Budgets):
    from src.workflow.staff.budgets import StaffBudgets
    _owner_write()
    result = _apply(lambda: StaffBudgets(os.getcwd()).configure(
        {'daily_tokens': body.daily_tokens, 'task_tokens': body.task_tokens}, body.revision))
    _wake_limits()
    return result


def _app():
    from fastapi import FastAPI
    from src.web.auth import auth_middleware
    from src.web.server import app as real
    harness = FastAPI()
    harness.middleware("http")(auth_middleware)
    harness.include_router(router)
    harness.mount("/", real)
    return harness


app = _app()
