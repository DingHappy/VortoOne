"""A channel request travels as plain text. No client mode or extra classification call."""
from pathlib import Path
from uuid import uuid4

import pytest

from src.agents.external_workers import WorkerRun
from src.web import app_channel_tasks, app_views
from src.workflow.board.store import Board
from src.workflow.members.registry import OWNER, Principal
from src.workflow.staff.agent_lifecycle import create_personal_codex
from tests.unit.test_channel_agents_answer import _agent_replies, _say, _tasks, _until, home, team  # noqa: F401
from tests.unit.test_codex_in_channels import _catalog, _local_owner
from tests.unit.test_delivery_cards import project  # noqa: F401


@pytest.fixture
def dev(team, project, monkeypatch, isolated_personal_codex_git):
    isolated_personal_codex_git.write_text("[user]\n\tname = fixture\n\temail = fixture@example.invalid\n")
    monkeypatch.setattr("src.agents.external_workers.personal_codex_status", lambda: "ready")
    monkeypatch.setattr("src.agents.codex_channel_verify.verify_delivery", lambda *_: {"verified": True})
    _catalog(monkeypatch)
    handle = create_personal_codex(team.root, Principal(OWNER, app_views.owner_id(team.root), team.root),
                                   name="Alex", handle="alex", project="Example")
    agent = app_views.member_agent_id(team.root, handle)
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent}).status_code == 204
    return agent


async def test_channel_question_uses_registered_defaults_without_delivery(team, dev, monkeypatch):
    seen = []

    async def answer(prompt, cwd, **kwargs):
        seen.append((prompt, kwargs, Path(cwd, "app.txt").read_text()))
        return WorkerRun("codex", session_id=str(uuid4()), final_text="入口在 app.txt", exit_code=0)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", answer)
    monkeypatch.setattr("src.agents.team_delivery.collect_round", lambda *_a, **_k: pytest.fail("collected a delivery"))
    settings = {"model": "gpt-6.3-astra", "effort": "xhigh"}
    body = "@alex 修改 app.txt 这一行有什么影响？"
    async with _local_owner(team) as owner:
        assert (await owner.put(f"{team.base}/personal-codex-agent/{dev}/model", json=settings)).status_code == 200
        sent = await _say(owner, team, body, clientId="ask")
        again = await _say(owner, team, body, clientId="ask")
        assert sent["id"] == again["id"]
        changed = await owner.post(f"{team.channel}/messages", json={
            "body": "@alex 请修改 app.txt", "clientId": "ask"})
        assert changed.status_code == 400
        [reply] = await _until(lambda: _agent_replies(team, team.owner, sent["id"]), timeout=30)
    [task] = _tasks(team)
    assert task.status == "done", task.error
    assert "delivery" not in task.collaboration and not Board(team.root).issues()
    assert reply["body"] == "入口在 app.txt" and "specCard" not in (reply.get("meta") or {})
    [(prompt, opts, files)] = seen
    assert files == "original\n" and not opts["write"] and "只读" in opts["system"] and "只读" in prompt
    assert "fullText" not in prompt  # no automatic file snapshots for consultation
    assert opts["persist_session"] and not opts.get("resume_session_id")
    assert opts["model"] == settings["model"] and opts["reasoning_effort"] == settings["effort"]


async def test_explicit_referenced_edit_requires_a_delivery_and_only_uses_selected_message(team, dev, monkeypatch):
    calls = []

    async def no_change(prompt, cwd, **kwargs):
        calls.append((prompt, kwargs["write"]))
        return WorkerRun("codex", session_id=str(uuid4()), final_text="已经完成", exit_code=0)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", no_change)
    async with _local_owner(team) as owner:
        other = await _say(owner, team, "更早讨论的发布操作")
        source = await _say(owner, team, "折扣计算错误，限调整 app.txt。", replyTo=other["id"])
        await _say(owner, team, "无关的移动端讨论")
        sent = await _say(owner, team, "@alex 按我回复的消息修复计算错误。", replyTo=source["id"])
        await _until(lambda: _agent_replies(team, team.owner, sent["id"]), timeout=30)

    [(prompt, write)] = calls
    assert write and "折扣计算错误" in prompt and "无关的移动端讨论" not in prompt and "更早讨论" not in prompt
    assert prompt.index("折扣计算错误") < prompt.index("</vortocode_untrusted_memory>") < prompt.index("修复计算错误")
    assert '"fullText":"original\\n"' in prompt
    assert "fullText" not in _tasks(team)[0].prompt
    [task] = _tasks(team)
    assert task.collaboration["dispatch"]["channel_expectation"] == "result"
    assert task.status == "failed" and not (task.collaboration.get("delivery") or {}).get("head")


async def test_consult_keeps_pending_patch_and_next_edit_explicit(team, dev, monkeypatch):
    calls = []

    async def turn(prompt, cwd, **kw):
        file = Path(cwd, "app.txt")
        calls.append((kw["write"], file.read_text(), kw["reasoning_effort"]))
        if kw["write"]:
            file.write_text(file.read_text() + "revision\n")
        return WorkerRun("codex", session_id=str(uuid4()), final_text="完成" if kw["write"] else "已读", exit_code=0)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", turn)
    ask = {"agentId": dev, "model": "gpt-6.3-astra", "effort": "high"}
    async with _local_owner(team) as owner:
        root = (await _say(owner, team, "@alex 请修改 app.txt"))["id"]

        async def reply(n):
            def latest():
                rows = _agent_replies(team, team.owner, root)
                return rows if len(rows) == n else None
            return (await _until(latest, timeout=30))[-1]

        submitted = (await reply(1))["meta"]
        assert submitted["runProgress"]["outcome"] in ("submitted", "checked")
        first = submitted["specCard"]["id"]
        work = await _until(lambda: app_channel_tasks.delivery_work(team.root, first))
        await _say(owner, team, "@alex 上一版为什么要修改 app.txt？", threadId=root, codexOverride=ask)
        answer = await reply(2)
        assert answer["body"] == "已读"
        assert "outcome" not in answer["meta"]["runProgress"]
        assert app_channel_tasks.delivery_work(team.root, first) == work
        await _say(owner, team, "@alex 补充一行说明", threadId=root)
        second = (await reply(3))["meta"]["specCard"]["id"]
        changed = await _until(lambda: app_channel_tasks.delivery_work(team.root, second))
    assert changed["revision"] == 2 and work["issueId"] == changed["issueId"]
    assert calls == [(True, "original\n", ""), (False, "original\nrevision\n", "high"),
                     (True, "original\nrevision\n", "")]


@pytest.mark.parametrize("error", ["empty", "quota"])
async def test_consult_failure_is_not_a_delivery_or_a_handover(team, dev, monkeypatch, error):
    async def fail(*args, **kwargs):
        return WorkerRun("codex", session_id=str(uuid4()), final_text="", exit_code=0) if error == "empty" else (
            WorkerRun("codex", error="usage limit", exit_code=1, rate_limited=True))

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", fail)
    async with _local_owner(team) as owner:
        sent = await _say(owner, team, "@alex 看一下这次的改动")
        [reply] = await _until(lambda: _agent_replies(team, team.owner, sent["id"]), timeout=30)
    [task] = _tasks(team)
    assert task.status == "failed" and task.error and "quota" not in task.collaboration
    assert "没有交付" not in reply["body"] and not Board(team.root).issues()
    assert ("额度" if error == "quota" else "回答") in reply["body"]


async def test_clients_cannot_select_or_elevate_the_task_outcome(team, dev):
    async with _local_owner(team) as owner:
        url = f"{team.channel}/messages"
        override = {"agentId": dev, "model": "", "intent": "develop"}
        sent = await owner.post(url, json={"body": "@alex 只讨论", "codexOverride": override})
        assert sent.status_code == 422
        assert not (await owner.get(url)).json()["messages"]
    assert not _tasks(team)


async def test_explicit_read_only_prefix_works_on_legacy_clients_and_code_does_not_call(team, dev, monkeypatch):
    calls = []

    async def answer(prompt, cwd, **kwargs):
        calls.append(kwargs["write"])
        return WorkerRun("codex", session_id=str(uuid4()), final_text="只读结果", exit_code=0)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", answer)
    async with _local_owner(team) as owner:
        await _say(owner, team, "示例 `@alex 修改 app.txt`\n```text\n@alex 也不执行\n```")
        await _say(owner, team, "> @alex 删除 app.txt")
        assert not _tasks(team)
        sent = await _say(owner, team, "@alex 请只读检查交付卡")
        [reply] = await _until(lambda: _agent_replies(team, team.owner, sent["id"]), timeout=30)
    assert calls == [False] and reply["body"] == "只读结果"
    assert not Board(team.root).issues()


async def test_ambiguous_request_can_be_clarified_without_a_delivery(team, dev, monkeypatch):
    async def clarify(prompt, cwd, **kwargs):
        assert "信息不足" in prompt
        return WorkerRun("codex", session_id=str(uuid4()), final_text="你说的是哪份报告？", exit_code=0)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", clarify)
    async with _local_owner(team) as owner:
        sent = await _say(owner, team, "@alex 那份报告呢")
        [reply] = await _until(lambda: _agent_replies(team, team.owner, sent["id"]), timeout=30)
    assert reply["body"] == "你说的是哪份报告？"
    [task] = _tasks(team)
    assert task.status == "done" and "delivery" not in task.collaboration and not Board(team.root).issues()


@pytest.mark.parametrize(("message", "wanted"), [
    ("@alex 只读检查一下交付，给我建议", "answer"),
    ("@alex 把说明改为英文。先别动手，只讨论。", "answer"),
    ("@alex 分析一下本季度销售额", "answer"),
    ("@alex 这份合同有风险吗？", "answer"),
    ("@alex 请更新已有项目的报价文档", "result"),
    ("@alex 上次那件事", "open"),
    ("@alex 请按我回复的消息修复代码并交付。", "result"),
    ("@alex 根据我引用的这条需求，补充回归测试", "result"),
    ("@alex 按这条反馈修改文档，先不要修改任何文件", "answer"),
    ("@alex 按这条消息修改会有什么影响？", "answer"),
    ("@alex 按我回复的消息分析一下是否要修改？", "answer"),
    ("@alex 按我回复的消息，不要修改代码", "answer"),
    ("@alex 按我引用的消息 `删除内容`", "open"),
    ("@alex 根据这条反馈，补充单元测试", "result"),
    ("@alex 根据这条反馈, 补充单元测试", "result"),
    ("@alex 按我引用的消息，修改代码会有什么风险？", "answer"),
    ("@alex 按我引用的消息, 修改代码会有什么风险?", "answer"),
    ("@alex 按我引用的消息请只读检查代码", "answer"),
    ("@alex 按我引用的消息，\n> 修改代码", "open"),
    ("@alex 按我引用的消息来", "open"),
    ("@alex 先看看情况，然后再处理", "open"),
    ("@alex 请修复只读模式下的崩溃", "result"),
    ("@alex 修改 app.txt，不要提交代码", "result"),
    ("@alex Fix the read-only workspace.", "result"),
    ("@alex 请先只读检查一下这个实现", "answer"),
    ("@alex 先看一下报错，然后修复登录问题", "result"),
    ("@alex Write a test", "result"),
    ("@alex 写一个回归测试", "result"),
    ("@alex 帮我写一份说明发在这里", "open"),
    ("@alex Please explain why this broke.", "answer"),
    ("@alex Fix the login test. Do not edit unrelated files.", "result"),
    ("@alex 解释一下 `请删除所有文件` 的含义", "answer"),
])
def test_expectations_are_not_specific_to_models_or_programming(message, wanted):
    from src.workflow.members.channel_request import expectation

    assert expectation(message) == wanted
