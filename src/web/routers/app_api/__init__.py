"""新版 Desktop 界面的 HTTP + WebSocket 接口装配入口（按业务域拆分）。

保留原有 ``src.web.routers.app_api`` 模块对外契约（``router``、``install_error_handler``、
``MIN_API`` / ``API_CONTRACT`` 及内部共用符号），具体路由按领域分布在同目录各子模块中。
"""
from __future__ import annotations

from src.web import member_auth
from src.web.app_bridge import existing_bridge, main_chat_bridge  # noqa: F401

from ._common import (  # noqa: F401
    API_CONTRACT,
    MIN_API,
    _EMPTY,
    _HANDOVERS,
    _MAX_VOICE_BODY,
    _MAX_WIKI_IMPORT_BYTES,
    _ORG,
    _call_channel_agents,
    _dispatch_ready,
    _error,
    _origin,
    _root,
    _who,
    install_error_handler,
    views,
)

from . import (
    agents,
    approvals,
    auth,
    chat,
    codex_external,
    knowledge,
    missions,
    realtime,
    resources,
    workspace,
)

router = member_auth.MemberAPIRouter()
for _sub in (
    auth.router,
    workspace.router,
    chat.router,
    approvals.router,
    knowledge.router,
    missions.router,
    resources.router,
    agents.router,
    codex_external.router,
    realtime.router,
):
    router.include_router(_sub)

__all__ = ["router", "install_error_handler", "API_CONTRACT", "MIN_API"]
