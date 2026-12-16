"""读过的成员登记与账号文件不再重复解析（ADR-037 第 2 步第 2 项）：快了，但读到的永远是文件现在的内容。"""
import json
import os

import pytest

from src.agents.principal import MEMBER, OWNER, Principal
from src.utils import parsed_cache
from src.workflow.members import accounts as accounts_module
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.registry import Damaged, MemberRegistry


@pytest.fixture(autouse=True)
def _fresh_cache():
    parsed_cache.clear()
    yield
    parsed_cache.clear()


def _same_stamp_rewrite(path, text):
    """原地改写、大小不变、时间戳也改回去：按时间戳判断的缓存会读到旧的。"""
    before = path.stat()
    assert len(text.encode()) == before.st_size
    with open(path, "r+b") as handle:
        handle.write(text.encode())
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


# ── 缓存本身 ─────────────────────────────────────────────────────────────────

def test_unchanged_content_is_parsed_once_and_every_caller_gets_its_own_copy(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"items": [1, 2]}')
    calls = []

    def parse(raw):
        calls.append(raw)
        return json.loads(raw)

    first = parsed_cache.load(path, parse)
    first["items"].append(3)
    second = parsed_cache.load(path, parse)
    assert second == {"items": [1, 2]} and len(calls) == 1
    second["items"].clear()
    assert parsed_cache.load(path, parse) == {"items": [1, 2]}


def test_a_change_that_keeps_size_and_timestamp_is_still_seen(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"who": "ana"}')
    assert parsed_cache.load(path, json.loads) == {"who": "ana"}
    _same_stamp_rewrite(path, '{"who": "bob"}')
    assert parsed_cache.load(path, json.loads) == {"who": "bob"}


def test_a_failed_parse_is_never_cached(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"ok": 1}')
    parsed_cache.load(path, json.loads)
    path.write_text("{broken")
    for _ in range(2):
        with pytest.raises(ValueError):
            parsed_cache.load(path, json.loads)
    path.write_text('{"ok": 1}')
    assert parsed_cache.load(path, json.loads) == {"ok": 1}


# ── 成员登记 ─────────────────────────────────────────────────────────────────

@pytest.fixture
def team(tmp_path):
    registry = MemberRegistry(str(tmp_path))
    owner = Principal(OWNER, "owner", str(tmp_path))
    group = registry.create_group(owner, "工程", items=("chat.create_channel",))
    _invitation, token = registry.invite(owner, groups=[group])
    member = registry.accept_invitation(token, "小王", email="ana@example.test", account="a_ana0000001")
    return registry, owner, group, member


def test_the_registry_never_serves_a_cached_copy_of_a_file_that_went_bad(team):
    registry, _owner, _group, member = team
    assert registry.standing(member)["groups"]
    path = registry.directory / "space.json"
    path.write_text(path.read_text().replace('"version": 1', '"version": 9', 1))
    for _ in range(2):
        with pytest.raises(Damaged):
            registry.snapshot()


def test_the_registry_sees_a_group_removed_by_another_writer_at_once(team):
    registry, _owner, group, member = team
    assert registry.standing(member)["groups"] == [group]
    path = registry.directory / "space.json"
    state = json.loads(path.read_text())
    state["members"][member]["groups"] = []
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    assert registry.standing(member)["groups"] == []


def test_a_snapshot_changed_by_its_caller_changes_nothing_for_the_next_reader(team):
    registry, _owner, group, member = team
    taken = registry.snapshot()
    taken["members"][member]["groups"].append("admins")
    taken["members"].clear()
    assert registry.standing(member)["groups"] == [group]


def test_a_changed_registry_is_still_validated(team):
    registry, _owner, _group, member = team
    registry.snapshot()
    path = registry.directory / "space.json"
    state = json.loads(path.read_text())
    state["order"] = state["order"][:-1]            # 顺序表和身份组对不上：校验必须拦下
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    with pytest.raises(Damaged):
        registry.standing(member)


# ── 账号会话 ─────────────────────────────────────────────────────────────────

def test_a_session_ended_by_another_writer_stops_working_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts_module, "_SCRYPT", {"n": 2 ** 4, "r": 8, "p": 1})
    accounts = MemberAccounts(str(tmp_path))
    accounts.create_sealed("ana@example.test", "小王", MemberAccounts.seal("password-123"),
                           account_id="a_ana0000001", member_id=Principal(MEMBER, "m1").id)
    token = accounts.open_session("a_ana0000001")
    assert accounts.session(token)["id"] == "a_ana0000001"
    path = accounts.directory / "accounts.json"
    state = json.loads(path.read_text())
    state["sessions"].clear()
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")   # 另一个进程注销了全部会话
    assert accounts.session(token) is None
