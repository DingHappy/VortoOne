"""频道每周上限与每周用量报告（ADR-038 第 5 节第 12、13 条；主人 2026-12-10 定用每周美元、默认不设）。"""
import json
import time
from datetime import date, datetime

import pytest

from src.agents.harness_quotas import record_harness_usage
from src.llm import usage_ledger as ledger
from src.scheduling import weekly_usage
from src.scheduling.patrols import PatrolContext
from src.utils.state_dir import state_dir
from src.web import app_usage
from src.workflow.staff.budgets import StaffBudgets
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_team_channels import _create
from tests.unit.test_usage_page import PRICED, _spend, priced  # noqa: F401 - pytest fixture


def _team_channel(case):
    """一个团队频道：成员在里面，agent 也在里面；返回 (频道路径, 频道 id, 成员, 成员在频道里叫 agent 的任务)。"""
    member = _join(case)
    path = _create(case, "dev", people=[member.member_id])
    assert case["owner"].post(f"{path}/members", json={"agentId": case["agent"]["id"]}).status_code == 204
    sent = member.post(f"{path}/messages", json={"body": f"@{case['staff']['id']} 帮我看看"})
    assert sent.status_code == 200, sent.text
    [task] = [t for t in TaskLedger(case["root"]).list(limit=20)
              if ((t.collaboration or {}).get("dispatch") or {}).get("channel")]
    return path, path.rsplit("/", 1)[1], member, task


def test_a_channel_over_its_weekly_cap_takes_no_new_agent_work_until_raised(priced):
    owner, base = priced["owner"], priced["base"]
    path, channel_id, member, task = _team_channel(priced)
    _spend(priced, task, PRICED, 1_000_000, 0)                                  # 这个频道本周 1 美元
    priced["pool"].jobs.clear()
    task.status = "done"
    TaskLedger(priced["root"]).save(task)                                       # 上一件做完了，不是「还在忙」
    assert owner.put(f"{base}/usage/limits", json={"channels": {"ch_nope": 1}}).status_code == 400
    saved = owner.put(f"{base}/usage/limits", json={"channels": {channel_id: 0.5}})
    assert saved.status_code == 200 and saved.json()["channels"] == {channel_id: 0.5}
    posted = []
    for who, text in ((member, "再看看"), (owner, "我来叫")):                    # 所有者也一样：频道上限只看频道
        sent = who.post(f"{path}/messages", json={"body": f"@{priced['staff']['id']} {text}"})
        assert sent.status_code == 200
        posted.append(sent.json()["id"])
    assert len([t for t in TaskLedger(priced["root"]).list(limit=20)
                if ((t.collaboration or {}).get("dispatch") or {}).get("channel")]) == 1   # 没派出新活
    for message_id in posted:
        replies = [row["body"] for row in owner.get(f"{path}/messages", params={"threadId": message_id}).json()["messages"]]
        assert any("这个频道本周的用量到上限了" in body for body in replies), replies
    assert owner.put(f"{base}/usage/limits", json={"channels": {channel_id: None}}).json()["channels"] == {}
    assert member.post(f"{path}/messages", json={"body": f"@{priced['staff']['id']} 现在呢"}).status_code == 200
    assert len([t for t in TaskLedger(priced["root"]).list(limit=20)
                if ((t.collaboration or {}).get("dispatch") or {}).get("channel")]) == 2


def test_the_weekly_report_splits_by_channel_role_and_engine_and_lists_expired_quota(priced):
    owner, base = priced["owner"], priced["base"]
    _path, channel_id, member, task = _team_channel(priced)
    _spend(priced, task, PRICED, 1_000_000, 0)                                  # 原生 agent，按量付费 1 美元
    source = f"staff:{StaffBudgets(priced['root']).instance}:-:{priced['staff']['id']}:{task.id}"
    with ledger.usage_source(source):                                           # 频道里的外部 harness 回合
        record_harness_usage(priced["root"], "claude-code", usage={"input_tokens": 3000, "output_tokens": 1000})
    record_harness_usage(priced["root"], "claude-code", usage={"input_tokens": 99, "output_tokens": 1})  # 别处：不记
    ledger.record(20_000, 0, source="对话", model=PRICED, today=date.today())  # 主助理
    path = state_dir(priced["root"]) / "harness_quotas.json"
    store = json.loads(path.read_text(encoding="utf-8"))
    store["claude-code"]["windows"] = [{"label": "5h", "remainingPercent": 35, "resetsAt": time.time() - 60}]
    path.write_text(json.dumps(store), encoding="utf-8")
    owner.put(f"{base}/usage/limits", json={"channels": {channel_id: 5}})
    report = owner.get(f"{base}/usage/weekly").json()
    channel = next(row for row in report["channels"] if row["id"] == channel_id)
    outside = next(row for row in report["channels"] if row["id"] == "")
    assert channel["tokens"] == 1_004_000 and channel["costUsd"] == pytest.approx(1.0) and channel["limitUsd"] == 5
    assert outside["tokens"] == 20_000 and channel["sharePercent"] == 98
    assert {row["id"] for row in report["roles"]} >= {"main"}
    assert [row["remainingPercent"] for row in report["expired"]] == [35]
    assert app_usage.weekly_text(priced["root"]) == ""                         # 上周没有数据：周一不推
    assert member.get(f"{base}/usage/weekly").status_code in (403, 404)        # 金额只给所有者


async def test_the_monday_patrol_sends_last_weeks_summary_once():
    sent = []

    async def notify(text, **_):
        sent.append(text)
        return True
    weekly_usage.set_weekly_usage_composer(lambda root: "上周用了 12 万 token")
    try:
        state = {}
        for now in (datetime(2026, 12, 13, 10, 0), datetime(2026, 12, 14, 8, 0),      # 周日、周一 9 点前
                    datetime(2026, 12, 14, 9, 30), datetime(2026, 12, 14, 15, 0)):     # 周一 9 点后，再一轮
            await weekly_usage.patrol(PatrolContext(root="/x", now=now, notify=notify, state=state))
        assert sent == ["上周用了 12 万 token"] and state["weekly_usage"] == "2026-W51"
    finally:
        weekly_usage.set_weekly_usage_composer(None)
