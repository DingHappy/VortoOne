"""授权档位的落盘与接口（trust_setting + /api/trust）——读不到就按最严，上限不可越过。"""

import json

import pytest

from src.agents.trust import ASK, FULL, READS
from src.gateway.trust_setting import get_trust_level, set_trust_level


def test_missing_file_reads_as_strictest(tmp_path):
    assert get_trust_level(str(tmp_path)) == ASK


def test_round_trip(tmp_path):
    assert set_trust_level(str(tmp_path), FULL) == FULL
    assert get_trust_level(str(tmp_path)) == FULL


def test_state_file_is_gitignored(tmp_path):
    set_trust_level(str(tmp_path), READS)
    ignore = (tmp_path / ".vortoone" / ".gitignore").read_text(encoding="utf-8")
    assert "trust.json" in ignore


@pytest.mark.parametrize("payload", ["not json", '"a string"', '{"level": "banana"}', "{}"])
def test_broken_or_unknown_content_falls_back_to_ask(tmp_path, payload):
    state = tmp_path / ".vortoone"
    state.mkdir(parents=True, exist_ok=True)
    (state / "trust.json").write_text(payload, encoding="utf-8")
    assert get_trust_level(str(tmp_path)) == ASK


def test_unknown_level_is_stored_as_ask(tmp_path):
    assert set_trust_level(str(tmp_path), "root-me") == ASK
    stored = json.loads((tmp_path / ".vortoone" / "trust.json").read_text(encoding="utf-8"))
    assert stored == {"level": ASK}


async def test_gate_follows_a_live_level_change(tmp_path):
    """档位改了，正在跑的会话下一次判定就按新档走（gate 接受读取函数）。"""
    from src.agents import trust
    from src.agents.gate import make_confirm_gate

    asked = []

    async def ask(message):
        asked.append(message)
        return True

    gate = make_confirm_gate(ask, can_ask_human=True, capability_profile="local",
                             trust_level=lambda: get_trust_level(str(tmp_path)))

    assert await gate("写文件？", trust.WRITE) is True
    assert len(asked) == 1                    # 默认 ASK：问了

    set_trust_level(str(tmp_path), FULL)
    assert await gate("再写一次？", trust.WRITE) is True
    assert len(asked) == 1                    # 改成完全信任后不再问，且没有重建会话




# 主人的授权档位现在只经新版 Desktop 的「我的助理什么时候先问我」改（web/app_assistant_trust.py）；
# 旧 Desktop 的 /api/trust 已随 v0.2 删除（ADR-015 W2）。上限仍按会话的能力档案算。
def _owner():
    from src.agents.principal import OWNER, Principal
    return Principal(OWNER, "owner", "")


def test_owner_outside_a_desktop_project_is_capped_at_reads(tmp_path, monkeypatch):
    from src.web import app_assistant_trust
    monkeypatch.delenv("VORTOONE_DESKTOP_SIDECAR", raising=False)
    body = app_assistant_trust.status(str(tmp_path), _owner())
    assert body["level"] == ASK and body["ceiling"] == READS and body["levels"] == [ASK, READS]
    with pytest.raises(ValueError):
        app_assistant_trust.change(str(tmp_path), _owner(), FULL)


def test_desktop_project_session_honours_full(tmp_path, monkeypatch):
    from src.web import app_assistant_trust
    monkeypatch.setenv("VORTOONE_DESKTOP_SIDECAR", "1")
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "project")
    body = app_assistant_trust.change(str(tmp_path), _owner(), FULL)
    assert body["ceiling"] == FULL and body["effective"] == FULL and body["level"] == FULL


def test_desktop_general_session_stays_capped_at_reads(tmp_path, monkeypatch):
    from src.web import app_assistant_trust
    monkeypatch.setenv("VORTOONE_DESKTOP_SIDECAR", "1")
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    assert app_assistant_trust.status(str(tmp_path), _owner())["ceiling"] == READS
    with pytest.raises(ValueError):
        app_assistant_trust.change(str(tmp_path), _owner(), FULL)
