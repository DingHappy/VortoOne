"""额度用完换席位接着做、没有席位才挂起（ADR-038 第 5 步第三部分）。"""
import asyncio
import re
import time
from pathlib import Path
from types import SimpleNamespace

from src.agents import checkpoints
from src.agents.principal import OWNER, Principal
from src.memory import team_memory
from src.utils.state_dir import state_dir
from src.web import app_channels, app_seat_handover, app_views
from src.workflow.members.registry import MemberRegistry
from src.workflow.members.seat_waits import SeatWaits
from src.workflow.members.spec_cards import SpecCards
from src.workflow.specs import render
from tests.unit.test_channel_agents_answer import (  # noqa: F401 - pytest fixtures
    _client,
    _say,
    _until,
    home,
    team,
)
from tests.unit.test_delivery_cards import _developer, git, project  # noqa: F401 - pytest fixture
from tests.unit.test_seats import _quotas, _seat


def _thread(team, root_id):
    rows = team.owner.get(f"{team.channel}/messages", params={"threadId": root_id}).json()["messages"]
    return [row["body"] for row in rows]


def _waits(team):
    return SeatWaits(MemberRegistry(team.root).directory)


def _recovered(team):
    """额度恢复：清掉本机额度台账里的限流记录。"""
    (state_dir(team.root) / "harness_quotas.json").write_text("{}", encoding="utf-8")


async def test_another_seat_of_the_same_role_takes_over_when_quota_runs_out(team, monkeypatch):
    _seat(team, "dev-claude", "dev", "claude-code")
    _seat(team, "dev-gemini", "dev", "gemini-cli")
    _quotas(team, **{"claude-code": (50, 1), "gemini-cli": (50, 5)})
    fact = team_memory.share(team.root, "refund", "旧规则仅写草稿", "owner")
    calls = []
    prompts = []

    async def harness(harness_id, prompt, **kwargs):
        calls.append(harness_id)
        prompts.append(prompt)
        if harness_id == "claude-code":
            team_memory.edit(team.root, fact["id"], "新规则先核对原支付路径", "owner")
            return {"ok": False, "rateLimited": True, "error": "usage limit reached", "harnessId": harness_id}
        return {"ok": True, "text": "接手做完了", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)
    async with _client(team) as owner:
        posted = await _say(owner, team, "@dev-claude 开始")
        await _until(lambda: any("接手做完了" in body for body in _thread(team, posted["id"])) or None)
        await asyncio.sleep(0.3)
    bodies = _thread(team, posted["id"])
    assert calls == ["claude-code", "gemini-cli"]
    assert "旧规则仅写草稿" in prompts[0]
    assert "新规则先核对原支付路径" in prompts[1] and "旧规则仅写草稿" not in prompts[1]
    assert any("dev-claude 的额度用完了，dev-gemini 接手接着做" in body for body in bodies), bodies
    assert not any("没能完成" in body for body in bodies)
    assert _waits(team).next_at() is None


async def test_a_new_seat_does_not_silently_rebind_to_a_replaced_spec(team, monkeypatch):
    _seat(team, "dev-claude", "dev", "claude-code")
    _seat(team, "dev-gemini", "dev", "gemini-cli")
    _quotas(team, **{"claude-code": (50, 1), "gemini-cli": (50, 5)})
    channels = app_channels.channels(team.root)
    specs = SpecCards(channels.registry.directory)
    owner = Principal(OWNER, app_views.owner_id(team.root))

    def approve(version, criterion, thread=None):
        card = specs.submit(channel="source", thread="source", staff="pm", agent=team.agent, page="page",
                            slug="refund", title="退款", version=version, acceptance=[criterion],
                            body=render(goal="交付退款", scenarios="退款", acceptance=[criterion]))
        specs.decide(card["id"], state="approved", person=owner.id, target=team.channel_id)
        message = channels.post(owner, team.channel_id, "已批准退款规格", thread=thread,
                                card="spec:handoff:" + card["id"])
        topic = thread or message["id"]
        specs.handed_off(card["id"], topic)
        return topic

    topic = approve(1, "核对原支付路径")
    called = []

    async def harness(harness_id, prompt, **_kwargs):
        called.append(harness_id)
        assert "核对原支付路径" in prompt
        approve(2, "新增余额退款", topic)
        return {"ok": False, "rateLimited": True, "error": "usage limit reached", "harnessId": harness_id}

    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)
    async with _client(team) as browser:
        await _say(browser, team, "@dev-claude 开始", threadId=topic)
        await _until(lambda: any("无法按原授权和绑定版本接手" in body for body in _thread(team, topic)))
    assert called == ["claude-code"] and _waits(team).next_at() is None


async def test_with_no_other_seat_it_waits_then_the_same_seat_carries_on(team, monkeypatch):
    _seat(team, "dev-claude", "dev", "claude-code")
    calls = []

    async def harness(harness_id, prompt, **kwargs):
        calls.append(harness_id)
        if len(calls) == 1:
            return {"ok": False, "rateLimited": True, "error": "rate limit", "harnessId": harness_id}
        return {"ok": True, "text": "接着做完了", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)
    async with _client(team) as owner:
        posted = await _say(owner, team, "@dev-claude 开始")
        await _until(lambda: any("在等额度" in body for body in _thread(team, posted["id"])) or None)
        waiting = next(body for body in _thread(team, posted["id"]) if "在等额度" in body)
        assert "「开发」角色眼下没有别的可用席位" in waiting and "分钟后接着做" in waiting
        assert _waits(team).next_at() is not None
        app_seat_handover.wake(team.root)                       # 还没到点：不动
        assert len(calls) == 1
        _recovered(team)
        app_seat_handover.wake(team.root, now=time.time() + 4000)
        await _until(lambda: any("接着做完了" in body for body in _thread(team, posted["id"])) or None)
    bodies = _thread(team, posted["id"])
    assert calls == ["claude-code", "claude-code"]
    assert any("额度恢复了，dev-claude 接着做" in body for body in bodies)
    assert not any("没能完成" in body for body in bodies)
    assert _waits(team).next_at() is None


async def test_waiting_stops_after_24_hours(team, monkeypatch):
    _seat(team, "dev-claude", "dev", "claude-code")

    async def harness(harness_id, prompt, **kwargs):
        return {"ok": False, "rateLimited": True, "error": "rate limit", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)
    async with _client(team) as owner:
        posted = await _say(owner, team, "@dev-claude 开始")
        await _until(lambda: any("在等额度" in body for body in _thread(team, posted["id"])) or None)
        _quotas(team, **{"claude-code": (0, 30)})              # 额度窗口 30 小时后才刷新
        app_seat_handover.wake(team.root, now=time.time() + 25 * 3600)
        await asyncio.sleep(0.2)
    bodies = _thread(team, posted["id"])
    assert any("等了 24 小时" in body for body in bodies), bodies
    assert _waits(team).next_at() is None
    app_seat_handover.catch_up(team.root)                      # 重启补漏：处理过的不再处理
    assert sum("等了 24 小时" in body for body in _thread(team, posted["id"])) == 1


async def test_a_code_writing_agent_carries_on_from_its_checkpoint(team, project, monkeypatch):
    team.owner.headers.update({"Origin": "http://testserver"})
    _developer(team, "coder")
    prompts = []

    async def developer(engine, model, prompt, *, workdir, **kwargs):
        path = Path(workdir)
        prompts.append(prompt)
        text = path.joinpath("app.txt").read_text()
        if len(prompts) == 1:
            path.joinpath("app.txt").write_text(text + "partial\n")
            return SimpleNamespace(text="", networked=False, error="Claude Code 的订阅额度用完了", rate_limited=True)
        path.joinpath("app.txt").write_text(text + "done\n")
        return SimpleNamespace(text="做完了", networked=False, error="", rate_limited=False)
    monkeypatch.setattr("src.agents.team_engines.run_developer", developer)
    monkeypatch.setattr("src.agents.team_delivery._verify_command", lambda repo_root, files: ["pytest", "-q"])
    monkeypatch.setattr("src.agents.team_delivery._verify", lambda repo_root, path, cmd, run_tests=None:
                        {"ok": True, "cmd": "pytest -q", "output": "1 passed"})

    async with _client(team) as owner:
        posted = await _say(owner, team, "@coder 在 app.txt 末尾加两行")
        await _until(lambda: any("在等额度" in body for body in _thread(team, posted["id"])) or None)
        spot = checkpoints.work_key(team.channel_id, "Example", posted["id"])
        assert "+partial" in checkpoints.load(team.root, spot)
        newer = checkpoints.work_key(team.channel_id, "Example", posted["id"], spec="other-handoff")
        assert not checkpoints.load(team.root, newer)
        _recovered(team)
        app_seat_handover.wake(team.root, now=time.time() + 4000)
        await _until(lambda: any("【交付】" in body for body in _thread(team, posted["id"])) or None)
    assert "做到一半的改动" in prompts[1]
    delivered = next(body for body in _thread(team, posted["id"]) if "【交付】" in body)
    branch = re.search(r"vorto/team-[A-Za-z0-9-]+", delivered).group(0)
    assert git(project, "show", f"{branch}:app.txt") == "original\npartial\ndone"
    assert checkpoints.load(team.root, spot) == ""                # 交付了就清掉
