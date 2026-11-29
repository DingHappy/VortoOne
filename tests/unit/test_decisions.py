"""决策模型（ADR-032 第 4、5 步）：默认关；打开也只影子运行，不改变任何推送；失败一律回到规则。"""
import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from src.llm import decisions as D
from src.scheduling import decision_shadow, task_notices


def _task(status="done"):
    return SimpleNamespace(id="task-1", status=status, prompt="整理会议纪要", kind="delegation",
                           collaboration={"round": 1, "dispatch": {"source": "staff", "member": "s1",
                                                                   "delivery": "notify"}})


@pytest.fixture
def decide_role(monkeypatch):
    monkeypatch.setenv("VORTOONE_PROVIDER_OPENAI_BASE", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("VORTOONE_PROVIDER_OPENAI_KEY", "test-key")
    monkeypatch.setenv("VORTOONE_MODEL_ROLES", "decide=openai:gpt-6-luna")


def test_off_unless_shadow_and_a_decide_role(monkeypatch, decide_role):
    monkeypatch.delenv("VORTOONE_DECISIONS_MODE", raising=False)
    assert D.mode() == D.OFF and D.configured_client() is None
    monkeypatch.setenv("VORTOONE_DECISIONS_MODE", "on")            # 只认 shadow，别的值一律关
    assert D.configured_client() is None
    monkeypatch.setenv("VORTOONE_DECISIONS_MODE", "shadow")
    client = D.configured_client()
    assert client is not None and client.model == "gpt-6-luna" and client.base_url == "http://127.0.0.1:9/v1"
    monkeypatch.setenv("VORTOONE_MODEL_ROLES", "")
    assert D.configured_client() is None                             # 没登记角色：不改用默认付费模型


def test_answers_are_matched_by_name_and_validated():
    level = D.Choice("level", "x", ("immediate", "digest", "record"))
    asking = D.Predicate("asks", "y")
    parsed = D.parse_answers({"answers": [
        {"type": "choice", "name": "level", "choice": "digest", "confidence": 0.7,
         "probabilities": [{"value": "digest", "probability": 0.7}, {"value": "immediate", "probability": 0.3}]},
        {"type": "predicate", "name": "asks", "probability": 0.2}]}, [level, asking])
    assert parsed["level"].choice == "digest" and parsed["level"].probability == 0.7
    assert parsed["asks"].probability == 0.2
    for bad in ({"type": "choice", "name": "level", "choice": "shout"},          # 不在选项里
                {"type": "refusal", "name": "level"},                           # 拒答
                {"type": "predicate", "name": "level", "probability": 0.5}):    # 类型对不上
        assert D.parse_answers({"answers": [bad]}, [level])["level"] is None
    assert D.parse_answers({"answers": [{"type": "predicate", "name": "asks", "probability": 1.5}]},
                           [asking])["asks"] is None
    assert D.parse_answers("garbage", [level]) == {"level": None}


async def test_one_request_against_a_real_http_endpoint(monkeypatch):
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)       # 本机测试服务：不经过开发机上配的代理
    seen = {}

    async def handler(request):
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = await request.json()
        return web.json_response({"answers": [{"type": "choice", "name": "level", "choice": "record"}],
                                  "usage": {"input_tokens": 42, "input_tokens_details": {"cached_tokens": 2}}})
    app = web.Application()
    app.router.add_post("/v1/decisions", handler)
    recorded = []
    monkeypatch.setattr("src.llm.usage_ledger.record", lambda *a, **k: recorded.append((a, k)))
    async with TestServer(app) as server:
        client = D.DecisionsClient(str(server.make_url("/v1")), "test-key", "gpt-6-luna")
        answers = await client.decide("一条通知", [D.Choice("level", "x", ("immediate", "record"))])
    assert answers["level"].choice == "record"
    assert seen["auth"] == "Bearer test-key" and seen["body"]["model"] == "gpt-6-luna"
    assert seen["body"]["questions"][0] == {"type": "choice", "name": "level", "instructions": "x",
                                            "choices": [{"value": "immediate"}, {"value": "record"}]}
    assert recorded and recorded[0][0][0] == 42 and recorded[0][1]["source"] == "decisions"


async def test_failures_fall_back_to_none(monkeypatch):
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    client = D.DecisionsClient("http://127.0.0.1:9/v1", "k", "m", timeout=0.2)    # 没有服务在听
    question = [D.Choice("level", "x", ("a", "b"))]
    assert await client.decide("一条", question) is None
    calls = []

    async def post(_body):
        calls.append(1)
        return {"answers": []}
    monkeypatch.setattr(client, "_post", post)
    assert await client.decide("长" * (D.MAX_INPUT_CHARS + 1), question) is None and calls == []   # 超长不截断，直接不问
    assert await client.decide("一条", []) is None


async def test_shadow_records_but_never_asks_about_floor_items(tmp_path, monkeypatch, decide_role):
    monkeypatch.setenv("VORTOONE_DECISIONS_MODE", "shadow")
    asked = []

    async def fake_decide(self, text, questions):
        asked.append(text)
        return {"level": D.Answer("level", choice="digest", probability=0.8)}
    monkeypatch.setattr(D.DecisionsClient, "decide", fake_decide)
    for status in ("blocked", "failed", "interrupted"):
        assert await decision_shadow.shadow_notice(str(tmp_path), _task(status), "要你批准") is None
    assert asked == []
    entry = await decision_shadow.shadow_notice(str(tmp_path), _task("done"), "后台子任务交回了汇报")
    assert entry["rule"] == "immediate" and entry["answer"] == {"level": {"choice": "digest", "probability": 0.8}}
    assert asked == ["后台子任务交回了汇报"]
    monkeypatch.setenv("VORTOONE_DECISIONS_DAILY", "1")
    assert await decision_shadow.shadow_notice(str(tmp_path), _task("done"), "又一条") is None   # 到了每日上限
    lines = (tmp_path / ".vortoone" / "logs" / "decision_shadow.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["point"] == "notice_level"


async def test_the_owner_push_is_unchanged_whatever_the_model_does(tmp_path, monkeypatch, decide_role):
    sent = []

    async def notify(text):
        sent.append(text)

    async def broken(self, text, questions):
        raise RuntimeError("决策模型坏了")
    monkeypatch.setattr(D.DecisionsClient, "decide", broken)
    for mode in ("", "shadow"):
        monkeypatch.setenv("VORTOONE_DECISIONS_MODE", mode)
        task = _task("done")
        task.id = f"task-{mode or 'off'}"
        assert task_notices.notify_transition(str(tmp_path), task, notify=notify) is True
        for _ in range(5):
            await asyncio.sleep(0)
    assert len(sent) == 2 and all("交回了汇报" in text for text in sent)


def test_the_key_saved_in_vortoone_is_used_when_no_role_is_set(monkeypatch, tmp_path):
    monkeypatch.delenv("VORTOONE_MODEL_ROLES", raising=False)
    previous = D._saved_key_source
    try:
        D.set_saved_key_source(lambda root: "sk-saved-in-vortoone" if root == str(tmp_path) else None)
        monkeypatch.setenv("VORTOONE_DECISIONS_MODE", "")
        assert D.configured_client(str(tmp_path)) is None                 # 模式关着：存了也不用
        monkeypatch.setenv("VORTOONE_DECISIONS_MODE", "shadow")
        client = D.configured_client(str(tmp_path))
        assert (client.base_url, client.model, client.api_key) == (D.OPENAI_BASE, "gpt-6-luna", "sk-saved-in-vortoone")
        assert D.configured_client(str(tmp_path / "other")) is None        # 别的家没存
        assert D.configured_client() is None                               # 不知道是哪个家
    finally:
        D.set_saved_key_source(previous)


def test_a_decide_role_takes_precedence_over_the_saved_key(monkeypatch, tmp_path, decide_role):
    monkeypatch.setenv("VORTOONE_DECISIONS_MODE", "shadow")
    previous = D._saved_key_source
    try:
        D.set_saved_key_source(lambda root: "sk-saved")
        assert D.configured_client(str(tmp_path)).base_url == "http://127.0.0.1:9/v1"
    finally:
        D.set_saved_key_source(previous)


def test_saving_the_key_through_vortoone_reaches_the_decision_model(monkeypatch, tmp_path):
    import tests.unit.test_member_agents as fixtures
    from fastapi.testclient import TestClient
    from src.web.server import app

    monkeypatch.chdir(tmp_path)                       # 存到这次测试自己的家，不碰仓库里的 .vortoone
    monkeypatch.delenv("VORTOONE_MODEL_ROLES", raising=False)
    monkeypatch.setenv("VORTOONE_DECISIONS_MODE", "shadow")
    monkeypatch.setenv("VORTOONE_API_TOKEN", fixtures.TOKEN)
    owner = TestClient(app, headers={"Authorization": f"Bearer {fixtures.TOKEN}", **fixtures.ORIGIN})
    org = owner.get("/api/app/me").json()["organizations"][0]["id"]
    import os
    assert D.configured_client(os.getcwd()) is None
    saved = owner.put(f"/api/app/organizations/{org}/credentials/decisions-backup", json={"apiKey": "sk-test-decisions"})
    assert saved.status_code == 200, saved.text
    client = D.configured_client(os.getcwd())
    assert client is not None and client.api_key == "sk-test-decisions" and client.model == "gpt-6-luna"
