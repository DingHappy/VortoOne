"""Exercise real channel dispatch, project copies and reviews without starting Codex."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.agents import codex_work_runtime, external_workers
from src.agents.principal import OWNER, Principal
from src.web import app_views
from src.workflow.board.channel_deliveries import delivery_work, intake_work
from src.workflow.staff.agent_lifecycle import create_personal_codex
from src.workflow.staff.codex_channel_sessions import session_for_task
from src.workflow.staff.service import channel_mention_task_id
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_codex_in_channels import (  # noqa: F401
    _agent_replies, _catalog, _local_owner, _say, _until, home, project, team,
)


@pytest.fixture
def native(team, project, isolated_personal_codex_git, monkeypatch, tmp_path, request):
    isolated_personal_codex_git.write_text("[user]\n\tname = fixture\n\temail = fixture@example.invalid\n")
    monkeypatch.setattr(external_workers, "codex_home", lambda: tmp_path / "fake-login")
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")
    monkeypatch.setattr("src.agents.team_delivery._verify_command", lambda *_: None)
    _catalog(monkeypatch)
    settings = {"model": "gpt-6.3-astra", "effort": "high"}
    monkeypatch.setattr(external_workers, "personal_codex_default", lambda models=None: dict(settings))
    actor = Principal(OWNER, app_views.owner_id(team.root), team.root)
    selected = {} if getattr(request, "param", None) == "default" else settings
    handle = create_personal_codex(team.root, actor, name="Alex", handle="alex", project="Example",
                                   **selected)
    agent = app_views.member_agent_id(team.root, handle)
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent}).status_code == 204
    state = SimpleNamespace(calls=[], account="first-login", agent=agent, fail=False)

    def prepare(runtime, cwd):
        # This symlink deliberately points at a nonexistent file inside the test directory.
        (runtime / "auth.json").symlink_to(external_workers.codex_home().resolve() / "auth.json")
        return state.account

    def seal(runtime, thread):
        return hashlib.sha256(thread.encode() + (runtime / "turns").read_bytes()).hexdigest()

    monkeypatch.setattr(codex_work_runtime, "prepare_runtime", prepare)
    monkeypatch.setattr(codex_work_runtime, "seal_runtime", seal)
    monkeypatch.setattr(codex_work_runtime, "check_runtime", lambda runtime, thread, old: seal(runtime, thread) == old)

    async def run(prompt, cwd, *, execution_ref, on_snapshot, model, reasoning_effort,
                  resume_session_id=None, work_profile=None, **kwargs):
        result, publish = external_workers._worker_run("codex", execution_ref, on_snapshot)
        result.session_id = resume_session_id or str(uuid4())
        result.resolved_model, result.resolved_effort = model, reasoning_effort
        result.started = True
        result.observed_at += 0.001
        publish()
        runtime = work_profile.runtime if work_profile else None
        if runtime:
            with (runtime / "turns").open("a") as out:
                out.write(result.session_id + "\n")
        source = Path(cwd, "app.txt")
        working = intake_work(team.root, execution_ref.task_id, team.channel_id)
        state.calls.append(SimpleNamespace(thread=result.session_id, resumed=resume_session_id, runtime=runtime,
                                           working=working,
                                           cwd=cwd, initial=source.read_text(), task=execution_ref.task_id,
                                           prompt=prompt, effort=reasoning_effort))
        if state.fail:
            result.exit_code, result.error = 1, "测试中断"
        else:
            source.write_text(source.read_text() + f"change {len(state.calls)}\n")
            result.exit_code, result.final_text = 0, "已完成本轮修改。"
        result.observed_at += 0.001
        publish()
        return result

    monkeypatch.setattr(external_workers, "run_personal_codex", run)
    return state


async def _turn(client, team, instruction, thread=None, *, failed=False, **kwargs):
    action = kwargs.pop("action", "请按照这条消息修改" if kwargs.get("replyTo") else "请修改")
    posted = await _say(client, team, f"@alex {action} app.txt，{instruction}", **kwargs,
                        **({"threadId": thread} if thread else {}))
    task_id = channel_mention_task_id(team.channel_id, posted["id"], "alex")
    ledger = TaskLedger(team.root)

    def finished():
        task = ledger.load(task_id)
        return task if task and task.status in {"done", "failed"} else None

    task = await _until(finished, timeout=30)
    assert task.status == ("failed" if failed else "done"), task.error
    if failed:
        return posted["id"], None

    def reviewed():
        for row in _agent_replies(team, team.owner, thread or posted["id"]):
            meta = row.get("meta") or {}
            if meta.get("replyTo") == posted["id"] and meta.get("specCard"):
                return delivery_work(team.root, meta["specCard"]["id"])

    return posted["id"], await _until(reviewed, timeout=30)


@pytest.mark.parametrize("native", ["configured", "default"], indirect=True)
async def test_three_revisions_resume_one_native_session_but_each_uses_a_new_copy(team, native):
    async with _local_owner(team) as owner:
        topic, first = await _turn(owner, team, "新增第一行")
        _, second = await _turn(owner, team, "再加第二行", topic)
        _, third = await _turn(owner, team, "新增第三行", topic)
        _, other = await _turn(owner, team, "单独处理第四行")
    assert first["issueId"] == second["issueId"] == third["issueId"] != other["issueId"]
    assert [row["revision"] for row in (first, second, third, other)] == [1, 2, 3, 1]
    a, b, c, d = native.calls
    assert a.runtime and a.runtime == b.runtime == c.runtime and a.runtime != d.runtime
    assert [call.resumed for call in native.calls] == [None, a.thread, a.thread, None]
    assert a.thread == b.thread == c.thread != d.thread
    assert len({call.cwd for call in native.calls}) == 4
    assert c.initial == "original\nchange 1\nchange 2\n" and d.initial == "original\n"
    assert "新增第三行" in c.prompt and "旧路径已失效" in c.prompt
    for call in native.calls:
        assert call.effort == "high" and not (call.runtime / "auth.json").is_symlink()
        assert session_for_task(team.root, call.task)["threadId"] == call.thread
        task = TaskLedger(team.root).load(call.task)
        assert call.thread not in json.dumps(task.collaboration)


async def test_inbox_and_channel_questions_do_not_break_the_original_work_or_native_session(team, native):
    async with _local_owner(team) as owner:
        topic, first = await _turn(owner, team, "新增第一行")
        route = f"{team.base}/personal-codex-agent/{native.agent}/overview"
        result = await owner.post(route, json={"q": "做到哪了？"})
        assert result.status_code == 200, result.text
        overview = result.json()
        [work] = overview["works"]
        assert work["assignee"] == {"type": "agent", "id": native.agent}
        assert overview["project"] and work["messageId"] == topic and work["threadId"] == topic
        assert work["id"] == first["issueId"] and f'#{work["number"]}' in overview["answer"]
        question = await _say(owner, team, "@alex 现在卡在哪？", threadId=topic)
        replies = _agent_replies(team, team.owner, topic)
        assert any((row.get("meta") or {}).get("replyTo") == question["id"] and "等待复核" in row["body"]
                   for row in replies)
        assert len(native.calls) == 1
        detail = (await owner.get(f'{team.base}/issues/by-number/{work["number"]}')).json()
        assert detail["id"] == work["id"] and detail["assignee"] == work["assignee"]
        source = detail["source"]
        assert source["channelId"] == work["channelId"] and source["messageId"] == topic
        assert (source.get("threadId") or source["messageId"]) == topic
        dispatch = detail["channelDispatch"]
        assert dispatch["channelDeliveryId"] and dispatch["state"] == work["status"] == "in_review"
        assert dispatch["canContinue"] is True
        _, next_review = await _turn(owner, team, "保留第一行并补充第二行", topic)
    assert next_review["revision"] == 2 and next_review["issueId"] == work["id"]
    a, b = native.calls
    assert b.resumed == a.thread == b.thread and b.initial == "original\nchange 1\n"


async def test_accepted_work_cannot_donate_a_session_to_the_same_topic(team, native):
    async with _local_owner(team) as owner:
        topic, first = await _turn(owner, team, "完成本轮要求")
        issue = (await owner.get(f"{team.base}/issues/by-number/{first['issueNumber']}")).json()
        decision = {"action": "accept", "taskId": issue["channelDispatch"]["taskId"], "revision": 1}
        accepted = await owner.post(f"{team.base}/issues/{first['issueId']}/review", json=decision)
        assert accepted.status_code == 200 and accepted.json()["status"] == "done"
        _, second = await _turn(owner, team, "完成另一项要求", topic)
    assert second["issueId"] != first["issueId"] and second["revision"] == 1
    a, b = native.calls
    assert a.runtime and b.runtime and b.runtime != a.runtime
    assert b.resumed is None and b.thread != a.thread


@pytest.mark.parametrize("changed", ["login", "rollout", "effort", "background", "quote"])
async def test_untrusted_or_changed_context_starts_an_isolated_thread(team, native, changed):
    async with _local_owner(team) as owner:
        topic, first = await _turn(owner, team, "新增第一行")
        [a] = native.calls
        assert a.runtime
        options = {}
        if changed == "login":
            native.account = "different-login"
        elif changed == "rollout":
            (a.runtime / "turns").write_text("externally changed")
        elif changed == "effort":
            options["codexOverride"] = {"agentId": native.agent, "model": "gpt-6.3-astra", "effort": "xhigh"}
        elif changed == "quote":
            reference = await _say(owner, team, "第二行使用移动端说明", threadId=topic)
            options["replyTo"] = reference["id"]
        else:
            from src.memory import team_memory
            team_memory.share(team.root, "product", "新版团队约定", "owner")
        _, second = await _turn(owner, team, "新增第二行", topic, **options)
    assert first["issueId"] == second["issueId"] and second["revision"] == 2
    a, b = native.calls
    assert b.resumed is None and b.thread != a.thread and b.runtime != a.runtime
    assert not (a.runtime / "auth.json").is_symlink()
    assert b.initial == "original\nchange 1\n"
    if changed == "effort":
        assert (a.effort, b.effort) == ("high", "xhigh")
    if changed == "quote":
        assert "第二行使用移动端说明" in b.prompt and b.runtime is None


async def test_failed_resumption_cannot_replay_the_consumed_success(team, native):
    async with _local_owner(team) as owner:
        topic, first = await _turn(owner, team, "新增第一行")
        native.fail = True
        await _turn(owner, team, "新增第二行", topic, failed=True)
        a, b = native.calls
        assert b.resumed == a.thread and b.runtime == a.runtime
        assert not (a.runtime / "auth.json").is_symlink()
        assert not (a.runtime.parent / "current.json").exists()
        native.fail = False
        _, retried = await _turn(owner, team, "重新修改第二行", topic)
    assert retried["issueId"] == first["issueId"] and retried["revision"] == 2
    a, b, c = native.calls
    assert c.resumed is None and c.thread != a.thread and c.runtime != a.runtime
    assert c.initial == "original\nchange 1\n"


async def test_two_explicit_receipt_replies_keep_one_pending_work(team, native):
    async with _local_owner(team) as owner:
        topic, first = await _turn(owner, team, "第一行")
        route = f'{team.base}/issues/by-number/{first["issueNumber"]}'
        for revision in (2, 3):
            dispatch = (await owner.get(route)).json()["channelDispatch"]
            receipt = dispatch["requirementReview"]["deliveryMessageId"]
            _, updated = await _turn(owner, team, f"增加第{revision}行", topic, action="请修改", replyTo=receipt)
            assert updated["issueId"] == first["issueId"] and updated["revision"] == revision
    a, b, c = native.calls
    assert b.resumed == a.thread and c.resumed == a.thread
    # Rechecking an executed turn must not make an obsolete receipt selectable again.
    from src.workflow.staff.channel_context import ChannelEvidenceChanged, require_current_context
    with pytest.raises(ChannelEvidenceChanged):
        require_current_context(team.root, TaskLedger(team.root).load(b.task))


@pytest.mark.parametrize("absorbed", ["squash", "merge"])
async def test_followup_after_mainline_includes_delivery_keeps_work_without_replaying_patch(
        team, native, project, absorbed):
    from tests.unit.test_delivery_cards import git
    from src.workflow.board.store import Board

    async with _local_owner(team) as owner:
        topic, first = await _turn(owner, team, "新增第一行")
        route = f'{team.base}/issues/by-number/{first["issueNumber"]}'
        dispatch = (await owner.get(route)).json()["channelDispatch"]
        receipt = dispatch["requirementReview"]["deliveryMessageId"]
        initial = TaskLedger(team.root).load(native.calls[0].task).collaboration["delivery"]
        text = "original\nchange 1\n"
        if absorbed == "merge":
            git(project, "merge", "--ff-only", initial["head"])
            text += "later mainline edit\n"
        (project / "app.txt").write_text(text)
        (project / "new.txt").write_text("unrelated main update")
        git(project, "add", "app.txt", "new.txt")
        git(project, "-c", "user.name=f", "-c", "user.email=f@example.invalid", "commit", "-qm", "main update")
        base = git(project, "rev-parse", "HEAD")
        _, second = await _turn(owner, team, "请再补一行", topic, replyTo=receipt,
                                action="继续这件工作。只修改" if absorbed == "squash" else "请修改")
        assert second["issueId"] == first["issueId"]
        assert second["revision"] == 2 and len(Board(team.root).issues()) == 1
        assert len(native.calls) == 2
        last = native.calls[-1]
        assert last.working["issueId"] == first["issueId"] and last.working["state"] == "in_progress"
        assert last.initial == text and not last.resumed
        delivery = TaskLedger(team.root).load(last.task).collaboration["delivery"]
        assert delivery["base"] == base and delivery["continues"] == initial["branch"]
        assert git(project, "show", delivery["head"] + ":app.txt") == text + "change 2"
        assert git(project, "diff", "--name-only", base, delivery["head"]) == "app.txt"
        assert (await owner.get(route)).json()["channelDispatch"]["revision"] == 2
