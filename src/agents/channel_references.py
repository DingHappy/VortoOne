"""Read optional line references from one channel Codex turn. Never infer completion."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import subprocess

from src.workflow.board.reference_targets import line_hints


MARKER = "【对应】"
INSTRUCTION = (
    "如有改动，在最终答复末尾为能定位的要求各另起一行写「【对应】编号 相对文件路径:行号」。"
    "0 表示本条要求（续做补充时指原要求），「本轮补充」或回复交付时的编号列表按 1、2 等逐项标注。"
    "只引用本版实际新增或修改的行，不确定就省略，未解决的问题写在正文中。\n"
)
_REFERENCE = re.compile(r"【对应】(0|[1-9]|1[0-2]) ([^\s:]+):([1-9][0-9]{0,7})")
_HUNK = re.compile(r"@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,[0-9]+)? @@")
_MAX_PATCH = 1_000_000


def split_references(note: str):
    """Consume protocol lines even on failure. No raw reference is posted to the channel."""
    public, proposed = [], {}
    for line in note.split("\n"):
        text = line.strip()
        if not text.startswith(MARKER):
            public.append(line)
            continue
        match = _REFERENCE.fullmatch(text) if len(text) <= 512 else None
        if match:
            index, path, number = match.groups()
            # An ambiguous report is not a reference.
            proposed[index] = None if index in proposed else (path, int(number))
    return "\n".join(public).strip(), {k: v for k, v in proposed.items() if v}


def _added_lines(patch, files):
    """Only accept ordinary git paths and non-blank added lines, never hunk headers/context."""
    path = number = None
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            path = number = None
        elif number is None and line.startswith("+++ b/"):
            name = line[6:]
            if (name in files and not any(ch in name for ch in "\\:\0")
                    and not any(part in {"", ".", ".."} for part in name.split("/"))):
                path = name
        elif path and line.startswith("@@ "):
            header = _HUNK.match(line)
            number = int(header[1]) if header and len(header[1]) <= 8 else None
        elif number is not None and line.startswith(("+", " ")):
            if line.startswith("+") and line[1:].strip():
                yield (path, number), line[1:]
            number += 1


def verify_locations(patch, files, proposed, previous):
    """Recheck an earlier link only if the same line still occurs in this exact delivery."""
    if len(patch) > _MAX_PATCH:
        return {}
    wanted = set(proposed.values())
    wanted.update((link["file"], link["line"]) for link in previous.values())
    lines = {pos: {"file": pos[0], "line": pos[1], "digest": hashlib.sha256(text.encode()).hexdigest(),
                   **line_hints(text)}
             for pos, text in _added_lines(patch, set(files)) if pos in wanted}
    current = {key: lines[pos] for key, pos in proposed.items() if pos in lines}
    retained = {mid: fresh for mid, link in previous.items()
                if (fresh := lines.get((link["file"], link["line"]))) and fresh["digest"] == link["digest"]}
    return {"current": current, "retained": retained}


def record_locations(repo, delivery, proposed, patch_size, *, ledger, where, project, branch, head):
    """Read immutable commits once on the worker. A missing locator cannot fail delivery."""
    from src.agents.worktree import personal_git
    from src.workflow.board.requirement_review import previous_locations

    if patch_size > _MAX_PATCH or not delivery.get("head"):
        return
    try:
        previous = previous_locations(ledger, where, project, branch, head)
        if not (proposed or previous):
            return
        # Preserve literal carriage returns in the file. They are not diff record separators.
        patch = personal_git(repo, "--no-replace-objects", "diff", "--no-ext-diff", "--no-textconv",
                             "--no-color", "--unified=0", delivery["base"], delivery["head"], "--", binary=True)
        if len(patch.stdout) <= _MAX_PATCH:
            delivery["requirementLocations"] = verify_locations(
                patch.stdout.decode(), delivery["files"], proposed, previous)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        return
