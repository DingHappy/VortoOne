"""Conservative review hints for a directly quoted, explicitly disjoint count list."""
from __future__ import annotations

import re

# Only add up a complete list. Never pick a few matching numbers out of prose.
_DISJOINT = re.compile(r"(?:以上|上述|这些)?(?:各项|各类|各组|全部)?(?:记录|类别|数据|反馈|条目)?"
                       r"(?:互不重叠|不重叠|互斥|互不重复|不重复|无重复)")
_PERIOD = re.compile(r"[上本这下当去今昨](?:周|月|季度|年|日|天)")
_PREFIX = re.compile(r"^(?:(?:客户|用户)?(?:反馈|记录|评价))?(?:共?收到|收集到|新增|有)?[:：]?")
_NUMBER = r"([0-9]{1,9})([条项件份次例])"
_LABEL = r"([a-zA-Z一-鿿]{1,24})"
_BEFORE = re.compile(_NUMBER + _LABEL)
_AFTER = re.compile(_LABEL + r"[:：]?" + _NUMBER)
_TOTAL = re.compile(r"(?:(?:客户|用户)?(?:反馈|记录|评价))?(?:总数|总计|总共|合计|共)"
                    r"(?:为|是|有|收到|[:：])?" + _NUMBER + r"(?:(?:客户|用户)?(?:反馈|记录|评价))?")
_REQUEST_TOTAL = re.compile(r"(?:请)?(?:标明|列出|补充|写出|注明|给出|统计|核对|加上)?(?:反馈|记录|评价)?总数")
_GROUP = re.compile(r"(?:请|补充|加上|增加)?(?:把|将)?(?:"
                    r"([一-鿿]{1,12}?)(?:单列|单独列出来?)|(?:单列|单独列出)([一-鿿]{1,12}))")
_UNCERTAIN = re.compile(r"[?？\x60“”「」\">]|示例|举例|假设|如果|可能|并非|不是|不超过|至少|至多|大约|约[0-9]|[0-9][.,， ][0-9]")


def _parts(text):
    return ["".join(part.split()) for part in re.split(r"[；;，,、。\n]", text) if part.strip()]


def _counted(part):
    if match := _BEFORE.fullmatch(part):
        number, unit, name = match.groups()
    elif match := _AFTER.fullmatch(part):
        name, number, unit = match.groups()
    else:
        return None
    return name, int(number), unit


def _records(source):
    parts = _parts(source)
    markers = [part for part in parts if _DISJOINT.fullmatch(part)]
    if len(markers) != 1 or not 3 <= len(parts) <= 25:
        return None
    parts.remove(markers[0])
    parts[0] = _PREFIX.sub("", _PERIOD.sub("", parts[0], count=1))
    if not parts[0]:
        parts.pop(0)  # A standalone period or heading before the counts.
    if len(parts) < 2:
        return None
    counts, unit = {}, None
    for part in parts:
        row = _counted(part)
        if not row:
            return None
        name, count, measure = row
        if (unit and unit != measure) or name in counts or re.search(
                r"总数|共|合计|总计|其中|包含|约|超过|不足|部分|重叠|重复|不含|去重|其余", name):
            return None
        counts[name], unit = count, measure
    return counts, unit


def report_findings(source: str, requirements: list[str], draft: str) -> list[dict]:
    """Return discrepancies only. An empty list makes no correctness claim."""
    # Avoid truncating away exceptions or changes to the required scope.
    if (len(source) > 4000 or len(draft) > 32000
            or len(requirements) > 32 or sum(map(len, requirements)) > 12000):
        return []
    request = "\n".join(requirements)
    if (not request.strip() or not draft.strip() or any(_UNCERTAIN.search(s) for s in (source, request, draft))
            or re.search(r"不|只|仅|或|无需|禁止|取消|撤回|改为|忽略|排除|除外|更正|别再|补充(?:材料|数据|来源)[:：]", request)
            or len(set(_PERIOD.findall(source + "\n" + request + "\n" + draft))) > 1):
        return []
    records = _records(source)
    if not records:
        return []
    counts, unit = records
    instructions = _parts(request)
    groups = {m[1] or m[2] for part in instructions if (m := _GROUP.fullmatch(part))}
    if len(groups) > 1:
        return []
    group = next(iter(groups), None)
    header = re.compile(r"^" + re.escape(group) + r"(?:单列|单独列出)?[:：]") if group else None
    totals, details = [], {}
    for part in _parts(draft):
        part = _PERIOD.sub("", part, count=1)
        if match := _TOTAL.fullmatch(part):
            if match[2] != unit:
                return []
            totals.append(int(match[1]))
        elif header:
            row = _counted(header.sub("", part))
            if row and row[2] == unit:
                details.setdefault(row[0], []).append(row[1])

    findings = []
    total = sum(counts.values())
    if len(totals) == 1 and totals[0] != total:
        findings.append(dict(kind="total", label="总数", expected=total, actual=totals[0]))
    elif not totals and any(map(_REQUEST_TOTAL.fullmatch, instructions)) and not re.search(r"总|共|合计", draft):
        findings.append(dict(kind="total", label="总数", expected=total, actual=None))
    # Use the requested suffix to recover field names, never a fixed list of issues.
    if group:
        for name, expected in counts.items():
            if not name.endswith(group):
                continue
            label = name.removesuffix(group) or name
            values = details.get(label, []) + (details.get(name, []) if label != name else [])
            if len(values) == 1 and values[0] != expected:
                findings.append(dict(kind="category", label=label, expected=expected, actual=values[0]))
            elif not values and label not in draft:
                findings.append(dict(kind="category", label=label, expected=expected, actual=None))
    return findings
