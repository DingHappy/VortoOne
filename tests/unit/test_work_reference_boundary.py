"""Only synthetic, sealed Work recordings. No Codex process or personal history."""
import json
import os

import pytest

from src.agents import codex_work_runtime as work
from tests.unit.test_codex_work_runtime import _record, case  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX Work runtime")


def _frames(c, *, first=True, extra=None, ordinal=0):
    rows = [("session_meta", {"id": c.thread})] if first else []
    rows.extend([
        ("event_msg", {"type": "task_started"}),
        ("turn_context", {"cwd": str(c.cwd)}),
        ("response_item", {"type": "message", "content": [{"type": "compacted", "text": "thread_rolled_back"}]}),
        ("event_msg", {"type": "token_count"}),
    ])
    if extra:
        rows.append(extra)
    rows.append(("event_msg", {"type": "task_complete"}))
    return b"".join(json.dumps(
        {"timestamp": "2026-12-13T11:02:03.000Z", "ordinal": i, "type": kind, "payload": body},
        separators=(",", ":")).encode() + b"\n" for i, (kind, body) in enumerate(rows, ordinal))


def _eligible(c, start=None):
    seal = work.seal_runtime(c.runtime, c.thread)
    return work.uncompacted_turn(c.runtime, c.thread, seal, start)


def test_sealed_first_turn_ignores_nested_content_and_rejects_wrong_seal(case):
    path = _record(case)
    path.write_bytes(_frames(case))
    assert _eligible(case)
    assert not work.uncompacted_turn(case.runtime, case.thread, "wrong", None)
    path.write_bytes(_frames(case, ordinal=99))
    assert not _eligible(case)
    path.write_bytes(_frames(case).replace(b'"token_count"', b'"item_completed"'))
    assert not _eligible(case)


@pytest.mark.parametrize("extra", [
    ("compacted", {}), ("event_msg", {"type": "thread_rolled_back"}), ("unknown_record", {}),
])
def test_context_loss_or_unknown_record_disables_reuse(case, extra):
    _record(case).write_bytes(_frames(case, extra=extra))
    assert not _eligible(case)


@pytest.mark.parametrize("damage", ["missing_end", "truncated", "oversize"])
def test_incomplete_or_oversized_turn_is_not_evidence(case, damage):
    data = _frames(case)
    if damage == "missing_end":
        data = data[:data.rindex(b"\n", 0, -1) + 1]
    elif damage == "truncated":
        data = data[:-4]
    else:
        data = _frames(case, extra=("response_item", {"type": "message", "text": "a" * (4 * 1024 * 1024)}))
    _record(case).write_bytes(data)
    assert not _eligible(case)


def test_only_new_bytes_of_the_original_rollout_count(case):
    path = _record(case)
    old = _frames(case, extra=("compacted", {}))
    path.write_bytes(old)
    assert not _eligible(case)
    start = work._rollout(case.runtime, case.thread)
    assert not _eligible(case, start)
    with path.open("ab") as stream:
        stream.write(_frames(case, first=False))
    assert not _eligible(case, start)
    path.write_bytes(old)
    start = work._rollout(case.runtime, case.thread)
    new = _frames(case, first=False, ordinal=old.count(b"\n"))
    with path.open("ab") as stream:
        stream.write(new)
    assert _eligible(case, start)
    path.rename(case.cwd / "old")
    path.write_bytes(old + new)
    assert not _eligible(case, start)
