"""pages 路由（从 server.py 拆出）。

2026-07 路线 A：遗留页 admin / index(classic) / workstation / multi-workspace 及其
路由已下线删除——它们是 5 角色批处理编排时代的 UI；其后端（execution/security/
workspaces/indexing/sessions 路由与引擎）已于 b4 全部物理删除。
2026-10-17 浏览器对话台（/agent、/artifacts 画廊）退役；2026-12-04 流水线审批台 /review 随非代码流水线退役，只剩 / 的 API 说明。
"""
from src.web.deps import *  # noqa: F401,F403

router = APIRouter()

@router.get("/")
async def root():
    """服务首页：浏览器对话台已于 2026-10-17 退役，入口是 Desktop、iPhone 与 IM。"""
    return {"message": "VortoOne API", "version": "0.1.0",
            "clients": "Desktop、iPhone 与 IM",
            "mobile": {"reader": "/mobile", "devices": "/mobile/manage", "mode": "read_only"}}
