"""成员的早晚报怎么写（ADR-032 第 6 步）：由调度层到点调用，只读这个成员看得到的记录。

先按规则整理出素材：等他决定的几件、@他还没读的几条、他交给 agent 的事有几件有了消息没看。
再由他自己的私人助理用模型改写成几句话（像助理在汇报，而不是一张统计表）：
- 用量记在他名下（``personal:<成员 id>``），到了所有者设的月度上限就只发素材版；
- 什么都没有的日子不调模型（早报一行，晚报不发）；
- 没接模型、模型出错或超时，都发素材版，早晚报不断。
"""
from __future__ import annotations

from typing import List, Optional

from src.agents.principal import MEMBER, Principal


_SYSTEM = (
    "你是这位成员自己的私人助理。下面是今天要告诉他的事。写一份给他扫一眼的{label}：第一句先说要他处理的事，"
    "再用一两句说他交给 agent 的事有什么新消息。最多 4 行，每行不超过 40 个字；口语、具体；"
    "只依据下面写的，不要编造，不写内部编号，不用标题、表情符号和加粗。"
)


def facts(root: str, member_id: str, label: str) -> Optional[str]:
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


async def compose(root: str, member_id: str, label: str, *, llm=None) -> Optional[str]:
    import asyncio
    import logging
    from src.gateway.main_conversation import main_model_available
    from src.web import app_views as views
    material = facts(root, member_id, label)
    if not material or "\n" not in material:
        return material                       # 什么都没有：不调模型
    if llm is None:
        if not views.model_connected() and not main_model_available(root):
            return material
        from src.llm.client import LLMClient
        llm = LLMClient()
    try:
        from src.workflow.usage_month import check_member
        check_member(root, member_id)          # 到了月度上限：只发素材版
    except ValueError:
        return material
    try:
        from src.llm.usage_ledger import usage_source
        with usage_source(f"personal:{member_id}"):
            response = await asyncio.wait_for(llm.chat(
                [{"role": "system", "content": _SYSTEM.format(label=label)},
                 {"role": "user", "content": material.split("\n", 1)[1]}], temperature=0.4, max_tokens=600), 45)
        text = str((response or {}).get("content") or "").strip()
    except Exception as error:  # noqa: BLE001 —— 写不出来就发素材版
        logging.getLogger(__name__).warning("成员的%s改写失败，发素材版：%s", label, type(error).__name__)
        return material
    return f"🗒 {label}\n{text}" if text else material


def register() -> None:
    from src.scheduling.member_briefs import set_member_brief_composer
    set_member_brief_composer(compose)
