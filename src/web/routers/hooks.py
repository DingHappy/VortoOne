"""Lifecycle hook inspection and explicit project-trust controls."""
from __future__ import annotations

import os

from src.web.deps import *  # noqa: F401,F403

router = APIRouter()


def _status() -> dict:
    from src.hooks.trust import hook_config_status

    return hook_config_status(os.getcwd())


def _reload_live_agents() -> int:
    """Hot-swap only the hook contributor set; agent history/tools remain untouched."""
    from src.gateway.agent_session import load_project_hook_system
    from src.web.routers import realtime

    changed = 0
    for session in list(realtime._SESSIONS.values()):
        agent = session.get("agent") if isinstance(session, dict) else None
        if agent is None:
            continue
        hooks = load_project_hook_system(os.getcwd())
        agent.set_hook_system(hooks)
        changed += 1
    return changed


@router.get("/api/hooks")
async def hook_status():
    """Preview configured hooks without executing them or exposing URL query credentials."""
    return _status()


