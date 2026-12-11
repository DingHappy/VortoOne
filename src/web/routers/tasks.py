"""后台任务路由：列出与查看共享任务池里的任务（委派等），外加通知台账、IM 状态与转发、调度循环。

运行时是 src/workflow/tasks/tasks.TaskRunner，台账 write-ahead 落 .vortoone/tasks/<id>.json。
后台开发任务（dev_auto 流水线、提交 / 回答 / 审查 / 开 PR）已随隔离开发流水线退役（ADR-015 W3，2026-12-01）。
"""
import os

from src.web.deps import *  # noqa: F401,F403
from src.web import task_events
from src.workflow.tasks.tasks import is_private_managed_codex

router = APIRouter()

# 进程内单例运行时（绑到 server 的 cwd）。lifespan 里 recover()；测试可覆盖 _RUNNER / _worker。
_RUNNER = None


def get_runner():
    """Return the shared Runtime runner (or an explicit test override)."""
    if _RUNNER is not None:
        return _RUNNER
    from src.web.runtime import get_services
    return get_services().runner


def _task_view(t, *, worktrees=None) -> dict:
    from src.workflow.tasks.worktree_sessions import task_session_view

    return task_session_view(os.getcwd(), t, worktrees=worktrees)


def _task_snapshot() -> list[dict]:
    """Join one Git worktree snapshot onto every durable task without N Git scans."""
    from src.workflow.tasks.worktree_sessions import list_worktree_sessions

    worktrees = list_worktree_sessions(os.getcwd())
    return [_task_view(task, worktrees=worktrees) for task in get_runner().list() if not is_private_managed_codex(task)]


@router.get("/api/tasks")
async def list_tasks_bg():
    """列出后台任务（按最近更新排序）。"""
    return {"tasks": _task_snapshot()}


@router.get("/api/tasks/{tid}")
async def get_task_bg(tid: str):
    t = get_runner().get(tid)
    if t is None or is_private_managed_codex(t):
        raise HTTPException(status_code=404, detail=f"无此任务 {tid}")
    return _task_view(t)


# ---- 通知台账：daemon 路径（scheduler 里的 cron/heartbeat）的投递终点，绝不静默丢 ----
# cron 的 announce=im 结果、heartbeat 的 surfaced 发现，此前在常驻 scheduler 里没接 notify → 无声消失
# （codex 审 #129）。台账本体已下沉到 src/scheduling/notices.py（CLI 与调度循环都要写它，不该为了
# 记一条通知去导入 FastAPI 层），这里只保留 REST 出口 + 旧入口再导出。
from src.scheduling.notices import MAX_NOTICES as _MAX_NOTICES  # noqa: E402
from src.scheduling.notices import load_notices, record_notice, set_notice_broadcaster  # noqa: E402,F401


@router.get("/api/notices")
async def get_notices(limit: int = 50):
    """查询后台通知台账（cron 结果 / heartbeat 发现），新的在前。"""
    return {"notices": load_notices(os.getcwd(), max(1, min(int(limit), _MAX_NOTICES)))}


@router.post("/api/im/notify")
async def relay_owner_notice(body: dict):
    """同机其他服务（常驻助理）借本服务的 IM 推一条通知给主人：记台账、推 IM、没送到排补发。

    只是提醒通道：不授予任何确认/下发权限。与所有 /api/* 一样要令牌；agent 的联网工具只能
    GET 公网地址，够不到这里。
    """
    text = str((body or {}).get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="缺少 text")
    source = str((body or {}).get("source") or "relay").strip()[:40] or "relay"
    if text.startswith("🔔 "):
        text = text[2:].strip()           # 转发方的投递器已经加过铃铛
    from src.scheduling.notices import make_notifier
    # relay=False：只在本进程投递（没送到就排补发），绝不再转出去——两个服务互指也不会成环
    timed = (body or {}).get("timed") is True          # 主人定了时间的提醒：不按本机安静时段攒着
    accepted = await make_notifier(os.getcwd(), source=source, relay=False)(text[:3000], timed=timed)
    if not accepted:
        raise HTTPException(status_code=503, detail="通知未发送且无法保存补发，请稍后重试")
    return {"ok": True}


@router.get("/api/im/status")
async def get_im_status():
    """内嵌 IM 桥的活性快照（连着没 / 多久没收到帧 / 重连过几次 / 有几条通知没补发出去）。

    为什么需要它：2026-07-28 的事故是"**发不出去**"，它的镜像盲区是"**连接死了收不到**"——
    长连断掉后 poll 循环自己退避重连（对的），但此前没有任何面能看出来，表现又是"机器人装死"。
    `vc doctor` 读这个端点。

    **走正常鉴权**（不像 /api/health/quick 那样免鉴权）：虽然快照里刻意不含凭证与会话标识，
    但"桥在不在、忙不忙"属于运维内情，不该挂在匿名面上。
    """
    from src.gateway.im_service import bridge_liveness
    return bridge_liveness()


def make_notifier(cwd: str):
    """造调度通知投递器（三路，**绝不静默丢**——codex 审 #129）：
    ①持久台账（GET /api/notices 可查）②WS 广播 ③IM 推 owner（serve 内嵌 bridge 时，PR-5 收口）。

    实现已上移到 `src.scheduling.notices`（agents 层的 cron 工具也要用它，不该为推一条通知
    导入 FastAPI 层）。这里保留同名再导出，旧调用方不变。
    """
    from src.scheduling.notices import make_notifier as _make
    return _make(cwd)


async def scheduler_loop(stop_event):
    from src.scheduling.scheduler import scheduler_loop as run_scheduler
    cwd = os.getcwd()
    await run_scheduler(stop_event, cwd=cwd, runner=get_runner(), notify=make_notifier(cwd))


task_events.set_task_snapshot_provider(_task_snapshot)
# 调用时再查 task_events.broadcast_notice（而非注册时绑定函数对象），替换/打桩都能生效。
set_notice_broadcaster(lambda text: task_events.broadcast_notice(text))

# 团队工具（ADR-038 第 2 步）：外部 harness 经临时 MCP 调用时，由 web 层读频道、以 agent 身份发言
from src.web import app_team_tools  # noqa: E402

app_team_tools.register()
