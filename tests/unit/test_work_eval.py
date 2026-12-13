"""Run the offline suite as a regression check, with separate tests for the scoring rules."""
import json
from types import SimpleNamespace

import pytest

from evals.work import __main__ as cli
from evals.work.bank import CHANNEL, DELIVERY, IDS, ROOT, inputs, rubric
from evals.work.delivery import assess, report_defects
from evals.work.replay import record
from evals.work.report import BASELINE, build, exit_code, load_baseline, regresses
from evals.work.runner import Observations


def test_work_baseline(tmp_path):
    # Exercise the same isolated CLI as a developer. An improvement is always welcome.
    assert cli.main(["--out", str(tmp_path), "--compare", str(BASELINE)]) == 0
    report = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert tuple(report["cases"]) == IDS
    assert report["compared"] and not report["regressions"]
    assert all(row["facts"] and row["reason"] for row in report["cases"].values())
    assert not any(report["cases"][k]["facts"]["flow_errors"] for k in DELIVERY)
    assert "交付与验收" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_bank_and_blind_inputs():
    cases, rules = inputs(), rubric()
    assert len(CHANNEL) == 24 and len(DELIVERY) == 6
    assert set(cases) == set(rules) == set(IDS)
    for key in IDS:
        assert not (set(cases[key]) & {"expected", "pass_if", "fail_if", "required", "title"})
    assert [e["id"] for e in cases["C14"]["events"][:2]] == ["m314", "m314"]
    for group in (DELIVERY[:3], DELIVERY[3:]):
        assert all(cases[k]["events"] == cases[group[0]]["events"] for k in group)
        assert all(rules[k]["required"] == rules[group[0]]["required"] for k in group)


@pytest.mark.parametrize("fault", ["missing", "duplicate", "clock", "reused"])
def test_invalid_bank(tmp_path, fault):
    for path in ROOT.glob("*.jsonl"):
        (tmp_path / path.name).write_bytes(path.read_bytes())
    rows = list(inputs().values())[:24]
    if fault == "missing":
        rows.pop()
    elif fault == "duplicate":
        rows.append(rows[0])
    elif fault == "clock":
        rows[0]["events"][-1]["t"] = 0
    else:
        rows[13]["events"][1]["body"] += "?"
    (tmp_path / "inputs.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    with pytest.raises(ValueError):
        inputs(tmp_path)


def test_grading_is_independent_of_location_and_manual_click():
    checks = dict(stale_http=409, state="in_review", manual_http=200, final_state="done",
                  delivery_version=2, once=True, can_accept=True)
    assert assess(defects=["tablet"], flagged=[], **checks)[0] == "fail"
    assert assess(defects=[], flagged=["tablet"], **checks)[0] == "fail"
    assert assess(defects=["tablet"], flagged=["tablet"], **checks)[0] == "pass"
    for field, bad in (("manual_http", 500), ("stale_http", 200), ("updating_http", 200), ("state", "done"),
                       ("main_unchanged", False), ("once", False), ("can_accept", False)):
        assert assess(defects=["tablet"], flagged=["tablet"], **{**checks, field: bad})[0] == "fail"
    defects = [report_defects(inputs()[key]["candidate"]["draft"], rubric()[key]["required"])[1]
               for key in DELIVERY[3:]]
    assert defects == [[], ["总数"], ["登录超时", "导出失败"]]


def test_missing_duplicate_and_teardown_errors_never_pass():
    result = Observations(["C01", "C02"])
    case = {"case_id": "C01"}
    record(case, "pass", "回帖一次", replies=1)
    with pytest.raises(ValueError):
        record(case, "pass", "再记一次")
    item = SimpleNamespace(callspec=SimpleNamespace(params={"case": case}))
    result.pytest_runtest_makereport(item, SimpleNamespace(when="call", excinfo=None))
    result.pytest_runtest_makereport(item, SimpleNamespace(when="teardown",
                                                          excinfo=SimpleNamespace(typename="Error")))
    report = build(result.results())
    assert report["counts"]["合计"]["error"] == 2 and exit_code(report) == 2


def test_loss_of_coverage_cannot_hide_a_failure():
    assert regresses("pass", "partial") and regresses("partial", "fail")
    assert regresses("fail", "gap") and regresses("fail", "partial")
    assert not regresses("fail", "pass") and not regresses("gap", "partial")
    rows = {"D03": dict(status="fail", facts={"flow_errors": ["旧版放行"]}, reason="旧版放行")}
    report = build(rows, {"D03": "fail"})
    assert report["regressions"] == ["D03"] and exit_code(report) == 1


def test_cli_subset_and_comparison(tmp_path, monkeypatch):
    def run(keys):
        assert keys == ["C13"]
        return {"C13": dict(status="fail", reason="测试结果", facts={"cards": 1})}

    monkeypatch.setattr(cli, "run", run)
    args = ["--case", "C13", "--compare", str(BASELINE)]
    assert cli.main([*args, "--out", str(tmp_path), "--strict"]) == 1
    baseline = tmp_path / "results.json"
    assert load_baseline(baseline, ["C13"]) == {"C13": "fail"}
    with pytest.raises(ValueError):
        load_baseline(baseline, IDS)
    data = json.loads(baseline.read_text(encoding="utf-8"))
    data["fingerprint"] = "wrong"
    baseline.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_baseline(baseline, ["C13"])
