"""Offline L07 checks. Only the fixed reference project ever goes to Python."""
import subprocess
import sys

import pytest

from src.workflow.members.channel_request import expectation
from tests.unit.work_eval.checkout_flow import FILES, REQUESTS, TARGETS, check, expected


_CASES = ("test_quantity", "test_coupon", "test_shipping", "test_capture", "test_refundable", "test_remaining")
_LINES = (2, 6, 9, 5, 9, 13)


def test_requests_are_dispatchable_and_change_one_distinct_line_per_delivery():
    assert len(REQUESTS) == len(TARGETS) == len(_CASES)
    assert expected(0) == FILES
    for n, request in enumerate(REQUESTS, 1):
        assert expectation(request) == "result" and request.startswith("@alex 请修改 ")
        assert _CASES[n - 1] in request and TARGETS[n - 1] in request
        old, new = expected(n - 1), expected(n)
        assert [name for name in new if new[name] != old[name]] == [TARGETS[n - 1]]
        assert check(new, n) == [(path, range(line, line + 1)) for path, line in zip(TARGETS[:n], _LINES)]


@pytest.mark.parametrize("revision", range(7))
def test_reference_checkout_reproduces_next_failure_without_losing_previous_fixes(tmp_path, revision):
    # Isolated interpreter with no inherited Python path, site packages, login or model.
    # No delivery, model response or runtime-generated module is used here.
    for name, source in expected(revision).items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    selected = ["test_checkout.Checkout." + case for case in _CASES[:revision + 1]]
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-S", "-c",
         "import sys, unittest; sys.path.insert(0, '.'); unittest.main(module=None)", *selected],
        cwd=tmp_path, capture_output=True, text=True, timeout=15,
    )
    assert f"Ran {len(selected)} test" in result.stderr
    if revision == len(_CASES):
        assert result.returncode == 0 and result.stderr.strip().endswith("OK")
    else:
        assert result.returncode == 1
        failures = 16 if revision == 2 else 1
        assert result.stderr.count("FAIL: " + _CASES[revision]) == failures
        assert result.stderr.strip().endswith(f"FAILED (failures={failures})")
        for line in result.stderr.splitlines():
            if line.startswith("AssertionError:"):
                assert line in FILES["failures.txt"]


def test_static_checker_allows_equivalent_returns_and_preserves_evidence_locations():
    source = expected(6)
    source["settlement.py"] = source["settlement.py"].replace('order["total"]', "(order['total'])")
    source["pricing.py"] = source["pricing.py"].replace("unit_cents * quantity", "(unit_cents*quantity)")
    assert check(source, 6) == check(expected(6), 6)


@pytest.mark.parametrize("defect", ["regress", "future", "extra", "test", "failure_log", "syntax", "extra_action"])
def test_static_checker_rejects_other_edits_and_incomplete_work(defect):
    source = expected(4)
    if defect == "regress":
        source["pricing.py"] = FILES["pricing.py"]
    elif defect == "future":
        source = expected(5)
    elif defect == "extra":
        source["unused.py"] = ""
    elif defect == "test":
        source["test_checkout.py"] = ""
    elif defect == "failure_log":
        del source["failures.txt"]
    else:
        code = "return (" if defect == "syntax" else 'print("changed"); return order["total"]'
        source["settlement.py"] = source["settlement.py"].replace('return order["total"]', code)
    with pytest.raises(ValueError):
        check(source, 4)
