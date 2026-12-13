"""L07 only: count fixed fixture lines in native tool results, never save tool contents."""
from __future__ import annotations

import json

from tests.unit.work_eval.checkout_flow import FILES

# Both of these are byte-identical across all six deliveries. The target, prompts,
# patch output and assistant messages are deliberately not evidence of repeat reads.
_REFERENCES = {"test_checkout.py": "tests", "failures.txt": "failures"}
_MARKERS = {
    label: {line.strip() for line in FILES[path].splitlines() if len(line.strip()) >= 12
            and not any(line.strip() in src for name, src in FILES.items() if name != path)}
    for path, label in _REFERENCES.items()
}


def reference_facts(items):
    full = excerpts = 0
    for item in items:
        if not isinstance(item, dict) or item.get("path") not in _REFERENCES:
            continue
        source = FILES[item["path"]]
        if item.get("fullText") == source:
            full += 1
        lines, excerpt = source.splitlines(), item.get("excerpt")
        if (isinstance(excerpt, list) and excerpt and
                all(isinstance(pair, list) and len(pair) == 2 and type(pair[0]) is int
                    and 1 <= pair[0] <= len(lines) and pair[1] == lines[pair[0] - 1] for pair in excerpt)):
            excerpts += 1
    return {"reference_full": full, "reference_excerpts": excerpts}


class CheckoutReads:
    """One Work. An unchanged line seen on an earlier revision counts once per revision."""
    def __init__(self):
        self.seen = {label: set() for label in _MARKERS}

    def observe(self, raw, commands):
        calls = {}
        hits = {label: set() for label in _MARKERS}
        outputs = 0
        for line in raw.splitlines():
            if b'"response_item"' not in line:
                continue
            record = json.loads(line)
            item = record.get("payload")
            if record.get("type") != "response_item" or not isinstance(item, dict):
                continue
            call = item.get("call_id")
            if not isinstance(call, str) or not call:
                continue
            kind = item.get("type")
            if ((kind == "function_call" and item.get("name") in (
                    "exec_command", "write_stdin", "shell_command", "shell"))
                    or (kind == "custom_tool_call" and item.get("name") in ("exec", "wait"))):
                calls[call] = kind + "_output"
            if call not in calls or kind != calls[call]:
                continue
            output = item.get("output")
            if isinstance(output, list):
                blocks = [block["text"] for block in output if isinstance(block, dict)
                          and block.get("type") in ("input_text", "output_text") and isinstance(block.get("text"), str)]
                if not blocks:
                    return None
                output = "\n".join(blocks)
            if not isinstance(output, str):
                continue
            outputs += 1
            del calls[call]
            # A command can return multiple files or just a matching grep line.
            for label, markers in _MARKERS.items():
                hits[label].update(text for text in markers if text in output)
        if calls or (not outputs and commands != 0):
            return None
        result = {"tool_outputs": outputs}
        for label, lines in hits.items():
            result[label] = len(lines)
            result[label + "_repeated"] = len(self.seen[label] & lines)
            self.seen[label].update(lines)
        return result
