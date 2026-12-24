"""Private workspace layout turns use the existing DM, model and authorization scope."""

from functools import partial

import pytest

from src.agents.agent_loop import MainAgent
from src.agents.principal import MEMBER, Principal
from src.agents.staff import execute_staff
from src.agents.tool import Tool
from src.web import app_member_assistant, app_members, app_staff
from tests.unit.test_app_bridge import _until, app_home  # noqa: F401 - pytest fixture
from tests.unit.test_member_agents import _finish, _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_member_assistant_ui import ScriptedLLM, _settle, scripted  # noqa: F401 - pytest fixture

REQUEST = "请帮我搭建一个工作台，用看板显示我的任务，右侧展示验收标准。"
PROPOSAL = (
    '```vorto-workbench\n{"version":1,"title":"任务看板","scope":"mine","view":"kanban",'
    '"panels":["criteria"]}\n```'
)
CHANGE = "把视图改成日程，再加上负责人。"


class LocalModel:
    def __init__(self, response=PROPOSAL):
        self.calls = []
        self.response = response

    async def chat(self, messages, **options):
        assert not options.get("tools")
        self.calls.append(messages)
        return {"content": self.response}

    async def close(self):
        pass


def check_request(model):
    ((system, user),) = model.calls
    assert system["role"] == "system" and "vorto-workbench" in system["content"]
    assert "private-data" not in system["content"]
    assert user == {"role": "user", "content": REQUEST}


async def test_text_response_is_one_turn_without_recall_or_tool_parsing():
    async def fail(_args):
        pytest.fail("a text-only response must not invoke tools")

    client = LocalModel('{"tool":"recall_memory","args":{"query":"private-data"}}')
    recall = Tool("recall_memory", "private-data", {}, fail, read_only=True, operation_kind="read")
    agent = MainAgent([recall], llm=client, auto_recall=True, native=True)
    earlier = {"role": "assistant", "content": "private-data"}
    agent.history.append(earlier)
    emitted = []
    result = await agent.run_turn(REQUEST, text_only_system="vorto-workbench", emit=emitted.append)
    check_request(client)
    assert emitted == [client.response] == [result]
    assert agent.history == [
        earlier,
        {"role": "user", "content": REQUEST},
        {"role": "assistant", "content": result},
    ]


@pytest.mark.parametrize("app_home", ["native"], indirect=True)
async def test_main_dm_keeps_model_history_and_deduplicates_receipt(app_home, monkeypatch):
    from src.web.routers import realtime

    agent, bridge = app_home["agent"], app_home["bridge"]
    client = LocalModel()
    monkeypatch.setattr(agent, "_client", lambda: client)
    monkeypatch.setattr(realtime, "_ensure_mcp", lambda *_: pytest.fail("unexpected MCP startup"))
    monkeypatch.setattr(
        realtime, "_schedule_turn_digest", lambda *_: pytest.fail("unexpected digest")
    )
    agent.history.append({"role": "assistant", "content": "private-data"})
    first = await bridge.post(REQUEST, "layout-key", require_receipt=True)
    await _until(lambda: agent.history[-1]["content"] == PROPOSAL)
    second = await bridge.post(REQUEST, "layout-key", require_receipt=True)
    assert first["id"] == second["id"] and second["body"] == REQUEST
    check_request(client)
    assert [row["content"] for row in agent.history[-3:]] == ["private-data", REQUEST, PROPOSAL]
    await bridge.post(CHANGE, "edit-layout", require_receipt=True)
    await _until(lambda: len(client.calls) == 2)
    check_revision(client)


def check_revision(client):
    system, user = client.calls[-1]
    assert user == {"role": "user", "content": CHANGE}
    assert '"kanban"' in system["content"] and '"criteria"' in system["content"]
    assert "任务看板" not in system["content"] and "private-data" not in system["content"]


@pytest.mark.parametrize("app_home", ["native"], indirect=True)
async def test_main_dm_honors_explicit_model_before_layout_turn(app_home, monkeypatch):
    from src.web.routers import realtime

    agent, bridge = app_home["agent"], app_home["bridge"]
    client = LocalModel()
    selected = []
    monkeypatch.setattr("src.llm.routing.model_choices", lambda: ["chosen-model"])
    monkeypatch.setattr(agent, "set_model", selected.append)
    monkeypatch.setattr(agent, "_client", lambda: client)
    message = {
        "type": realtime.P.AGENT,
        "mode": "plan",
        "text": REQUEST,
        "rid": "chosen-layout",
        "model": "chosen-model",
    }
    assert await realtime.client_message(bridge, message, main_input={"blocked": False})
    await _until(lambda: bool(client.calls))
    assert selected == ["chosen-model"]
    check_request(client)


async def test_member_assistant_dm_uses_private_agent_and_persists_only_the_exchange(
    scripted, monkeypatch
):
    member = _join(scripted)
    root = scripted["root"]
    client = LocalModel()
    monkeypatch.setattr(ScriptedLLM, "chat", client.chat)
    await app_member_assistant.post(root, member.member_id, REQUEST, "layout")

    def rows():
        return app_member_assistant.messages(root, member.member_id)

    assert await _settle(lambda: len(rows()) == 2)
    check_request(client)
    assert [r["body"] for r in rows()] == [REQUEST, PROPOSAL]
    await app_member_assistant.post(root, member.member_id, CHANGE, "edit-layout")
    assert await _settle(lambda: len(rows()) == 4)
    check_revision(client)


def test_only_the_last_assistant_reply_can_seed_a_private_revision():
    from src.web.personal_answers import private_layout_prompt

    agent = MainAgent([], llm=LocalModel())
    agent.history.extend(
        [{"role": "assistant", "content": PROPOSAL}, {"role": "user", "content": PROPOSAL}]
    )
    assert private_layout_prompt(agent, CHANGE) is None
    agent.history.append({"role": "assistant", "content": "unrelated"})
    assert private_layout_prompt(agent, CHANGE) is None
    agent.history.append({"role": "assistant", "content": PROPOSAL})
    assert private_layout_prompt(agent, "请帮我看看这段代码。") is None


@pytest.mark.parametrize("as_member", [True, False])
async def test_direct_specialist_chat_is_distinct_from_regular_delegation(
    home, monkeypatch, as_member
):
    root, staff, pool = home["root"], home["staff"]["id"], home["pool"]
    service = home["service"]
    client = LocalModel()
    monkeypatch.setattr("src.llm.background.background_client", lambda: client)
    service.execute = partial(execute_staff, root)
    if as_member:
        who = Principal(MEMBER, _join(home).member_id, root)
        message = app_members.member_send(root, who, staff, REQUEST, "member-layout")
    else:
        message = app_staff.send(root, staff, REQUEST, "owner-layout")
    assert message["body"] == REQUEST
    (task_id,) = pool.jobs
    await _finish(pool, task_id)
    task = service.collaboration("sid-owner").get(task_id)
    assert task.status == "done", task.error
    assert task.result == PROPOSAL and task.prompt == REQUEST
    check_request(client)
    assert list(pool.jobs) == [task_id]
    if as_member:
        app_members.member_send(root, who, staff, CHANGE, "member-revise")
    else:
        app_staff.send(root, staff, CHANGE, "owner-revise")
    await _finish(pool, next(key for key in pool.jobs if key != task_id))
    check_revision(client)
    # Board tasks and automatic assignments have the same delivery but no private DM origin.
    other = service.assign("sid-owner", {"member": staff, "prompt": REQUEST, "delivery": "notify"})
    assert "direct_message_us" not in other.collaboration["dispatch"]
