"""The design shortcut is opt-in and accepts shipped workbench IDs only."""

import json
from pathlib import Path

import pytest

from src.workflow.workbench_space import layout_prompt
from src.workflow.workbench_space.layout_prompt import parse_layout, workbench_layout_prompt

LAYOUT = {
    "version": 1,
    "title": "private-title",
    "scope": "review",
    "panels": ["criteria", "deliverables"],
}
REPLY = "private-reasoning\n```vorto-workbench\n" + json.dumps(LAYOUT) + "\n```"
FOLLOW_UP = "这个改成团队所有人都在跟进的任务，按状态分列的看板，只看高优先级，最近动态放到第一位，其他模块保留。"


@pytest.mark.parametrize(
    "text",
    [
        "帮我搭一个团队交付验收工作台，只看待验收的任务，按照截止日期分组。",
        "请帮我设计一个工作台。\n用来跟进新建任务，按状态分列。",
        "我想要一个看自己任务的工作台",
        "给我一个上线验收台，只看待验收的任务。",
        "帮我做个交付看板",
        "帮我搭个工作台，只看未完成任务，按截止时间排序。",
        "请把工作台改成按日期分组的日程",
        "Please build a team dashboard to track deliverables.",
        "Design a workbench for me.\nCreate a task board for pending reviews.",
        "Can you make a task board for my team?",
    ],
)
def test_explicit_design_uses_only_bundled_plugins(text):
    system = workbench_layout_prompt(text)
    assert system and "vorto-workbench" in system and text not in system
    manifest = json.loads(Path(layout_prompt.__file__).with_name("layout_plugins.json").read_text())
    for kind in ("scopes", "views", "panels", "filters"):
        for key, spec in manifest[kind].items():
            assert key in system and spec["description"] in system


@pytest.mark.parametrize(
    "text",
    [
        "工作台需要哪些权限？",
        "我需要工作台权限",
        "I need access to the dashboard",
        "帮我看一下工作台任务",
        "如何设计一个工作台？",
        "请把这条任务的负责人改成张三",
        "把 #42 的截止日期改成下周五",
        "请把任务状态改成已完成",
        "帮我创建一个任务，标题是优化工作台",
        "帮我拆解任务\n\n以下仅为参考\n\n> #6 为运营团队创建工作台",
        "> 给我搭一个工作台",
        "请翻译这个例子\n```text\n帮我搭一个工作台\n```",
        "请不要帮我创建工作台",
        "Please explain why the dashboard build failed.",
        "Can you review the API change in dashboard.tsx?",
        "Please change the deadline on issue #42 to Friday.",
        "Create a task to redesign the dashboard",
        "工作台显示不正常",
        "",
    ],
)
def test_ordinary_requests_stay_on_normal_path_even_after_proposal(text):
    assert workbench_layout_prompt(text, prior_layout=REPLY) is None


@pytest.mark.parametrize(
    "text",
    [
        FOLLOW_UP,
        "只显示逾期任务",
        "把视图改成日程，再加上负责人。",
        "Show only overdue tasks",
        "Move activity to the top",
    ],
)
def test_revisions_require_one_known_layout_and_never_replay_other_content(text):
    assert workbench_layout_prompt(text) is None
    assert workbench_layout_prompt(text, prior_layout=REPLY + "\n" + REPLY) is None
    assert workbench_layout_prompt(text, prior_layout=REPLY.replace("criteria", "unknown")) is None
    assert workbench_layout_prompt(text, prior_layout="x" * 8200 + "\n" + REPLY) is None
    system = workbench_layout_prompt(text, prior_layout=REPLY)
    assert '"scope": "review"' in system and '"deliverables"' in system
    assert "private-" not in system


@pytest.mark.parametrize(
    "invalid",
    [
        {"version": True},
        {"version": 2},
        {"scope": "all"},
        {"view": ["agenda"]},
        {"panels": []},
        {"panels": ["brief", "brief"]},
        {"panels": ["script"]},
        {"filters": None},
        {"filters": ["overdue", "dueToday"]},
        {"filters": ["external"]},
        {"filters": ["blocked", "blocked"]},
        {"filters": [{}]},
        {"tool": "send"},
        {"title": "   "},
        {"title": "🙃" * 17},
        {"title": "x\u202e"},
    ],
)
def test_invalid_payload_cannot_become_revision_context(invalid):
    assert parse_layout(json.dumps({**LAYOUT, **invalid})) is None


def test_legacy_layout_filters_and_size_limits():
    assert parse_layout(json.dumps(LAYOUT)) == LAYOUT
    updated = {**LAYOUT, "filters": ["highPriority", "blocked"], "view": "agenda"}
    assert parse_layout(json.dumps(updated)) == updated
    for payload in ["{", "null", "[" * 2048, " " * 2048 + json.dumps(updated)]:
        assert parse_layout(payload) is None
    assert workbench_layout_prompt("请帮我设计一个工作台。" + "x" * 8000) is None
