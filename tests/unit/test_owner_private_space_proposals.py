"""ADR-039 第 3 步：拆开团队背景提议（docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 6 节第 3 步）。

所有者私聊里让 agent 提的随导出交给旧所有者；频道里来的、成员发起的留在家里；说不清的不带也不猜。
"""
import json
import tarfile
from contextlib import contextmanager

import pytest

from src.memory.assistant_profile import load_home_context
from src.utils.state_dir import state_dir
from src.workflow import owner_private_space as space
from src.workflow.members.context_proposals import ContextProposals
from src.workflow.owner_private_space import PrivateSpaceError, export_owner_space, owner_context_proposals

MEMBER_ID = "m_0123456789ab"


@pytest.fixture(autouse=True)
def _no_maintenance_lock(monkeypatch):
    @contextmanager
    def unlocked(root, *, require_stopped=False):
        assert require_stopped is True
        yield
    monkeypatch.setattr(space, "home_maintenance", unlocked)


def _proposals(root):
    store = ContextProposals(str(root))
    store.propose(by="staff-1", initiator=None, task="task-1", title="所有者私聊里提的", why="私聊里说的理由",
                  after="所有者私聊里提的背景", tainted=False)
    store.propose(by="staff-1", initiator=MEMBER_ID, task="task-2", title="成员发起的", why="",
                  after="成员发起的背景", tainted=False)
    store.propose(by="", initiator=None, task="m1", title="频道里来的", why="", after="频道里来的背景",
                  tainted=True, source={"channelId": "ch_" + "a" * 32, "threadId": "t", "messageId": "m1"},
                  base=load_home_context(str(root)))


def test_only_the_proposals_from_the_owners_private_conversation_leave(tmp_path):
    _proposals(tmp_path)
    result = export_owner_space(str(tmp_path), str(tmp_path / "out.tar.gz"))
    with tarfile.open(tmp_path / "out.tar.gz") as archive:
        exported = json.loads(archive.extractfile("context-proposals.json").read())["proposals"]
        everything = b"".join(archive.extractfile(name).read() for name in archive.getnames())
    assert [item["title"] for item in exported] == ["所有者私聊里提的"]
    assert exported[0]["why"] == "私聊里说的理由"
    for other in ("成员发起的背景", "频道里来的背景"):
        assert other.encode() not in everything
    assert result["context_proposals"] == 1 and result["not_included"]["context_proposals_unsure"] == []


def test_proposals_nobody_can_place_are_held_back(tmp_path):
    _proposals(tmp_path)
    path = state_dir(str(tmp_path)) / "members" / "context_proposals.json"
    state = json.loads(path.read_text())
    state["proposals"].append({**state["proposals"][1], "id": "prop-broken", "initiator": {"kind": "member"}})
    path.write_text(json.dumps(state))
    found = owner_context_proposals(state_dir(str(tmp_path)))
    assert found["unsure"] == ["members/context_proposals.json#prop-broken"]
    assert len(found["records"]) == 1 and found["stays"] == 2

    path.write_text("{broken")
    found = owner_context_proposals(state_dir(str(tmp_path)))
    assert found == {"records": [], "stays": 0, "unsure": ["members/context_proposals.json"]}


def test_a_linked_proposal_file_stops_the_export(tmp_path):
    _proposals(tmp_path / "elsewhere")
    members = state_dir(str(tmp_path)) / "members"
    members.mkdir(parents=True)
    (members / "context_proposals.json").symlink_to(
        state_dir(str(tmp_path / "elsewhere")) / "members" / "context_proposals.json")
    with pytest.raises(PrivateSpaceError, match="链接"):
        export_owner_space(str(tmp_path), str(tmp_path / "out.tar.gz"))
    assert not (tmp_path / "out.tar.gz").exists()


def test_clearing_removes_only_the_proposals_from_the_owners_private_conversation(tmp_path):
    _proposals(tmp_path)
    result = space.clear_owner_space(str(tmp_path))
    assert result["rows"]["context_proposals"] == 1
    left = [item["title"] for item in ContextProposals(str(tmp_path)).list()]           # 照常读得出来
    assert sorted(left) == ["成员发起的", "频道里来的"]
