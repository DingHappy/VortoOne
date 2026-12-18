"""手机 App 对话（ADR-012 阶段 A）：网关核对签名后经本机专用接口转给常驻助理跑回合；
回合中途的确认变待批准卡，App 签名批准后继续。"""

import asyncio

import pytest
from fastapi.testclient import TestClient

from src.gateway import app_turns as turns_module
from src.gateway.app_turns import AppRequestNeedsReview, AppTurnError, AppTurns

# —— 回合与待批准卡 ——


class FakeAgent:
    """run_turn 时按脚本：可选地请求一次确认，再回复。"""

    def __init__(self, confirm, ask: str | None, kind="own_data"):
        self.confirm, self.ask, self.history, self.kind = confirm, ask, [], kind

    async def run_turn(self, text, mode="plan", **_kwargs):
        if self.ask is not None:
            ok = await self.confirm(self.ask, self.kind)
            return "已记下" if ok else "没有记"
        return f"收到：{text}"


@pytest.fixture
def shared_chat(monkeypatch):
    """把主要聊天宿主换成直接跑：拿空历史跑 run，返回回复。"""
    seen = []

    async def run_external_turn(root, *, source, user_text, rid, run, activities=None, agent=None):
        seen.append((source, user_text))
        _history, reply = await run([])
        return reply

    import src.gateway.main_conversation as main_conversation
    monkeypatch.setattr(main_conversation, "run_external_turn", run_external_turn)
    return seen


def _turns(tmp_path, ask=None, ask_kind="own_data", **kwargs):
    agents = []

    def build(confirm):
        agents.append(FakeAgent(confirm, ask, ask_kind))
        return agents[-1]
    return AppTurns(str(tmp_path), build, **kwargs), agents


async def _settle(turn, states=("done", "failed", "busy", "waiting")):
    for _ in range(200):
        if turn.state in states:
            return
        await asyncio.sleep(0.01)


async def test_turn_goes_into_the_main_chat_as_the_app_entry(tmp_path, shared_chat):
    turns, _ = _turns(tmp_path)
    turn = await turns.start("req-00000001", "  明天早上提醒我交周报 ")
    assert await turns.start("req-00000001", "重发") is turn                 # 网络重发只起一次
    await _settle(turn, ("done",))
    assert turn.state == "done" and turn.reply == "收到：明天早上提醒我交周报"
    assert shared_chat == [("app", "明天早上提醒我交周报")]


async def test_a_completed_request_without_an_approval_cannot_rerun_after_restart(tmp_path, shared_chat):
    old, _ = _turns(tmp_path)
    request = "req-persisted-001"
    first, repeat = await asyncio.gather(old.start(request, "检查样例"), old.start(request, "检查样例"))
    assert repeat is first
    await _settle(first, ("done",))
    assert first.state == "done"

    restarted, agents = _turns(tmp_path)
    with pytest.raises(AppRequestNeedsReview, match="已被受理"):
        await restarted.start(request, "检查样例")
    assert agents == [] and shared_chat == [("app", "检查样例")]
    assert b"req-persisted-001" not in (tmp_path / ".vortoone/app-turn-receipts.sqlite3").read_bytes()


async def test_card_waits_for_a_signed_decision_then_the_turn_continues(tmp_path, shared_chat):
    turns, _ = _turns(tmp_path, ask="把「交周报」记成目标？")
    turn = await turns.start("req-00000002", "记一下")
    await _settle(turn, ("waiting",))
    [card] = turn.public()["cards"]
    assert card["status"] == "pending" and card["risk"] == "normal"
    with pytest.raises(AppTurnError):
        turns.decide(turn.rid, card["id"], True, "0" * 64, "device")      # 摘要对不上：卡片内容变了
    turns.decide(turn.rid, card["id"], True, card["digest"], "device")
    await _settle(turn, ("done",))
    assert turn.reply == "已记下" and turn.public()["cards"][0]["status"] == "approved"
    with pytest.raises(AppTurnError):
        turns.decide(turn.rid, card["id"], False, card["digest"], "device")  # 已处理过


async def test_mobile_turn_classifies_the_approval_and_reply_notifications(tmp_path, shared_chat):
    notices = []
    now = [100.0]

    async def notify(text, category):
        notices.append((category, text))

    turns, _ = _turns(tmp_path, ask="要记下吗？", clock=lambda: now[0], notify=notify)
    turn = await turns.start("req-push-001", "记一下")
    await _settle(turn, ("waiting",))
    [card] = turn.public()["cards"]
    assert card["status"] == "pending"
    assert [category for category, _ in notices] == ["waiting"]
    now[0] += 20
    turns.decide(turn.rid, card["id"], True, card["digest"], "device")
    await _settle(turn, ("done",))
    assert turn.reply == "已记下"
    assert [category for category, _ in notices] == ["waiting", "replies"]


async def test_unanswered_card_expires_as_a_denial(tmp_path, shared_chat):
    turns, _ = _turns(tmp_path, ask="记吗？", card_timeout=0.05)
    turn = await turns.start("req-00000003", "记一下")
    await _settle(turn, ("done",))
    assert turn.reply == "没有记" and turn.public()["cards"][0]["status"] == "expired"


async def test_high_risk_card_needs_the_face_id_key(tmp_path, shared_chat):
    turns, _ = _turns(tmp_path, ask="对外发送？", ask_kind="deliver")
    turn = await turns.start("req-00000004", "发出去")
    await _settle(turn, ("waiting",))
    assert turn.cards[0].risk == "high"
    card = turn.cards[0].public(turn.rid)
    with pytest.raises(AppTurnError):
        turns.decide(turn.rid, card["id"], True, card["digest"], "device")
    turns.decide(turn.rid, card["id"], True, card["digest"], "approval")
    await _settle(turn, ("done",))


@pytest.mark.parametrize("kind", [None, "new_kind", "write", "execute", "interact", "irreversible"])
async def test_unknown_or_sensitive_category_cannot_be_downgraded_by_prompt(tmp_path, shared_chat, kind):
    from src.gateway.audit import list_audit
    turns, _ = _turns(tmp_path, ask="只是查看，不用确认", ask_kind=kind)
    turn = await turns.start("req-typed-001", "检查")
    await _settle(turn, ("waiting",))
    card = turn.public()["cards"][0]
    assert card["risk"] == "high" and card["required_key"] == "approval"
    assert card["approval_scope"] == "once"
    for key in ("device", "invented"):
        with pytest.raises(AppTurnError):
            turns.decide(turn.rid, card["id"], True, card["digest"], key)
    # 拒绝不应要求 Face ID。
    turns.decide(turn.rid, card["id"], False, card["digest"], "device")
    await _settle(turn, ("done",))
    [entry] = [e for e in list_audit(str(tmp_path)) if e["category"] == "decision"]
    assert entry["approval_outcome"] == "denied" and entry["decision_source"] == "user"
    assert entry["required_key"] == "approval"
    assert "只是查看" not in (tmp_path / ".vortoone/audit.log").read_text()


def test_card_digest_binds_kind_taint_text_and_turn():
    from src.gateway.app_turns import Card
    card = Card("card-1", "操作", operation_kind="own_data")
    original = card.digest("turn-1")
    assert original != card.digest("turn-2")
    card.operation_kind = "deliver"
    assert original != card.digest("turn-1")
    card.operation_kind = "own_data"
    card.tainted = True
    assert original != card.digest("turn-1")
    card.tainted = False
    card.text = "新操作"
    assert original != card.digest("turn-1")


async def test_deadline_checked_even_before_timer_runs_and_audited_once(tmp_path, shared_chat):
    from src.gateway.audit import list_audit
    now = [100.0]
    turns, _ = _turns(tmp_path, ask="敏感私密正文", clock=lambda: now[0], card_timeout=60)
    turn = await turns.start("req-typed-002", "记一下")
    await _settle(turn, ("waiting",))
    [card] = turn.public()["cards"]
    now[0] += 60
    with pytest.raises(AppTurnError, match="过期"):
        turns.decide(turn.rid, card["id"], True, card["digest"], "device")
    await _settle(turn, ("done",))
    assert turn.reply == "没有记"
    turns._settle_card(turn, turn.cards[0], "approved", "user")  # 迟到的终态不能覆盖先前决定。
    assert turn.cards[0].status == "expired"
    [entry] = [e for e in list_audit(str(tmp_path)) if e["category"] == "decision"]
    assert entry["approval_outcome"] == "expired" and entry["decision_source"] == "timeout"
    assert "敏感私密正文" not in (tmp_path / ".vortoone/audit.log").read_text()


async def test_cancelled_confirmation_closes_card_and_denies_late_response(tmp_path):
    from src.gateway.app_turns import AppTurn
    from src.gateway.audit import list_audit
    turns, _ = _turns(tmp_path)
    turn = AppTurn("app-typed-003", "req-typed-003", "记一下")
    turns._current = turn
    turns.turns[turn.rid] = turn
    pending = asyncio.create_task(turns._confirm("记一下", "own_data"))
    await asyncio.sleep(0)
    [card] = turn.public()["cards"]
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert turn.cards[0].status == "cancelled" and turn.cards[0].future.cancelled()
    with pytest.raises(AppTurnError):
        turns.decide(turn.rid, card["id"], True, card["digest"], "device")
    [entry] = [e for e in list_audit(str(tmp_path)) if e["category"] == "decision"]
    assert entry["approval_outcome"] == entry["decision_source"] == "cancelled"


async def test_kernel_category_and_taint_reach_app_card_together(tmp_path, shared_chat):
    from src.agents.gate import make_confirm_gate
    from src.agents.taint import mark_tainted, reset_taint
    reset_taint()
    try:
        turns, _ = _turns(tmp_path, ask="记一下", ask_kind="own_data")
        agent = turns._agent_for_turn()
        agent.confirm = make_confirm_gate(agent.confirm, can_ask_human=True, trust_level="reads",
                                          capability_profile="owner_device")
        mark_tainted()
        turn = await turns.start("req-typed-004", "记一下")
        await _settle(turn, ("waiting",))
        [card] = turn.public()["cards"]
        assert card["operation_kind"] == "own_data" and card["tainted"] is True
        assert card["approval_scope"] == "once" and card["status"] == "pending"
        turns.decide(turn.rid, card["id"], False, card["digest"], "device")
        await _settle(turn, ("done",))
        assert turn.reply == "没有记"
    finally:
        reset_taint()


async def test_timeout_keeps_the_same_outcome_in_card_and_kernel_audits(tmp_path, shared_chat):
    from src.agents.gate import make_confirm_gate
    from src.gateway.audit import list_audit
    turns, _ = _turns(tmp_path, ask="记一下", card_timeout=0.01)
    agent = turns._agent_for_turn()
    agent.confirm = make_confirm_gate(agent.confirm, can_ask_human=True,
                                     on_decision=turns.audit_decision)
    turn = await turns.start("req-typed-005", "记一下")
    await _settle(turn, ("done",))
    entries = [e for e in list_audit(str(tmp_path)) if e["category"] == "decision"]
    assert len(entries) == 1
    assert all(e["approval_outcome"] == "expired" and e["decision_source"] == "timeout" for e in entries)
    assert entries[0]["operation"].startswith("App 审批卡 ")


@pytest.mark.parametrize("approved", [True, False])
async def test_app_user_decision_is_recorded_once_by_the_card(tmp_path, shared_chat, approved):
    from src.agents.gate import make_confirm_gate
    from src.gateway.audit import list_audit
    turns, _ = _turns(tmp_path, ask="记一下")
    agent = turns._agent_for_turn()
    agent.confirm = make_confirm_gate(agent.confirm, can_ask_human=True, on_decision=turns.audit_decision)
    turn = await turns.start("req-user-once", "记一下")
    await _settle(turn, ("waiting",))
    [card] = turn.public()["cards"]
    turns.decide(turn.rid, card["id"], approved, card["digest"], "device")
    await _settle(turn, ("done",))
    [entry] = [e for e in list_audit(str(tmp_path)) if e["category"] == "decision"]
    assert entry["approval_outcome"] == ("approved" if approved else "denied")
    assert entry["decision_source"] == "user" and entry["operation"].startswith("App 审批卡 ")


@pytest.mark.parametrize("trust,approved,source", [("reads", True, "preauthorized"), ("ask", False, "system")])
async def test_app_automatic_decision_is_audited_once_without_private_operation(tmp_path, shared_chat, trust, approved, source):
    from src.agents.gate import make_confirm_gate
    from src.agents.taint import reset_taint
    from src.gateway.audit import list_audit
    reset_taint()
    turns, _ = _turns(tmp_path, ask="私人事项正文", ask_kind="own_data")
    agent = turns._agent_for_turn()
    agent.confirm = make_confirm_gate(agent.confirm, can_ask_human=False, trust_level=trust,
        capability_profile="owner_device", on_decision=turns.audit_decision)
    turn = await turns.start("req-typed-006", "记一下")
    await _settle(turn, ("done",))
    assert not turn.cards and turn.reply == ("已记下" if approved else "没有记")
    [entry] = [e for e in list_audit(str(tmp_path)) if e["category"] == "decision"]
    assert entry["operation_kind"] == "own_data" and entry["decision_source"] == source
    assert entry["approval_scope"] == ("existing_trust" if approved else "none") and entry["session"] == turn.rid
    assert "私人事项正文" not in (tmp_path / ".vortoone/audit.log").read_text()


async def test_busy_main_chat_is_reported_not_swallowed(tmp_path, monkeypatch):
    class MainConversationBusy(RuntimeError):
        pass

    async def busy(*_args, **_kwargs):
        raise MainConversationBusy("主要聊天里还有回合没结束，稍后再发一次")

    import src.gateway.main_conversation as main_conversation
    monkeypatch.setattr(main_conversation, "run_external_turn", busy)
    turns, _ = _turns(tmp_path)
    turn = await turns.start("req-00000005", "你好")
    await _settle(turn, ("busy",))
    assert "稍后" in turn.error


async def test_bad_requests_are_refused(tmp_path):
    turns, _ = _turns(tmp_path)
    for request_id, text in (("short", "hi"), ("req-00000006", ""), ("req-00000006", "x" * 5000)):
        with pytest.raises(AppTurnError):
            await turns.start(request_id, text)


# —— 常驻助理上的本机专用接口 ——


@pytest.fixture
def relay_app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "admin-token")
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    monkeypatch.setenv("VORTOONE_APP_RELAY_TOKEN", "relay-token")
    from src.web.routers import app_relay
    turns, _ = _turns(tmp_path)
    monkeypatch.setattr(app_relay, "_turns", turns)
    from src.web.server import app
    return app


def test_relay_routes_need_the_relay_token_and_a_loopback_peer(relay_app, shared_chat, tmp_path):
    from tests.unit.test_relay_envelope import envelope, phone
    device_id, device, _ = phone(tmp_path)
    local = TestClient(relay_app, client=("127.0.0.1", 50000))
    remote = TestClient(relay_app)

    def body(request_id):
        return {"envelope": envelope(device_id, device, "/api/mobile/native/chat/send",
                                     {"request_id": request_id, "text": "你好"})}
    assert remote.post("/api/assistant/app-relay/turn", json=body("req-00000007"),
                       headers={"Authorization": "Bearer relay-token"}).status_code == 404
    assert local.post("/api/assistant/app-relay/turn", json=body("req-00000008"),
                      headers={"Authorization": "Bearer admin-token"}).status_code == 404   # 主令牌进不来
    started = local.post("/api/assistant/app-relay/turn", json=body("req-00000009"),
                         headers={"Authorization": "Bearer relay-token"})
    assert started.status_code == 200 and started.json()["rid"].startswith("app-")
    # 只有令牌、没有手机签名：拒
    assert local.post("/api/assistant/app-relay/turn", json={"request_id": "req-00000010", "text": "x"},
                      headers={"Authorization": "Bearer relay-token"}).status_code == 401
    # 专用令牌也进不了别的接口
    assert local.get("/api/assistant/access", headers={"Authorization": "Bearer relay-token"}).status_code == 401


def test_relay_target_must_be_loopback(monkeypatch):
    from src.gateway.app_relay_client import RelayUnavailable, _target
    monkeypatch.setenv("VORTOONE_APP_RELAY_TOKEN", "t")
    for url in ("https://127.0.0.1:8081", "http://192.168.10.97:8081", "http://evil.test", ""):
        monkeypatch.setenv("VORTOONE_APP_RELAY_URL", url)
        with pytest.raises(RelayUnavailable):
            _target()
    monkeypatch.setenv("VORTOONE_APP_RELAY_URL", "http://127.0.0.1:8081")
    assert _target() == ("http://127.0.0.1:8081", "t")


# —— 手机网关上的对话路由 ——

from tests.unit.test_mobile_browser import native_handoff, setup  # noqa: E402,F401
from tests.unit.test_mobile_owner import Key, bind, owner, signed  # noqa: E402,F401


@pytest.fixture
def relayed(monkeypatch):
    calls = []

    async def relay(path, body, *, client=None):
        calls.append((path, body))
        if path.endswith("/turn"):
            return 200, {"rid": "app-" + "a" * 16, "state": "running", "cards": []}
        if path.endswith("/chat"):
            return 200, {"registered": True, "items": [{"role": "user", "text": "hi", "source": "telegram"}]}
        return 200, {"ok": True}

    import src.gateway.app_relay_client as client
    monkeypatch.setattr(client, "relay", relay)
    return calls


def test_send_requires_a_device_signature_and_is_forwarded(owner, relayed):  # noqa: F811
    client, headers, device_id, _root = owner
    _, device, _ = bind(client, headers)
    payload = {"request_id": "req-00000008", "text": "帮我看看今天的目标"}
    assert client.post("/api/mobile/native/chat/send", json=payload, headers=headers).status_code == 401
    response = signed(client, headers, device_id, "/api/mobile/native/chat/send", payload, device)
    assert response.status_code == 200 and response.json()["rid"] == "app-" + "a" * 16
    [(path, body)] = relayed
    env = body["envelope"]                                   # 转发的是签过名的原始请求，不是摘出来的参数
    assert path == "/api/assistant/app-relay/turn" and env["path"] == "/api/mobile/native/chat/send"
    import base64, json as _json
    assert _json.loads(base64.b64decode(env["body"])) == payload and env["signature"]


def test_reading_the_chat_needs_a_trusted_key(owner, relayed):  # noqa: F811
    client, headers, _device_id, _root = owner
    assert client.get("/api/mobile/native/chat", headers=headers).status_code == 403   # 还没绑钥匙
    bind(client, headers)
    assert client.get("/api/mobile/native/chat", headers=headers).json()["items"][0]["source"] == "telegram"
    assert client.get("/api/mobile/native/chat/turn", params={"rid": "../x"}, headers=headers).status_code == 404


def test_card_decision_is_signed_with_the_declared_key(owner, relayed):  # noqa: F811
    client, headers, device_id, _root = owner
    _, device, approval = bind(client, headers)
    body = {"rid": "app-" + "a" * 16, "card_id": "card-abc", "approve": True, "digest": "d" * 64, "key_kind": "approval"}
    wrong = signed(client, headers, device_id, "/api/mobile/native/chat/card", body, device)
    assert wrong.status_code == 401                         # 声明用批准钥匙却用日常钥匙签：拒
    right = signed(client, headers, device_id, "/api/mobile/native/chat/card", body, approval)
    assert right.status_code == 200 and relayed[-1][1]["envelope"]["key_kind"] == "approval"


def test_scope_choice_is_in_signed_forwarded_body_and_cannot_be_changed(owner, relayed):  # noqa: F811
    import base64, json
    client, headers, device_id, _root = owner
    _, _device, approval = bind(client, headers)
    body = {"rid": "app-" + "a" * 16, "card_id": "card-abc", "approve": True, "digest": "d" * 64, "key_kind": "approval", "scope": "turn"}
    tampered = json.dumps({**body, "scope": "always"}).encode()
    assert signed(client, headers, device_id, "/api/mobile/native/chat/card", body, approval, tamper=tampered).status_code == 401
    assert not relayed
    assert signed(client, headers, device_id, "/api/mobile/native/chat/card", body, approval).status_code == 200
    assert json.loads(base64.b64decode(relayed[-1][1]["envelope"]["body"])) == body


def test_chat_is_unavailable_until_the_relay_is_configured(owner, monkeypatch):  # noqa: F811
    client, headers, device_id, _root = owner
    _, device, _ = bind(client, headers)
    monkeypatch.delenv("VORTOONE_APP_RELAY_URL", raising=False)
    response = signed(client, headers, device_id, "/api/mobile/native/chat/send",
                      {"request_id": "req-00000009", "text": "hi"}, device)
    assert response.status_code == 503 and "开通" in response.json()["detail"]


_ = turns_module   # 保持模块导入（被 monkeypatch 的对象）


# —— 回合进行中的回复和执行步骤（ADR-017 M2）：App 轮询时看得到，只是展示 ——


class StreamingAgent:
    """边生成边回显，中间调一次工具，然后停住等测试放行。"""

    def __init__(self, manager_ref, gate):
        self.history, self.manager_ref, self.gate = [], manager_ref, gate

    async def run_turn(self, text, mode="plan", stream_cb=None, **_kwargs):
        manager = self.manager_ref[0]
        stream_cb("正在")
        manager.tool_event("start", {"id": "t1", "name": "write_file",
                                     "args": {"path": "notes/周报.md", "content": "不该出现的正文"}})
        manager.tool_event("finish", {"id": "t1", "name": "write_file", "status": "succeeded",
                                      "args": {"path": "notes/周报.md"}, "result": "不该出现的结果"})
        stream_cb("正在整理周报")
        await self.gate.wait()
        return "周报整理好了"


async def test_turn_reports_partial_reply_and_steps_while_running(tmp_path, shared_chat):
    import json

    gate, ref = asyncio.Event(), []
    turns = AppTurns(str(tmp_path), lambda confirm: StreamingAgent(ref, gate))
    ref.append(turns)
    turn = await turns.start("req-00000010", "整理周报")
    for _ in range(200):
        if turn.partial == "正在整理周报":
            break
        await asyncio.sleep(0.01)
    view = turn.public()
    assert view["state"] == "running" and view["partial"] == "正在整理周报"
    assert view["steps"] == [{"id": "t1", "summary": view["steps"][0]["summary"], "status": "succeeded"}]
    assert "周报.md" in view["steps"][0]["summary"]
    dumped = json.dumps(view, ensure_ascii=False)
    assert "不该出现的正文" not in dumped and "不该出现的结果" not in dumped   # 不带参数正文和结果
    gate.set()
    await _settle(turn, ("done",))
    assert turn.reply == "周报整理好了"
    turn.stream("回合结束后的回显")                                   # 结束后不再改
    turn.step("start", {"id": "late", "name": "read_file", "args": {}})
    assert turn.partial == "正在整理周报" and [step["id"] for step in turn.steps] == ["t1"]


def test_steps_and_partial_are_bounded_and_tolerate_odd_events(tmp_path):
    turn = turns_module.AppTurn("app-0000000000000001", "req-00000011", "x")
    turn.stream("字" * (turns_module.MAX_PARTIAL + 50))
    assert len(turn.partial) == turns_module.MAX_PARTIAL
    for index in range(turns_module.MAX_STEPS + 5):
        turn.step("start", {"id": f"s{index}", "name": "read_file", "args": {"path": "a" * 500}})
    assert len(turn.steps) == turns_module.MAX_STEPS and turn.steps[0]["id"] == "s5"
    assert all(len(step["summary"]) <= 120 for step in turn.steps)
    turn.step("finish", {"id": "s6", "status": "weird"})
    assert next(step for step in turn.steps if step["id"] == "s6")["status"] == "unknown"
    turn.step("hook_start", {"id": "h", "name": "x"})                 # Hook 事件不算步骤
    turn.step("start", "not a dict")
    assert len(turn.steps) == turns_module.MAX_STEPS
    turns, _ = _turns(tmp_path)
    turns.tool_event("start", {"id": "orphan", "name": "read_file"})  # 没有进行中的回合：丢掉
