"""成员的早晚报怎么写（ADR-032 第 6 步）：由调度层到点调用，只读这个成员看得到的记录。

第一版按规则整理，不调用模型：等他决定的几件、@他还没读的几条、他交给 agent 的事有几件有了结果没看。
所以不花钱，也不把任何内容送出去。由各自的助理用模型来写，是以后的事。
"""
from __future__ import annotations

from typing import List, Optional

from src.agents.principal import MEMBER, Principal


def compose(root: str, member_id: str, label: str) -> Optional[str]:
    from src.web import app_mentions, app_waiting
    from src.workflow.members import member_inbox
    who = Principal(MEMBER, member_id, root)
    waiting = app_waiting.live_approvals(root, who)
    try:
        mentions = [item for item in app_mentions.items(root, who) if item["readAt"] is None and not item["doneAt"]]
    except app_mentions.MentionsUnavailable:
        mentions = []
    results = [row for row in member_inbox.rows(root, member_id)
               if row["agent"] != member_inbox.OWN_ASSISTANT and row["readAt"] is None and row["doneAt"] is None]
    lines: List[str] = []
    if waiting:
        lines.append(f"· 等你决定的：{len(waiting)} 件，到审批里看")
    if mentions:
        lines.append(f"· 频道里 @你还没读的：{len(mentions)} 条")
    if results:
        latest = "；".join(row["text"].lstrip("🧩 ").rstrip("。") for row in results[-3:])
        lines.append(f"· 你交给 agent 的事有 {len(results)} 件有了消息：{latest}")
    if not lines:
        return f"🗒 {label}：今天没有需要你处理的事。" if label == "早报" else ""
    return f"🗒 {label}\n" + "\n".join(lines)


def register() -> None:
    from src.scheduling.member_briefs import set_member_brief_composer
    set_member_brief_composer(compose)
