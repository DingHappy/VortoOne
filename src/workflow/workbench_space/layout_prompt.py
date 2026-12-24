"""Recognize a private request to compose a workbench, using only shipped UI capabilities."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

# Only the leading instruction can select this mode. Quoted task titles, copied
# snippets and the form's description must never change how a message is routed.
_SURFACE = (
    r"(?:工作台|协作台|验收台|跟进台|工作面板|任务看板|交付看板|任务面板|"
    r"\b(?:workbench|dashboard|task board)\b(?!\.\w))"
)
_WITHIN_CLAUSE = r"[^。，；！？,;!?\n]{0,36}"
_DESIGN = re.compile(
    r"(?:给我(?:一?个|一?份|一?套)|我(?:想要|想有|需要|要|想看)|想要|需要一?[个套]|"
    r"搭(?:建|出|个|一|下)|建(?:个|一)|生成|设计|创建|新建|做(?:个|一|出|成|下)|"
    r"弄(?:个|一)|定制|自定义|配置|调整|布置|重排|改造|"
    r"\b(?:design|build|make|create|compose|customi[sz]e|generate|set up|lay out|configure|"
    r"redesign|give me|i (?:want|need))\b)" + _WITHIN_CLAUSE + _SURFACE,
    re.I,
)
# A short follow-up needs visual intent. Editing a task's owner, status or
# deadline is not a request to reconfigure a layout, even after a proposal.
_CHANGE = re.compile(
    r"(?:改[成为]|换[成为]|切[到换]|改用).{0,14}(?:看板|日程|列表|布局|面板|视图|分组|分列)|"
    r"(?:只看|只显示|只保留|只要|优先显示|改成只|放[在到]|放最|挪到|排[在到]|移到|"
    r"加上|增加|添加|去掉|移除|隐藏|删掉|调换|重新排序)|"
    r"按.{1,18}(?:分组|分列|排列|排序)|"
    r"\b(?:(?:switch|change|convert|replace).{0,30}(?:\bboard|list|agenda|kanban|layout|view)|"
    r"reorder|hide|show only|only show|group by|sort by|move .{0,32}(?:first|last|top|above|below)|"
    r"(?:add|remove|drop).{0,30}(?:panel|filter|section))\b",
    re.I,
)
_LAYOUT_TERMS = re.compile(
    _SURFACE
    + r"|看板|日程|列表|布局|面板|模块|视图|截止|到期|逾期|优先级|阻塞|待验收|验收标准|验收项|"
    r"讨论|动态|负责人|协作成员|团队频道|交付物|任务说明|团队的?任务|分配给我|我的任务|未完成|"
    r"\b(?:board|list|agenda|kanban|layout|panel|view|deadline|due date|overdue|criteria|"
    r"deliverables|activity|discussion|members|channels|priority|blocked|review)\b",
    re.I,
)
_NOT_DESIGN = re.compile(
    r"不要(?:帮我)?(?:搭建|创建|设计|生成|做|调整|修改)|不要改(?:动)?工作台|"
    r"怎么|如何|为什么|解释|修复|排查|报错|源代码|源码|单元测试|工作台的?(?:权限|源码|代码|报错)|"
    r"(?:创建|新建|分派|分配|下发|添加|修改|(?<![未已])完成|删除|更新|关闭|发送|发|派)(?:一?个|一?条)?"
    r"(?:任务(?!看板|面板|工作台)|消息|文件|频道|工单)|"
    r"\b(?:how (?:can|do|to)|why|explain|debug|fix|source code|do not|don't|access to|"
    r"(?:create|add|update|close|assign|delete) (?:an? |the )?(?:task(?! board)|issue|ticket))\b",
    re.I,
)
_FENCE = re.compile(r"^[ \t]*```vorto-workbench[ \t]*\r?\n(.+?)\r?\n[ \t]*```[ \t]*$", re.M | re.S)
_BAD_TITLE = re.compile(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


@lru_cache(maxsize=1)
def _manifest() -> dict[str, Any]:
    return json.loads(Path(__file__).with_name("layout_plugins.json").read_text(encoding="utf-8"))


def _valid_ids(items: Any, catalog: dict[str, Any]) -> bool:
    return (
        isinstance(items, list)
        and len(items) <= len(catalog)
        and all(isinstance(key, str) and key in catalog for key in items)
        and len(items) == len(set(items))
    )


def parse_layout(text: str) -> dict[str, Any] | None:
    """Same bounded wire format as the client. A proposal has no operational fields."""
    if not isinstance(text, str) or len(text) > 2048:
        return None
    try:
        if len(text.encode("utf-16-le")) > 4096:
            return None
        data = json.loads(text)
        if not isinstance(data, dict) or data.keys() - {
            "version",
            "title",
            "view",
            "scope",
            "filters",
            "panels",
        }:
            return None
        title = data.get("title")
        if (
            not isinstance(title, str)
            or not title.strip()
            or len(title.encode("utf-16-le")) > 64
            or _BAD_TITLE.search(title)
        ):
            return None
    except (ValueError, RecursionError):
        return None
    spec = _manifest()
    version = data.get("version")
    panels, filters = data.get("panels"), data.get("filters", [])
    if (
        isinstance(version, bool)
        or version != spec["version"]
        or data.get("scope") not in tuple(spec["scopes"])
        or data.get("view", "split") not in tuple(spec["views"])
        or not panels
        or not _valid_ids(panels, spec["panels"])
        or not _valid_ids(filters, spec["filters"])
        or ("overdue" in filters and "dueToday" in filters)
    ):
        return None
    data["title"] = title.strip()
    if not filters:
        data.pop("filters", None)
    return data


def _previous(reply: str | None) -> dict[str, Any] | None:
    if not reply or len(reply) > 8192:
        return None
    blocks = _FENCE.findall(reply)
    if len(blocks) != 1:
        return None
    data = parse_layout(blocks[0])
    if data is not None:
        # Only protocol constants and enumerated IDs may reach the system message.
        data.pop("title")
    return data


@lru_cache(maxsize=1)
def _protocol() -> str:
    spec = _manifest()

    def describe(group: str) -> str:
        return "、".join(f"{key}（{item['description']}）" for key, item in spec[group].items())

    return (
        "你是当前对话中的 VortoOne 助手。只为用户设计可预览的工作台布局。"
        "不调用工具、不查询任务、不发消息、不执行代码。不能声称已保存或已修改团队。"
        "用用户的语言简短说明方案，再输出且仅输出一个语言名为 vorto-workbench 的 Markdown 代码块。"
        "代码块内部只能有一个严格的 JSON 对象，使用双引号，禁止注释和额外字段。不要输出推理过程。\n"
        f"version 固定为数字 {spec['version']}。title 为简洁的名称，不超过 32 个字符。"
        f"scope 选一个：{describe('scopes')}。明确说待验收时选 review。\n"
        f"view 选一个：{describe('views')}。按截止日期分组用 agenda，按状态分列用 kanban。\n"
        f"panels 是有序的详情模块 ID 数组，至少一个，不重复，按用户要求取舍和排序：{describe('panels')}。\n"
        f"filters 是可选的筛选 ID 数组，多项同时满足：{describe('filters')}。"
        "只添加明确要求的筛选，overdue 与 dueToday 互斥。未要求筛选则省略 filters。"
        "无法表示的能力只在说明里指出，禁止编造 ID、URL、命令或数据。\n"
        "格式示例（根据实际要求替换）：\n"
        '```vorto-workbench\n{"version":1,"title":"我的任务","scope":"mine","view":"split",'
        '"panels":["brief","criteria","activity"]}\n```'
    )


def workbench_layout_prompt(text: str, *, prior_layout: str | None = None) -> str | None:
    """Called only at DM entry points. An unrelated message stays on the ordinary agent path."""
    if not text or len(text) > 8000:
        return None
    lead = text.strip().partition("\n")[0]
    if not lead or lead.startswith((">", "`", "~~~")) or _NOT_DESIGN.search(lead):
        return None
    change = _CHANGE.search(lead) and _LAYOUT_TERMS.search(lead)
    direct = _DESIGN.search(lead) or (change and re.search(_SURFACE, lead, re.I))
    previous = _previous(prior_layout) if change else None
    if not direct and not previous:
        return None
    system = _protocol()
    if previous:
        system += (
            "\n在同一助手上一份方案基础上调整，保留未要求修改的范围、视图、筛选和模块。上一份方案："
            + json.dumps(previous, ensure_ascii=False)
        )
    return system
