"""Limits recorded on frozen check continuations.

The hard-budgeted LLM wrapper and the bounded read-only check that used these
limits were removed on 2026-12-04: no adapter ever declared the required budget
support, so the check could not run. Continuation records still store and
validate this contract.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class CheckLimits:
    tokens: int = 8000
    output_tokens: int = 1024
    requests: int = 7  # Six tool steps plus one final response, also token-limited.
    tool_calls: int = 6
    seconds: float = 120

    def __post_init__(self):
        for name, maximum in (("tokens", 8000), ("output_tokens", 8000), ("requests", 7), ("tool_calls", 6)):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{name} 必须为 1 到 {maximum} 的整数")
        if (type(self.seconds) not in (int, float) or not math.isfinite(self.seconds)
                or not 0 < self.seconds <= 120):
            raise ValueError("seconds 必须为大于 0、不超过 120 的有限数值")
