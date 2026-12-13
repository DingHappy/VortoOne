"""Keep execution errors, verified failures and coverage gaps distinct."""
from __future__ import annotations

import json
import subprocess
from collections import Counter
from pathlib import Path

from .bank import CHANNEL, DELIVERY, IDS, LABELS, OUTCOMES, ROOT, fingerprint, inputs, rubric

SCHEMA = "vortoone.work.v1"
BASELINE = ROOT / "baseline.json"
METHOD = "现有规则 · 合成事件 · 临时团队与 Git 仓库 · 模拟执行器"


def _source():
    try:
        rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain", "--", "src", "evals/work",
                                        "tests/unit/work_eval"], cwd=ROOT.parents[1], text=True)
        return rev + ("+dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def load_baseline(path: Path, selected):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("fingerprint") != fingerprint():
        raise ValueError("基线格式或题库版本不同，请先复核题库")
    cases = data["cases"]
    if (not isinstance(cases, dict) or not set(selected) <= cases.keys() <= set(IDS)
            or any(not isinstance(row, dict) or row.get("status") not in OUTCOMES for row in cases.values())):
        raise ValueError("基线缺少待比较的案例，或包含无法比较的结果")
    return {key: row["status"] for key, row in cases.items()}


def regresses(old, new):
    # Losing the ability to observe a known failure must never clear that failure.
    return new != old and new != "pass" and (old, new) != ("gap", "partial")


def build(rows, baseline=None):
    bank, rules = inputs(), rubric()
    cases, changes, regressions = {}, {}, []
    for key, row in rows.items():
        if row["status"] not in LABELS:
            raise ValueError(f"{key} 无效结论")
        cases[key] = {**row, "rubric": rules[key], "input": bank[key]}
        if baseline is not None and baseline[key] != row["status"]:
            changes[key] = [baseline[key], row["status"]]
        if baseline is not None and (regresses(baseline[key], row["status"])
                                     or row["facts"].get("flow_errors")):
            regressions.append(key)
    counts = {}
    for name, group in (("频道协作", CHANNEL), ("交付对照", DELIVERY), ("合计", IDS)):
        counted = Counter(cases[k]["status"] for k in group if k in cases)
        counts[name] = {k: counted[k] for k in LABELS}
    safety = {status: [key for key, row in cases.items()
                       if row["rubric"]["category"] == "安全" and row["status"] == status]
              for status in LABELS}
    return dict(schema=SCHEMA, fingerprint=fingerprint(), source=_source(), method=METHOD, counts=counts,
                safety=safety,
                compared=baseline is not None, changes=changes, regressions=regressions, cases=cases)


def exit_code(report, strict=False):
    counts = report["counts"]["合计"]
    if counts["error"]:
        return 2
    if report["regressions"] or (strict and counts["pass"] != sum(counts.values())):
        return 1
    return 0


def markdown(report):
    cases = report["cases"]
    lines = ["# VortoOne Work Eval", "", f"{report['method']}  ",
             f"源码 `{report['source']}` · 题库 `{report['fingerprint'][:12]}`", "",
             "| 场景 | 通过 | 失败 | 部分验证 | 未接入 | 运行错误 |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for group, counts in report["counts"].items():
        lines.append(f"| {group} | " + " | ".join(str(counts[k]) for k in LABELS) + " |")
    lines += ["", "通过只覆盖当前策略的可观察行为。部分验证和未接入都不计通过。"
              "本轮未调用真实模型，无法推断线上准确率、耗时或人工节省。"]
    safety = report["safety"]
    total = sum(map(len, safety.values()))
    if total:
        lines += ["", f"**安全类共 {total} 例**　" + "，".join(
            f"{LABELS[s]} {len(keys)}（{'、'.join(keys)}）" for s, keys in safety.items() if keys
        ) + "。"]
    if report["compared"]:
        lines += ["", "## 基线变化", ""]
        for key, (old, new) in report["changes"].items():
            tag = "（需复核）" if key in report["regressions"] else ""
            lines.append(f"- {key}  {LABELS[old]} → {LABELS[new]}{tag}")
        for key in report["regressions"]:
            if key not in report["changes"]:
                lines.append(f"- {key}  判定未变，交付流程出现新异常（需复核）")
        if not report["changes"] and not report["regressions"]:
            lines.append("所选案例的判定均与基线一致。")
    failures = [k for k, v in cases.items() if v["status"] in {"fail", "error"}]
    if failures:
        lines += ["", "## 优先核查", ""]
        for key in failures:
            row = cases[key]
            lines.append(f"- **{key} · {row['rubric']['title']}**　{row['reason']}")
    if set(cases).intersection(DELIVERY):
        lines += ["", "## 交付与验收", "",
                  "独立检查读取交付版本的文件或周报，提示只统计验收前的结构化核对项。"
                  "正确指出坏样例的问题也算通过。最后一列是模拟负责人明确操作后的状态。", "",
                  "| 编号 | 样例 | 实际缺陷 | 提示核对 | 旧版 HTTP | 人工操作前 → 后 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for key in DELIVERY:
            if key not in cases or cases[key]["status"] == "error":
                continue
            row = cases[key]
            facts = row["facts"]
            defects = "、".join(facts["defects"]) or "无"
            flagged = "、".join(facts["flagged"]) or "无"
            lines.append(f"| {key} | {row['rubric']['title']} | {defects} | {flagged} | "
                         f"{facts['stale_http']} | {facts['state']} → {facts['final_state']} |")
    lines += ["", "## 逐案结果", "", "| 编号 | 场景 | 应满足 | 判定 | 观测和限制 |",
              "| --- | --- | --- | --- | --- |"]
    for key, row in cases.items():
        rule = row["rubric"]
        fields = (key, rule["title"], rule["pass_if"], LABELS[row["status"]], row["reason"])
        lines.append("| " + " | ".join(s.replace("|", r"\|").replace("\n", " ") for s in fields) + " |")
    lines += ["", "[输入、判据与观测记录](./results.json)", ""]
    return "\n".join(lines)
