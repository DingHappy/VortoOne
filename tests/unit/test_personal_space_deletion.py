"""被移出的成员，个人空间保留 7 天再删（主人 2026-11-30 定）；这期间不再给这个 id 建。"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from src.utils.state_dir import state_dir
from src.web import app_members
from src.workflow.members import personal_space
from src.workflow.members.personal_space import SpaceUnavailable, space_root
from tests.unit.test_member_agents import OWNER_P, _join, home  # noqa: F401 - pytest fixture


def test_removal_keeps_the_space_seven_days_then_deletes_it(home):
    ana = _join(home)
    root = space_root(home["root"], ana.member_id)
    (state_dir(root) / "note.txt").parent.mkdir(parents=True, exist_ok=True)
    (state_dir(root) / "note.txt").write_text("小王的私人记录", encoding="utf-8")
    app_members.remove_member(home["root"], OWNER_P, ana.member_id)
    assert (state_dir(root) / "note.txt").exists()                    # 还在：保留期内
    with pytest.raises(SpaceUnavailable):
        space_root(home["root"], ana.member_id)                       # 不再给他建
    now = datetime.now(timezone.utc)
    assert personal_space.purge_due(home["root"], now=now + timedelta(days=6, hours=23)) == []
    assert personal_space.purge_due(home["root"], now=now + timedelta(days=7, minutes=1)) == [ana.member_id]
    assert not (state_dir(home["root"]) / "members" / "spaces" / ana.member_id).exists()
    with pytest.raises(SpaceUnavailable):
        space_root(home["root"], ana.member_id)                       # 删完也不重建


def test_the_hourly_sweep_deletes_overdue_spaces(home):
    ana = _join(home)
    space_root(home["root"], ana.member_id)
    app_members.remove_member(home["root"], OWNER_P, ana.member_id)
    pending = state_dir(home["root"]) / "members" / "spaces" / ".pending-deletion.json"
    data = json.loads(pending.read_text(encoding="utf-8"))
    data[ana.member_id] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    pending.write_text(json.dumps(data), encoding="utf-8")
    app_members.finish_due_deletions(home["root"])
    assert not (state_dir(home["root"]) / "members" / "spaces" / ana.member_id).exists()


def test_others_spaces_are_untouched(home):
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    lee_root = space_root(home["root"], lee.member_id)
    space_root(home["root"], ana.member_id)
    app_members.remove_member(home["root"], OWNER_P, ana.member_id)
    personal_space.purge_due(home["root"], now=datetime.now(timezone.utc) + timedelta(days=30))
    assert space_root(home["root"], lee.member_id) == lee_root


def test_purge_does_not_follow_a_symlinked_space(home, tmp_path):
    ana = _join(home)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("不能被删", encoding="utf-8")
    spaces = state_dir(home["root"]) / "members" / "spaces"
    spaces.mkdir(parents=True, exist_ok=True)
    (spaces / ana.member_id).symlink_to(outside)
    personal_space.schedule_deletion(home["root"], ana.member_id)
    assert personal_space.purge(home["root"], ana.member_id) is True
    assert (outside / "keep.txt").exists()


async def test_removal_refuses_the_members_pending_confirmations(home):
    import asyncio
    from src.web import app_member_assistant as assistant

    ana = _join(home)
    assistant.reset()
    waiting = asyncio.create_task(assistant._ask(home["root"], ana.member_id, "记一条记忆", "write"))
    await asyncio.sleep(0)
    assert assistant.approvals(home["root"], ana.member_id)
    assistant.forget(ana.member_id)
    assert await asyncio.wait_for(waiting, 1) is False
    assistant.reset()
