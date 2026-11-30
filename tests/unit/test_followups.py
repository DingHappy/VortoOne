"""跟进建议：子 Agent 记范围外发现（不顺手改）、去重限量、Desktop 一键开始或忽略、不进「等你处理」。"""
from __future__ import annotations

from tests.tool_authorization import authorized_tools

import pytest

from src.workflow.tasks import followups


def test_ledger_dedups_caps_per_source_and_tracks_state(tmp_path):
    root = str(tmp_path)
    first = followups.add(root, title="给 parse_date 补时区测试", detail="utils/dates.py", source="修登录")
    again = followups.add(root, title="给 parse_date  补时区测试", source="另一个任务")      # 空白差异：同一件事
    assert again["id"] == first["id"] and len(followups.list_open(root)) == 1
    followups.add(root, title="二", source="修登录")
    followups.add(root, title="三", source="修登录")
    with pytest.raises(followups.FollowupError, match="已记了 3 条"):
        followups.add(root, title="四", source="修登录")
    with pytest.raises(followups.FollowupError):
        followups.add(root, title="  ", source="修登录")

    started = followups.mark_started(root, first["id"], "task-1")
    assert started["status"] == "started" and started["task_id"] == "task-1"
    with pytest.raises(followups.FollowupError, match="已经处理过"):
        followups.dismiss(root, first["id"])
    assert "修登录" in followups.task_prompt(first) and "utils/dates.py" in followups.task_prompt(first)
    assert [item["kind"] for item in followups.decision_items(root)] == ["followup", "followup"]
    assert all(item["severity"] == "low" and item["can_dismiss"] for item in followups.decision_items(root))


async def test_sub_agent_tool_records_instead_of_fixing(tmp_path):
    from src.agents.dev_tools import build_followup_tool, followup_note
    recorded: list = []
    tool = authorized_tools(build_followup_tool(str(tmp_path), "修登录", recorded), human=False)
    assert not tool.read_only and "不要顺手去改" in tool.description
    reply = await tool.handler({"title": "README 的安装步骤过时了", "detail": "还写着 pip install -r"})
    assert "已记为跟进建议" in reply and recorded == ["README 的安装步骤过时了"]
    [entry] = followups.list_open(str(tmp_path))
    assert entry["source"] == "修登录"
    assert "README 的安装步骤过时了" in followup_note(recorded) and followup_note([]) == ""


def test_followups_are_not_in_needs_you(tmp_path):
    from src.workflow.tasks.attention import attention_items
    followups.add(str(tmp_path), title="顺手发现的问题", source="x")
    assert attention_items(str(tmp_path)) == []                     # 建议不挡事，不占早报和语音


