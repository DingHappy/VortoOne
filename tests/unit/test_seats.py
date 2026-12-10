"""席位与排班（ADR-038 第 5 节第 9–11 条）：交给角色时按额度挑一个席位。"""
import asyncio
import json
import time

from src.agents.principal import OWNER, Principal
from src.utils.state_dir import state_dir
from src.web import app_seats, app_views
from src.workflow.members.team_cards import default_card
from src.workflow.staff.agent_lifecycle import create_harness_specialist
from tests.unit.test_channel_agents_answer import (  # noqa: F401 - pytest fixtures
    _client,
    _say,
    _until,
    home,
    team,
)
from tests.unit.test_specs import _call

HOUR = 3600


def _seat(team, handle, role, harness="claude-code", cross=False):
    team.owner.headers.update({"Origin": "http://testserver"})
    if harness:
        owner = Principal(OWNER, app_views.owner_id(team.root))
        create_harness_specialist(team.root, owner, harness_id=harness, name=handle, handle=handle, instructions="x")
    agent_id = app_views.member_agent_id(team.root, handle)
    card = {**default_card(role), "crossVendor": cross}
    assert team.owner.put(f"{team.base}/team-cards/agent/{agent_id}", json={"card": card}).status_code == 200
    if harness:
        assert team.owner.post(f"{team.channel}/members", json={"agentId": agent_id}).status_code == 204
    return agent_id


def _quotas(team, **engines):
    """engines：引擎 → (还剩百分比, 几小时后刷新)。"""
    now = time.time()
    store = {engine: {"windows": [{"remainingPercent": left, "resetsAt": now + hours * HOUR, "label": "5h"}]}
             for engine, (left, hours) in engines.items()}
    path = state_dir(team.root) / "harness_quotas.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store), encoding="utf-8")


def _rows(team):
    from src.web import app_channels
    from src.web.app_team_tools import _roster
    owner = Principal(OWNER, app_views.owner_id(team.root), team.root)
    return _roster(team.root, app_channels.channels(team.root), owner, team.channel_id)


def test_the_seat_whose_quota_refreshes_first_is_used_and_spent_seats_are_skipped(team):
    _seat(team, "dev-claude", "dev", "claude-code")
    _seat(team, "dev-gemini", "dev", "gemini-cli")
    _seat(team, "helper", "dev", harness=None)                 # 原生 agent：按量付费，排在订阅后面
    pick = lambda: app_seats.pick(team.root, team.channel_id, "dev", _rows(team), initiator=None)  # noqa: E731
    _quotas(team, **{"claude-code": (60, 5), "gemini-cli": (20, 1)})
    assert pick() == (["dev-gemini"], [])                       # 先用快作废的
    _quotas(team, **{"claude-code": (60, 5), "gemini-cli": (0, 1)})
    handles, notes = pick()
    assert handles == ["dev-claude"] and "dev-gemini" in notes[0] and "额度用完" in notes[0]
    _quotas(team, **{"claude-code": (0, 5), "gemini-cli": (0, 1)})
    assert pick()[0] == ["helper"]                              # 订阅都用完了才轮到按量付费
    assert "＠dev-claude" in app_seats.note_text(pick()[1])     # 说明里提到的席位不会被 @ 起来


def test_cross_vendor_cards_skip_seats_from_the_same_vendor_as_the_delivery(team):
    _seat(team, "dev-claude", "dev", "claude-code")
    _seat(team, "qa-claude", "qa", "claude-code", cross=True)
    _seat(team, "qa-gemini", "qa", "gemini-cli", cross=True)
    _quotas(team, **{"claude-code": (90, 1), "gemini-cli": (10, 6)})
    handles, notes = app_seats.pick(team.root, team.channel_id, "qa", _rows(team), initiator=None,
                                    exclude=("dev-claude",), after="dev-claude")
    assert handles == ["qa-gemini"] and "换一家" in notes[0]
    handles, notes = app_seats.pick(team.root, team.channel_id, "qa", _rows(team), initiator=None,
                                    exclude=("qa-gemini",), after="dev-claude")
    assert handles == [] and "没有能用的" in notes[-1]


def test_a_member_started_thing_skips_the_owners_personal_subscriptions(team):
    _seat(team, "dev-claude", "dev", "claude-code")
    _seat(team, "helper", "dev", harness=None)
    handles, notes = app_seats.pick(team.root, team.channel_id, "dev", _rows(team), initiator=team.member.member_id)
    assert handles == ["helper"] and "所有者本人的订阅" in notes[0]


async def test_handing_off_to_a_role_calls_one_seat_not_all_of_them(team, monkeypatch):
    _seat(team, "builder", "dev", "claude-code")
    _seat(team, "qa-claude", "qa", "claude-code")
    _seat(team, "qa-gemini", "qa", "gemini-cli")
    _quotas(team, **{"claude-code": (50, 4), "gemini-cli": (50, 2)})
    calls = []

    async def harness(harness_id, prompt, *, team_mcp=None, **kwargs):
        calls.append(harness_id)
        if len(calls) == 1:
            server = json.load(open(team_mcp[0], encoding="utf-8"))["mcpServers"]["vortoone_team"]
            handed = await _call(server, "hand_off", {"to": "qa", "summary": "做完了"})
            assert handed["isError"] is False and "已叫 @qa-gemini" in handed["content"][0]["text"], handed
        return {"ok": True, "text": "好", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)
    async with _client(team) as owner:
        await _say(owner, team, "@builder 开始")
        await _until(lambda: len(calls) >= 2 or None)
        await asyncio.sleep(0.5)
    assert calls == ["claude-code", "gemini-cli"]
