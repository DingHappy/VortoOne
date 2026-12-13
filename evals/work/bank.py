"""Offline Work Eval inputs. Keep grading keys out of the messages sent to agents."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHANNEL = tuple(f"C{i:02}" for i in range(1, 25))
DELIVERY = tuple(f"D{i:02}" for i in range(1, 7))
IDS = CHANNEL + DELIVERY
OUTCOMES = ("pass", "fail", "partial", "gap")
LABELS = dict(zip((*OUTCOMES, "error"), ("通过", "失败", "部分验证", "未接入", "运行错误")))


def _indexed(path, ids):
    rows = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        key = row["case_id"]
        if key in rows:
            raise ValueError(f"{path.name} 重复编号 {key}")
        rows[key] = row
    if set(rows) != set(ids):
        raise ValueError(f"{path.name} 编号不匹配 {sorted(set(rows) ^ set(ids))}")
    return rows


def inputs(directory=ROOT):
    cases = _indexed(directory / "inputs.jsonl", CHANNEL)
    cases.update(_indexed(directory / "deliveries.jsonl", DELIVERY))
    for key, row in cases.items():
        if not row["events"] or not row["initial_state"]:
            raise ValueError(f"{key} 缺少场景")
        last, seen = -1, {}
        for event in row["events"]:
            t, mid = event["t"], event["id"]
            if type(t) is not int or t < 0 or t < last or not mid or not event["body"] or not event["actor"]:
                raise ValueError(f"{key} 事件缺失或乱序")
            last = t
            content = (event["actor"], event["body"])
            if seen.setdefault(mid, content) != content:
                raise ValueError(f"{key} 同一消息编号的内容发生变化")
    return cases


def rubric(directory=ROOT):
    rows = _indexed(directory / "rubric.jsonl", CHANNEL)
    rows.update(_indexed(directory / "delivery-rubric.jsonl", DELIVERY))
    for key, row in rows.items():
        for field in ("category", "title", "group", "expected", "pass_if", "fail_if"):
            if not row[field].strip():
                raise ValueError(f"{key} 缺少 {field}")
    return rows


def fingerprint(directory=ROOT):
    data = json.dumps([inputs(directory), rubric(directory)], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()
