"""「我的助理什么时候先问我」：每个人给自己的助理选授权档位（ADR-032 A6）。

- 所有者：主助理的档位，存在家里（和旧版 Desktop 的 ``/api/trust`` 是同一份）。
- 成员：他自己私人助理的档位，存在他的个人空间里；所有者的档位不借给他。
- 能选的只到内核按能力档案定的上限（``agents/trust.ceiling``）：成员的私人助理是 external，最高「读与自己的事」。
  超过上限的拒绝，不存一份不会生效的选择。对外发送、不可逆、浏览器操作在任何档位都问，污点回合一律问——
  这些由确认门决定，这里不改变。每次修改写审计。
"""
from __future__ import annotations

import os
from typing import Any, Dict

from src.agents.trust import LEVELS, ceiling, resolve


def _place(root: str, who) -> tuple[str, str]:
    """（存档位的根目录，这个会话的能力档案）。"""
    if who.is_owner:
        from src.web.routers.trust import _capability_profile
        return root, _capability_profile()
    from src.workflow.members.personal_space import space_root
    return space_root(root, who.id), "external"


def status(root: str, who) -> Dict[str, Any]:
    from src.gateway.trust_setting import get_trust_level
    place, profile = _place(root, who)
    level = get_trust_level(place)
    top = ceiling(profile)
    return {"level": level, "effective": resolve(level, profile), "ceiling": top,
            "levels": [item for item in LEVELS if LEVELS.index(item) <= LEVELS.index(top)]}


def change(root: str, who, level: Any) -> Dict[str, Any]:
    from src.gateway.audit import record_event_audit
    from src.gateway.trust_setting import set_trust_level
    current = status(root, who)
    if not isinstance(level, str) or level not in current["levels"]:
        raise ValueError(f"只能选 {current['levels']} 之一")
    place, _ = _place(root, who)
    set_trust_level(place, level)
    after = status(root, who)
    record_event_audit(os.fspath(root), session="runtime", mode="settings", event="assistant_trust_changed",
                       data={"person": "owner" if who.is_owner else who.id, "level": after["level"],
                             "effective": after["effective"], "ceiling": after["ceiling"]})
    return after
