"""Opt-in L07 only. Observe synthetic inputs and native usage boundaries without logging text."""
from datetime import datetime
import json
import os

from tests.unit.work_eval.checkout_flow import REQUESTS

MEMORY = ("结算服务按金额的最小单位记录价格，测试使用本地固定的订单样例。"
          "各阶段共用订单字段，交付时保留先前已通过的修复。")
_OPEN = "<vortocode_untrusted_memory>"
_CLOSE = "</vortocode_untrusted_memory>\n"


class CacheProbe:
    """The only authors in this L07 fixture are the same requester and the executing agent."""

    def __init__(self, root, mode):
        from src.memory import team_memory

        team_memory.share(root, "checkout-convention", MEMORY, "owner")
        self.mode = mode
        self.last = None

    def prepare(self, prompt, system, cwd, turns, strategy):
        from src.agents.channel_references import INSTRUCTION
        from src.workflow.members.channel_request import DIRECT_INSTRUCTION

        turn = turns[-1]
        before, protocol, assignment = prompt.rpartition(INSTRUCTION)
        materials, direct, request = assignment.rpartition(DIRECT_INSTRUCTION)
        left, start, rest = before.partition(_OPEN + "团队共享背景。")
        block, close, right = rest.partition(_CLOSE)
        team = start + block + close
        expected = REQUESTS[turn["revision"] - 1].removeprefix("@alex ")
        if (not protocol or not direct or not start or not close or MEMORY not in block
                or expected not in request or prompt.count(MEMORY) != 1):
            raise ValueError("unexpected synthetic assignment")
        previous = self.last
        resume = turn["resume_requested"]
        boundary = (not resume or not previous or previous[0] != team or previous[1] != system
                    or turns[-2].get("compactions") != 0 or (strategy == "compact" and turn["revision"] == 4))
        minimal = self.mode == "cache-session" and not boundary
        if minimal:
            # The fixture has no other participants or unseen external updates. Preserve
            # the new checkout, delivery protocol, latest instruction and acceptance text.
            prompt = left + right + protocol + direct + request
        old = previous[2] if previous and resume else ""
        self.last = (team, system, prompt, str(cwd))
        return prompt, {
            "session_only": minimal,
            "team_bytes": 0 if minimal else len(team.encode()),
            "assignment_background_bytes": 0 if minimal else len(materials.encode()),
            "current_request_bytes": len((direct + request).encode()),
            "system_unchanged": system == previous[1] if resume and previous else None,
            "cwd_changed": str(cwd) != previous[3] if resume and previous else None,
            "prompt_prefix_bytes": len(os.path.commonprefix([old, prompt]).encode()) if old else None,
        }


def usage_boundaries(raw):
    """Align returned tool payload sizes with raw usage snapshots, including duplicates."""
    rows = []
    size = outputs = 0
    start = None
    for line in raw.splitlines():
        event = json.loads(line)
        item = event.get("payload")
        if not isinstance(item, dict):
            continue
        if event.get("type") == "response_item" and item.get("type") in (
                "function_call_output", "custom_tool_call_output"):
            outputs += 1
            size += len(json.dumps(item.get("output"), ensure_ascii=False, separators=(",", ":")).encode())
        if (event.get("type") == "event_msg" and item.get("type") == "token_count"
                and isinstance(item.get("info"), dict)):
            stamp = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
            if start is None:
                start = stamp
            rows.append({"tool_bytes": size, "tool_results": outputs,
                         "elapsed_ms": round((stamp - start).total_seconds() * 1000)})
            size = outputs = 0
    return rows
