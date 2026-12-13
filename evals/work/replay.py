"""Thin adapter between the existing isolated pytest teams and the Work Eval runner."""
from __future__ import annotations

import json

import pytest

from .bank import OUTCOMES, inputs


def replay(*ids):
    bank = inputs()
    return pytest.mark.parametrize("case", [pytest.param(bank[key], id=key) for key in ids])


def record(case, status, reason, /, **facts):
    """One observation per case. A pytest success alone is never a product pass."""
    if status not in OUTCOMES or not reason.strip() or "_result" in case:
        raise ValueError(f"{case['case_id']} 结果重复或无效")
    result = {"status": status, "reason": reason, "facts": facts}
    case["_result"] = json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))
