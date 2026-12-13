"""Tool evidence in L07 must come from the current verified native turn."""
import json

import pytest

from evals.work import codex
from tests.unit.work_eval.checkout_flow import FILES
from tests.unit.work_eval.checkout_reads import CheckoutReads, reference_facts


def event(kind, **fields):
    return json.dumps({"type": "response_item", "payload": {"type": kind, **fields}}).encode() + b"\n"


def test_reference_counts_only_matched_outputs_and_deduplicates_across_a_work():
    tracker = CheckoutReads()
    test = FILES["test_checkout.py"]
    line = next(s for s in test.splitlines() if "test_coupon(" in s)
    diagnostic = next(s for s in FILES["failures.txt"].splitlines() if "test_coupon " in s)
    ignored = (event("message", call_id="0", output=test)
               + event("function_call_output", call_id="orphan", output=test)
               + event("function_call", name="apply_patch", call_id="patch")
               + event("function_call_output", call_id="patch", output=test))
    a = (event("custom_tool_call", name="exec", call_id="private", input=test)
         + event("custom_tool_call_output", call_id="private",
                 output=[{"type": "input_text", "text": f"21: {line}\n{line}\n{diagnostic}"},
                         {"type": "image", "text": test}]))
    b = (event("function_call", name="exec_command", call_id="other")
         + event("function_call_output", call_id="other", output=line))
    result = tracker.observe(ignored + a + b, 3)
    assert result == {"tool_outputs": 2, "tests": 1, "failures": 1, "tests_repeated": 0, "failures_repeated": 0}
    assert tracker.observe(b, 1) == dict(result, tool_outputs=1, failures=0, tests_repeated=1)
    assert tracker.observe(a, 1) == dict(result, tool_outputs=1, failures_repeated=1, tests_repeated=1)
    assert CheckoutReads().observe(a, 1)["tests_repeated"] == 0


def test_missing_output_does_not_count_as_zero_or_pollute_later_turns():
    tracker = CheckoutReads()
    raw = event("function_call", name="exec_command", call_id="read")
    assert tracker.observe(raw, 1) is None
    assert tracker.observe(b"", 2) is None
    assert tracker.observe(b"", 0) == {"tool_outputs": 0, "tests": 0, "failures": 0,
                                       "failures_repeated": 0, "tests_repeated": 0}
    observed = tracker.observe(raw + event("function_call_output", call_id="read",
                                           output=FILES["failures.txt"]), 1)
    assert observed["failures"] > 0 and observed["failures_repeated"] == 0


def test_shared_source_and_assertions_cannot_prove_return_of_a_different_file():
    tracker = CheckoutReads()

    def output(name):
        return tracker.observe(event("custom_tool_call", name="exec", call_id="one") +
                               event("custom_tool_call_output", call_id="one",
                                     output=[{"type": "output_text", "text": FILES[name]}]), 1)

    for _ in range(2):
        assert output("settlement.py")["tests"] == 0
        assert output("test_checkout.py")["failures"] == 0
        assert output("failures.txt")["tests"] == 0


@pytest.mark.parametrize("blocks", [[], [{"type": "image"}], [{"type": "unknown", "text": "unsupported"}]])
def test_unrecognized_output_must_not_appear_as_no_reads(blocks):
    raw = (event("custom_tool_call", name="exec", call_id="one") +
           event("custom_tool_call_output", call_id="one", output=blocks))
    assert CheckoutReads().observe(raw, 1) is None


def test_only_whole_current_references_and_verified_excerpt_lines_count():
    source = FILES["failures.txt"].splitlines()
    valid = [{"path": "test_checkout.py", "fullText": FILES["test_checkout.py"]},
             {"path": "failures.txt", "excerpt": [[2, source[1]], [3, source[2]]]}]
    assert reference_facts(valid) == {"reference_full": 1, "reference_excerpts": 1}
    valid[1]["excerpt"][0][0] = 0
    valid[0]["fullText"] += "stale"
    assert reference_facts(valid) == {"reference_full": 0, "reference_excerpts": 0}


def test_control_only_applies_to_l07_and_does_not_run_implicitly(monkeypatch):
    monkeypatch.setattr(codex, "_run", lambda *_: pytest.fail("unexpected worker"))
    assert codex.main(["--case", "L07", "--strategy", "continue", "--background", "off"]) == 0
    for mode in (["--live", "--case", "all"], ["--check"], ["--live", "--case", "L06", "--rounds", "10"]):
        with pytest.raises(SystemExit):
            codex.main([*mode, "--background", "off"])
