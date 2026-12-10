"""规格书（ADR-038 第 3 步）：放在 Wiki 的「规格书」文件夹，带版本，固定五栏。

交接用规格书，不用聊天记录：所有者批准某一版后，交接卡带着那一版的全文和验收标准进目标频道。
这里只管模板、解析和读写；谁能写、谁能批由调用方（团队工具、接口）判定。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

SPEC_FOLDER = "规格书"
SECTIONS = ("目标", "用户场景", "验收标准", "不做什么", "待定问题")
MAX_ACCEPTANCE = 20
MAX_ITEM = 300
MAX_SECTION = 6000
_HEADING = re.compile(r"^##\s+(.+?)\s*$")
_ITEM = re.compile(r"^\s*(?:[-*]|\d+[.)、])\s+(.+?)\s*$")


class SpecError(ValueError):
    pass


def _section(value: Any, label: str, *, required: bool) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise SpecError(f"「{label}」不能是空的")
    if len(text) > MAX_SECTION:
        raise SpecError(f"「{label}」最多 {MAX_SECTION} 个字")
    if any(_HEADING.match(line) for line in text.splitlines()):
        raise SpecError(f"「{label}」里不要再写二级标题")
    return text


def acceptance_items(value: Any) -> List[str]:
    if not isinstance(value, list) or not value:
        raise SpecError("验收标准至少写一条")
    if len(value) > MAX_ACCEPTANCE:
        raise SpecError(f"验收标准最多 {MAX_ACCEPTANCE} 条")
    items = []
    for item in value:
        text = " ".join(str(item or "").split())
        if not text or len(text) > MAX_ITEM:
            raise SpecError(f"每条验收标准要写清楚，最多 {MAX_ITEM} 字")
        items.append(text)
    return items


def render(*, goal: Any, scenarios: Any, acceptance: Any, out_of_scope: Any = "", open_questions: Any = "") -> str:
    """按模板拼出规格书正文。验收标准写成编号列表，交接卡和测试逐条对照它。"""
    items = acceptance_items(acceptance)
    parts = {
        "目标": _section(goal, "目标", required=True),
        "用户场景": _section(scenarios, "用户场景", required=True),
        "验收标准": "\n".join(f"{index}. {item}" for index, item in enumerate(items, 1)),
        "不做什么": _section(out_of_scope, "不做什么", required=False) or "（无）",
        "待定问题": _section(open_questions, "待定问题", required=False) or "（无）",
    }
    return "\n\n".join(f"## {name}\n\n{parts[name]}" for name in SECTIONS) + "\n"


def parse(body: str) -> Dict[str, Any]:
    """读出五栏和验收标准。缺栏、验收标准为空就报错：这样的页面不能提交批准。"""
    sections: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for line in str(body or "").splitlines():
        heading = _HEADING.match(line)
        if heading:
            current = heading.group(1).strip()
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    missing = [name for name in SECTIONS if name not in sections]
    if missing:
        raise SpecError("规格书缺少这几栏：" + "、".join(missing))
    items = [match.group(1) for line in sections["验收标准"] if (match := _ITEM.match(line))]
    return {"sections": {name: "\n".join(sections[name]).strip() for name in SECTIONS},
            "acceptance": acceptance_items(items)}
