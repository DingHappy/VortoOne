"""Narrow lexical cross-checks for a cited line. No file reads or model calls."""
from __future__ import annotations

import re

from src.workflow.members.channel_request import authored_prose

# Stable bit positions in the private receipt. Bump the mask version if the vocabulary changes.
# Never retain identifiers, source text or an index of arbitrary words.
_TARGETS = (
    ("phone", "phones", "mobile", "handset", "smartphone", "iphone", "手机", "移动端", "移动版"),
    ("tablet", "tablets", "ipad", "平板"),
    ("desktop", "desktops", "桌面端", "桌面版", "电脑端"),
    ("android", "安卓"),
    ("ios",), ("macos", "mac"), ("windows",), ("linux",),
    ("csv",), ("xlsx", "xls", "excel"), ("json",), ("pdf",), ("xml",), ("yaml", "yml"),
)
_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
# A filename or a contact field alone does not name a platform or output format.
_FILENAME = re.compile(r"(?<![A-Za-z0-9_/-])[A-Za-z0-9_/-]+\.[a-zA-Z0-9]{1,12}(?![a-zA-Z0-9])")
_AMBIGUOUS = re.compile(
    r"不|(?<!特)别|勿|无须|无需|除外|跳过|保留|移除|删除|示例|例如|手机号|手机验证|[?？]"
    r"|\b(?:no|not|never|without|except|skip|ignore|avoid|remove|delete|keep|leave out|example|(?:phone|mobile) number)\b|n['’]t\b",
    re.I,
)


def _mask(text):
    # Include intact names (iOS) as well as camelCase and snake_case components.
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    words.update(re.findall(r"[a-z0-9]+", _BOUNDARY.sub(" ", text).lower()))
    return sum(1 << index for index, aliases in enumerate(_TARGETS)
               if any((word in words if word.isascii() else word in text) for word in aliases))


def line_hints(line):
    """An empty match on a readable line differs from an older or oversized reference."""
    return {"targetMaskV1": _mask(line)} if len(line) <= 4096 else {}


def unconfirmed_target(request, reference):
    """Only flag a single explicit target. Shared words never prove completion."""
    observed = reference.get("targetMaskV1")
    if type(observed) is not int or observed < 0 or len(request) > 4096:
        return False
    prose = authored_prose(request)
    if _AMBIGUOUS.search(prose):
        return False
    expected = _mask(_FILENAME.sub(" ", prose))
    return expected.bit_count() == 1 and not (observed & expected)
