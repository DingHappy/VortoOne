"""Ephemeral, cumulative answer previews. Only the viewer's own assistant DM may read these."""
from __future__ import annotations

import re
import time
from typing import Any


# The model's reasoning, tool events and phase labels use different callbacks. A compatible
# endpoint may put a tool envelope/code fence or a thinking tag in the content stream too.
# Freeze before the first ambiguous token. Only the committed message can show the full result.
_BOUNDARY = re.compile(r"[<{\[]|`")


def update_preview(run: dict[str, Any], text: str) -> bool:
    """Consume the cumulative stream_cb value; skip stale, duplicate and unbounded previews."""
    if not isinstance(text, str):
        return False
    text = _BOUNDARY.split(text[:20_000], maxsplit=1)[0]
    previous = run.get("replyPreview") or {}
    if not text.strip() or len(text) <= len(previous.get("text", "")):
        return False
    if not text.startswith(previous.get("text", "")):
        return False
    now = time.monotonic()
    seq = previous.get("seq", 0) + 1
    run["replyPreview"] = {"seq": seq, "text": text}
    # The next snapshot always contains the complete prefix, even when frames coalesce.
    if seq > 1 and now - run.get("_sentAt", 0) < 0.06:
        return False
    run["_sentAt"] = now
    return True
