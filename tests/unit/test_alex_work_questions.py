import pytest

from src.workflow.members.team_context import work_status_question


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("@alex 进度如何？", (True, None)),
        ("@alex 做到哪了？", (True, None)),
        ("@alex #12 进度怎么样？", (True, "12")),
        ("@alex 进度如何，顺便修一下登录", (False, None)),
        ("@alex 现在卡在哪？", (True, None)),
        ("@alex #12 做到哪了？", (True, "12")),
        ("@alex 请修复进度显示", (False, None)),
        ("#4 还差什么？", (True, "4")),
        ("#4 现在到哪一步了？", (True, "4")),
        ("还有什么需要我确认？", (True, None)),
        ("#4 还差什么？顺便改掉标题", (False, None)),
        ("#4 帮我验收", (False, None)),
    ],
)
def test_work_status_question(body, expected):
    assert work_status_question(body) == expected
