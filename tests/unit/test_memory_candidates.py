"""助理提的记忆候选在新版 Desktop（0.3.x）上确认：每人看自己那一份（旧 v0.2 的 /api/assistant/memory-proposals 已删）。"""
from pathlib import Path

from src.memory import assistant_profile as profile
from src.workflow.members.personal_space import space_root
from tests.unit.test_assistant_profile import _remember
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture


def _url(home):
    return f"{home['base']}/me/memory-candidates"


def test_owner_reviews_candidates_and_bad_input_is_refused(home):
    owner, root = home["owner"], home["root"]
    [pid] = profile.propose_memories(root, ["常用 Telegram"], source="im", tainted=True)
    [item] = owner.get(_url(home)).json()["candidates"]
    assert item["id"] == pid and item["text"] == "常用 Telegram" and item["fromOutside"] is True
    assert owner.post(f"{_url(home)}/{pid}", json={"approve": "yes"}).status_code == 422
    assert owner.post(f"{_url(home)}/{pid}", json={"approve": False, "replace": ["x"]}).status_code == 400
    assert owner.post(f"{_url(home)}/{pid}", json={"approve": False}).json()["candidates"] == []
    assert owner.post(f"{_url(home)}/{pid}", json={"approve": True}).status_code == 409   # 已经处理过
    assert profile.list_memories(root) == []


def test_approving_can_replace_only_related_old_memories(home):
    owner, root = home["owner"], home["root"]
    [old_home] = _remember(Path(root), "住在北京朝阳")
    [unrelated] = _remember(Path(root), "喜欢喝绿茶")
    [pid] = profile.propose_memories(root, ["搬到杭州了"], source="assistant", tainted=False)
    [item] = owner.get(_url(home)).json()["candidates"]
    assert [r["id"] for r in item["related"]] == [old_home]
    done = owner.post(f"{_url(home)}/{pid}", json={"approve": True, "replace": [old_home, unrelated]}).json()
    assert done["replaced"] == [old_home]                                 # 不相关的那条不能借机删掉
    assert {m["content"] for m in profile.list_memories(root)} == {"喜欢喝绿茶", "搬到杭州了"}


def test_a_member_sees_and_decides_only_their_own_assistants_candidates(home):
    owner, root = home["owner"], home["root"]
    ana = _join(home)
    mine = str(space_root(root, ana.member_id))
    [theirs] = profile.propose_memories(root, ["主人住在宁波"], source="assistant", tainted=False)
    [own] = profile.propose_memories(mine, ["小王周三不开会"], source="assistant", tainted=False)
    assert [c["id"] for c in ana.get(_url(home)).json()["candidates"]] == [own]
    assert [c["id"] for c in owner.get(_url(home)).json()["candidates"]] == [theirs]
    assert ana.post(f"{_url(home)}/{theirs}", json={"approve": True}).status_code == 409   # 不在他那一份里
    assert ana.post(f"{_url(home)}/{own}", json={"approve": True}).status_code == 200
    assert [m["content"] for m in profile.list_memories(mine)] == ["小王周三不开会"]
    assert profile.list_memories(root) == []                              # 所有者的记忆不受影响
