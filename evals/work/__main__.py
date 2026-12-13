"""Run the offline channel and delivery suite together, or reproduce a single observation."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .bank import IDS, LABELS, ROOT, inputs, rubric
from .report import build, exit_code, load_baseline, markdown
from .runner import run


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m evals.work", description="VortoOne Work Eval 离线回放")
    parser.add_argument("--list", action="store_true", help="列出场景，不运行")
    parser.add_argument("--case", choices=IDS, nargs="+", metavar="ID", help="仅回放指定案例")
    parser.add_argument("--out", type=Path, help="报告目录，默认按时间新建")
    parser.add_argument("--strict", action="store_true", help="任何未通过的场景返回 1")
    parser.add_argument("--compare", type=Path, help="与同题库的基线或 results.json 比较，退步时返回 1")
    args = parser.parse_args(argv)
    selected = [key for key in IDS if not args.case or key in args.case]
    try:
        inputs()
        rules = rubric()
        if args.list:
            for key in selected:
                print(key, rules[key]["group"], rules[key]["title"])
            return 0
        before = load_baseline(args.compare, selected) if args.compare else None
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        out = args.out or ROOT.parent / "reports" / "work" / timestamp
        out.mkdir(parents=True, exist_ok=True)
        if any((out / f).exists() for f in ("results.json", "report.md")):
            parser.error("目录中已有报告，请换一个目录")
        report = build(run(selected), before)
        rendered = markdown(report)
        with (out / "results.json").open("x", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
        with (out / "report.md").open("x", encoding="utf-8") as handle:
            handle.write(rendered)
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"Work Eval 运行错误  {exc}", file=sys.stderr)
        return 2
    for name, counts in report["counts"].items():
        print(name, "  ".join(f"{label} {counts[k]}" for k, label in LABELS.items()))
    for key, row in report["cases"].items():
        if row["status"] in {"fail", "error", "gap"}:
            print(key, LABELS[row["status"]], row["reason"])
    if before is not None:
        print("较基线退步或失去已测覆盖", ", ".join(report["regressions"]) or "无")
    print(out / "report.md")
    return exit_code(report, args.strict)


if __name__ == "__main__":
    raise SystemExit(main())
