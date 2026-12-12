"""Conservative, display-only categories for Codex's structured CLI events."""
from __future__ import annotations

import shlex


STAGE_MARKER = "【VortoOne进展】"


def stage_messages(write: bool) -> dict[str, str]:
    """Only whole, fixed Codex reports can convey progress. No model prose crosses this boundary."""
    labels = {
        "正在核对资料": "checking", "正在排查原因": "investigating", "正在整理方案": "planning",
    }
    if write:
        labels.update({"正在落实要求": "implementing", "已定位原因，正在修复": "fixing", "正在核对改动": "reviewing"})
    return {STAGE_MARKER + text: code for text, code in labels.items()}


def _command_kind(command: object) -> str:
    # Do not inspect output, execute a command, or guess at compound shell programs.
    if not isinstance(command, str) or len(command) > 4096:
        return "command"
    try:
        args = shlex.split(command)
        if (len(args) == 3 and args[0].rsplit("/", 1)[-1] in {"bash", "sh", "zsh"}
                and args[1] in {"-c", "-lc"}):
            command = args[2]
            args = shlex.split(command)
    except ValueError:
        return "command"
    if not args or any(ch in command for ch in "\n|&;<>$\x60"):
        return "command"
    name, rest = args[0].rsplit("/", 1)[-1], args[1:]
    sub = rest[0] if rest else ""
    if name in {"cat", "head", "tail", "ls", "wc", "stat", "nl"} or (name == "sed" and sub == "-n"):
        return "reading"
    if name in {"rg", "grep"} or (name == "git" and sub == "grep"):
        return "grep"
    if name == "fd" or (name == "find" and not {"-exec", "-execdir", "-delete"}.intersection(rest)):
        return "searching"
    if name == "git":
        if sub in {"diff", "log", "show", "status"}:
            return "reading"
        if sub == "ls-files":
            return "searching"
    if (name in {"pytest", "jest", "vitest"}
            or (name in {"python", "python3"} and rest[:2] in (["-m", "pytest"], ["-m", "unittest"]))
            or (name in {"cargo", "go", "swift", "bun", "npm", "pnpm", "yarn"} and sub == "test")
            or (name in {"npm", "pnpm", "yarn", "bun"} and rest[:2] == ["run", "test"])
            or (name == "node" and sub == "--test")):
        return "testing"
    return "command"


def activity(item: dict, *, started: bool) -> tuple[str, str] | None:
    item_type = item.get("type")
    if item_type == "command_execution":
        kind = _command_kind(item.get("command"))
    elif item_type == "file_change":
        kind = "editing"
    elif item_type == "web_search":
        kind = "searching"
    elif item_type == "mcp_tool_call":
        kind = "tool"
    else:
        return None
    if kind == "grep":
        # A search with no matches exits with 1 even when it ran successfully.
        if (not started and item.get("exit_code") == 1 and not item.get("error")
                and item.get("status") in (None, "failed", "completed")):
            return "searching", "completed"
        kind = "searching"
    if started:
        return kind, "active"
    code = item.get("exit_code")
    failed = item.get("status") in ("failed", "declined", "cancelled", "canceled") or item.get("error")
    if failed or (type(code) is int and code != 0):
        return kind, "failed"
    return kind, "completed"
