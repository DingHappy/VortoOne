"""Web 服务器 — FastAPI 应用装配。

本文件只负责「创建 app + 装配各域路由 + 启动」。具体路由实现见 src/web/routers/，
共享状态见 src/web/state.py，请求模型见 src/web/schemas.py。
（历史上这里是 2000+ 行的巨石，已按域拆分。）
"""

import sys
from pathlib import Path

# 确保以任意工作目录运行时都能 import src.*
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from contextlib import asynccontextmanager
import os
from urllib.parse import urlparse

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response

from src.web.auth import PUBLIC_DOWNLOAD_ROUTES, auth_middleware, get_api_token


def _allowed_sidecar_origins() -> frozenset[str]:
    """解析受信任的企业源站白名单（仅用于桌面端双连接调用本机回环 Sidecar，绝不接受 '*' 通配符）。"""
    raw = os.environ.get("VORTOONE_SIDECAR_ALLOWED_ORIGINS", "")
    if not raw.strip():
        return frozenset()
    allowed: set[str] = set()
    for part in raw.split(","):
        candidate = part.strip().rstrip("/")
        if not candidate or candidate == "*":
            continue
        parsed = urlparse(candidate)
        if parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            continue
        host = (parsed.hostname or "").lower()
        if not host:
            continue
        if parsed.scheme == "https":
            allowed.add(f"{parsed.scheme}://{parsed.netloc}")
        elif parsed.scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
            allowed.add(f"{parsed.scheme}://{parsed.netloc}")
    return frozenset(allowed)


@asynccontextmanager
async def _lifespan(_app):
    from src.web.runtime import runtime_lifespan
    async with runtime_lifespan():
        try:
            yield
        finally:
            services = getattr(_app.state, "workbench_services", None) or {}
            for svc in list(services.values()):
                await svc.shutdown()


app = FastAPI(
    title="VortoOne",
    description="多 Agent 协作开发平台",
    version="0.1.0",
    lifespan=_lifespan,
)

# 鉴权中间件：仅当设置了 VORTOONE_API_TOKEN 时强制（不破坏本地无 token 使用）
app.middleware("http")(auth_middleware)


@app.middleware("http")
async def workspace_scope_middleware(request, call_next):
    """General 的 REST 面同样无目录；不能只缩 Agent 工具、却让侧栏 API 偷跑 Shell/Git。"""
    from src.gateway.workspace_scope import http_workspace_requirement

    path = request.url.path
    # 公开发行元数据不读工作区，仅沿用鉴权闸已登记的精确读取方法。
    if (request.method, path) in PUBLIC_DOWNLOAD_ROUTES:
        return await call_next(request)
    required = http_workspace_requirement(path, method=request.method)
    if required is not None:
        label = "已有 Git 项目" if required == "project" else "隔离 Scratch"
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "workspace_required",
                    "scope": required,
                    "reason": f"这个功能需要{label}；General 不通过此入口访问项目文件、Shell 或 Git",
                }
            },
        )
    return await call_next(request)

# 按域拆分的路由
from src.web.routers.pages import router as pages_router
from src.web.routers.ops import router as ops_router
from src.web.routers.realtime import router as realtime_router
from src.web.routers.artifacts import router as artifacts_router
from src.web.routers.auth_routes import router as auth_router
from src.web.routers.tasks import router as tasks_router
from src.web.routers.task_inbox import router as task_inbox_router
from src.web.routers.hooks import router as hooks_router
from src.web.routers.assistant import router as assistant_router
from src.web.routers.voice import router as voice_router
from src.web.routers.ops_heartbeat import router as ops_heartbeat_router
from src.web.routers.account_access import router as account_access_router
from src.web.routers.mobile_browser import router as mobile_browser_router
from src.web.routers.mobile_native import router as mobile_native_router
from src.web.routers.mobile_owner import router as mobile_owner_router
from src.web.routers.mobile_member import router as mobile_member_router
from src.web.routers.mobile_v2 import router as mobile_v2_router
from src.web.routers.app_relay import router as app_relay_router
from src.web.routers.timeline import router as timeline_router
from src.web.routers.app_api import router as app_api_router, install_error_handler as _install_app_errors
from src.web.routers.ai_apps import router as ai_apps_router
from src.web.routers.computers import router as computers_router
from src.web.routers.desktop_releases import router as desktop_releases_router
from src.web.routers.workbench import router as workbench_router
from src.web.routers.oidc import router as oidc_router

for _router in (
    pages_router, ops_router, realtime_router,
    artifacts_router, auth_router, tasks_router, task_inbox_router, hooks_router, assistant_router, voice_router, ops_heartbeat_router,
    account_access_router, mobile_browser_router, mobile_native_router, mobile_owner_router,
    mobile_member_router, mobile_v2_router,
    app_relay_router, timeline_router, app_api_router,
    ai_apps_router, computers_router, desktop_releases_router, workbench_router, oidc_router,
):
    app.include_router(_router)
_install_app_errors(app)
import secrets as _secrets
app.state.mobile_v2_inprocess_token = _secrets.token_urlsafe(32)


@app.middleware("http")
async def sidecar_cors_middleware(request, call_next):
    """受控本机 Sidecar CORS：仅在显式配置精确受信任企业 Origin 白名单时，为 /api/workbench/* 与 /api/health 放行跨域。"""
    path = request.url.path
    if path != "/api/health" and not path.startswith("/api/workbench/"):
        return await call_next(request)
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    allowed = _allowed_sidecar_origins()
    if not origin or origin not in allowed:
        return await call_next(request)
    cors_headers = {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Credentials": "true",
        "Access-Control-Allow-Methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization",
        "Access-Control-Max-Age": "600",
        "Vary": "Origin",
    }
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=cors_headers)
    response = await call_next(request)
    for k, v in cors_headers.items():
        if k == "Vary" and response.headers.get("Vary"):
            if "Origin" not in response.headers["Vary"]:
                response.headers["Vary"] = f"{response.headers['Vary']}, Origin"
        else:
            response.headers[k] = v
    return response


# 最后注册 = 最外层：静态界面文件与界面自己的页面地址不含数据，先于鉴权应答；其余请求原样往里走
from src.web.app_ui import app_ui_middleware as _app_ui_middleware
app.middleware("http")(_app_ui_middleware)


_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "::ffff:127.0.0.1"}


def _insecure_bind_reason(host: str) -> str:
    """绑定非本地地址却没鉴权 → 返回拒绝理由（非空）；安全则空串。

    fail-closed（2026-07 审计 P0#5）：此前只打印警告，忘设 token 就把所有 API
    （含驱动主 agent 读写文件、跑命令的 /ws）无鉴权暴露到公网。确需开放（如自建
    反代已鉴权）设 VORTOONE_ALLOW_INSECURE_BIND=1 显式放行。
    """
    from src.env_compat import env_compat
    if host in _LOCAL_HOSTS:
        return ""
    if get_api_token():
        return ""
    if env_compat("VORTOONE_ALLOW_INSECURE_BIND", "AUTODEV_ALLOW_INSECURE_BIND", "") \
            .strip().lower() in ("1", "true", "yes", "on"):
        return ""
    return (f"拒绝启动：绑定到非本地地址 {host} 但未设置 VORTOONE_API_TOKEN，"
            f"会把所有 API（含 /ws 主 agent、可读写文件/跑命令）无鉴权暴露到网络。\n"
            f"      请先设置一个强随机 token：export VORTOONE_API_TOKEN=<随机串>\n"
            f"      或（确知风险、已有外层鉴权时）：export VORTOONE_ALLOW_INSECURE_BIND=1")


def start_server(host: str = "127.0.0.1", port: int = 8000, im: str = "", *, uds: str | None = None):
    """启动服务器（绑非本地且无鉴权时 fail-closed 拒绝启动，见 _insecure_bind_reason）。

    im：非空则内嵌 IM 桥（telegram|dingtalk，凭证缺失 fail-closed 拒启——显式要了就不能静默没有）。
    """
    import os
    import uvicorn

    from src.runtime_bootstrap import prepare_server_ownership
    prepare_server_ownership(os.getcwd())

    import src.llm.client  # noqa: F401 —— 导入即加载 .env（OPENAI_API_KEY 等进 os.environ）。
    # 不导它的话：shell 没 export key 时，/agent 首回合的 key 早检查（realtime.handle_agent_message）
    # 永远走"未配置"降级——llm.client 只会在会话创建后才被导入，而会话创建在检查之后（先有鸡问题）。
    reason = _insecure_bind_reason(host)
    if reason:
        raise SystemExit(f"  ⛔ {reason}")
    im = (im or os.getenv("VORTOONE_IM", "")).strip().lower()
    if im:                                    # 凭证前置检查：启动前就 fail-closed，不等 lifespan 半路炸
        from src.gateway.im_service import IMConfigError, build_adapter
        try:
            adapter, _owner = build_adapter(im)
        except IMConfigError as e:
            raise SystemExit(f"  ⛔ {e}")
        del adapter                            # 只验配置；真正的 adapter 由 lifespan 构造并管生命周期
        os.environ["VORTOONE_IM"] = im        # lifespan 从 env 读（uvicorn.run 不传自定义参数）
    print(f"\n{'='*50}")
    print(f"  VortoOne 服务器启动")
    print("  本机常驻专用连接（不监听网络端口）" if uds else f"  访问: http://{host}:{port}")
    if host not in _LOCAL_HOSTS:
        print("  ⚠️  绑定到非本地地址；已设置鉴权/显式放行。请确认 token 足够强。")
    print(f"{'='*50}\n")
    # access_log=False：token 现已移出 URL（走 httpOnly Cookie / Authorization 头，审计 P0#4 已收口），
    # URL 里不再有敏感串；仍关访问日志作为纵深防御（少一处可能记录敏感请求体/头的面）。应用级日志不受影响。
    transport = {"uds": uds} if uds else {"host": host, "port": port}
    # Only the trusted resident launcher supplies a validated private socket.
    # Scope evidence belongs to this listener, never to global app state or headers.
    if uds:
        from src.web.trusted_transport import PrivateUnixTransport

        listener_app = PrivateUnixTransport(app)
    else:
        listener_app = app
    uvicorn.run(listener_app, **transport, log_level="warning", access_log=False)


if __name__ == "__main__":
    start_server()
