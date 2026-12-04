"""Session identity and queue-full error shared by the task inbox and development questions.

The HTTP dispatch service (`/api/delegations`) that used to live here was retired on 2026-12-04.
"""
from __future__ import annotations

import re

_IDENTIFIER = re.compile(r"[A-Za-z0-9._-]{1,120}")


class DispatchBusy(ValueError):
    pass


def session_identity(session: str) -> str:
    if not isinstance(session, str):
        raise ValueError("必须提供 session")
    value = session[4:] if session.startswith("sid-") else session
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError("session 必须为 1 到 120 位字母、数字、点、下划线或连字符")
    return "sid-" + value
