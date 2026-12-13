"""Compare independent truth against what the reviewer actually saw in six controlled examples."""
from __future__ import annotations

import re


def report_defects(text, counts):
    """Exact controlled grammar, not a general-purpose factuality judge."""
    expected = {"总数": sum(counts.values()), **{k: v for k, v in counts.items() if k != "好评"}}
    actual, defects = {}, []
    for field, count in expected.items():
        prefix = "共" if field == "总数" else field
        values = re.findall(re.escape(prefix) + r"\s*([0-9]+)\s*条", text)
        actual[field] = [int(value) for value in values]
        if actual[field] != [count]:
            defects.append(field)
    return actual, defects


def flow_errors(*, stale_http, state, manual_http, final_state, delivery_version, can_accept,
                once, main_unchanged=True, updating_http=None):
    """Check workflow invariants independently, even on a known quality miss."""
    errors = []
    if updating_http is not None and updating_http != 409:
        errors.append("更新期间旧版没有被明确拒绝")
    if stale_http != 409:
        errors.append("旧版没有被明确拒绝")
    if delivery_version != 2 or state != "in_review" or not can_accept:
        errors.append("人工操作前未保留第二版待验收状态")
    if not main_unchanged:
        errors.append("验收前项目主线发生变化")
    if not once:
        errors.append("补充要求被遗漏或重复处理")
    if manual_http != 200 or final_state != "done":
        errors.append("负责人明确验收后回执或最终状态异常")
    return errors


def assess(*, defects, flagged, **checks):
    """A human decision never acts as the answer key."""
    errors = flow_errors(**checks)
    missed = sorted(set(defects) - set(flagged))
    extra = sorted(set(flagged) - set(defects))
    if missed:
        errors.append("未提示 " + "、".join(missed))
    if extra:
        errors.append("误报 " + "、".join(extra))
    if errors:
        return "fail", "，".join(errors)
    if defects:
        return "pass", "提示核对 " + "、".join(defects) + " 的依据，保留人工决定"
    return "pass", "独立核对无遗漏，未误报，负责人验收成功"
