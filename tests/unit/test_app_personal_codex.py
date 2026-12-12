"""Personal Codex creation and chatting through the normal Desktop API."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.agents import external_workers
from src.agents.staff import execute_staff
from tests.unit.test_app_staff import _finish, home  # noqa: F401 - reuse the authenticated Desktop fixture

THREAD_ID = "01914290-2069-7800-a000-7a997b48d17b"


@pytest.fixture
def local_client(home):
    return TestClient(home["client"].app, base_url="http://127.0.0.1", client=("127.0.0.1", 49152),
                      headers={"Authorization": home["client"].headers["Authorization"]})


@pytest.mark.parametrize("legacy", [False, True])
async def test_owner_retries_the_original_busy_codex_message_once(home, local_client, monkeypatch, legacy):
    from src.web import app_views

    base, pool, service = (home[key] for key in ("base", "pool", "service"))
    reason = ("专员执行失败：ValueError: 这段会话已在另一个 Codex 窗口打开。关闭该会话后再试"
              if legacy else external_workers.PERSONAL_CODEX_SESSION_BUSY_MESSAGE)
    calls = []

    async def codex(prompt, cwd, *, write, **kwargs):
        assert not write
        calls.append((prompt, kwargs["resume_session_id"]))
        if len(calls) == 2:
            return external_workers.WorkerRun("codex", error=reason, failure_code="session_busy", exit_code=1)
        return external_workers.WorkerRun("codex", final_text="已答复", session_id=THREAD_ID, exit_code=0)

    monkeypatch.setattr(pool, "is_active", lambda task_id: task_id in pool.jobs, raising=False)
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")
    monkeypatch.setattr(external_workers, "run_personal_codex", codex)
    service.execute = lambda task, work, role, member, check: execute_staff(
        service.root, task, work, role, member, check)
    agent = local_client.post(f"{base}/personal-codex-agent",
                              json={"name": "Codex Retry", "handle": "codex-retry"}).json()
    channel = local_client.post(f"{base}/dms", json={"agentId": agent["id"]}).json()["channelId"]
    messages = f"{base}/channels/{channel}/messages"
    sent = local_client.post(messages, json={"body": "记住当前会话"})
    assert sent.status_code == 200, sent.text
    first_id, = pool.jobs
    await _finish(pool, first_id)
    pool.jobs.pop(first_id)

    sent = local_client.post(messages, json={"body": "请复述这句测试消息"})
    assert sent.status_code == 200, sent.text
    task_id, = pool.jobs
    with pytest.raises(ValueError) as failure:
        await _finish(pool, task_id)
    pool.jobs.pop(task_id)[1]["on_failure"](failure.value)
    message_id = sent.json()["id"]
    path = f"{base}/messages/{message_id}/answer-now"

    def attempts():
        rows = local_client.get(messages).json()["messages"]
        return [row for row in rows if row["id"] == message_id or row["agentRunId"] == task_id]

    before = attempts()
    failed_snapshot = app_views.member_conversation(service.root, "codex-retry")
    assert before[0]["receipts"] == {
        "seenBy": [agent["id"]], "pickedBy": [agent["id"]],
        "handled": [{"agentId": agent["id"], "runId": task_id, "status": "failed"}],
    }
    failed_reply = before[-1]
    assert failed_reply["body"].startswith("这件事没有完成")
    assert home["client"].post(path, json={}).status_code == 409
    assert not pool.jobs
    retried = local_client.post(path, json={})
    expected = {"runs": [{"runId": task_id, "agentId": agent["id"]}]}
    assert retried.status_code == 200, retried.text
    assert retried.json() == expected
    registered = pool.jobs[task_id]
    assert local_client.post(path, json={}).json() == expected
    assert pool.jobs == {task_id: registered}
    pending = attempts()
    assert pending[0]["receipts"]["handled"][0]["status"] == "queued"
    assert [item["id"] for item in pending] == [item["id"] for item in before]

    await _finish(pool, task_id)
    pool.jobs.pop(task_id)
    assert calls[2] == calls[1] and calls[2][1] == THREAD_ID
    assert local_client.post(path, json={}).json() == expected and not pool.jobs
    after = attempts()
    assert after[0]["receipts"]["handled"][0]["status"] == "done"
    assert [item["id"] for item in after[:-1]] == [item["id"] for item in before]
    assert after[-1]["body"] == "已答复" and after[-1]["id"] != failed_reply["id"]
    if not legacy:
        await _assert_watcher_updates_retry_receipt(
            monkeypatch, service.root, message_id, task_id, failed_snapshot,
            app_views.member_conversation(service.root, "codex-retry"))


async def _assert_watcher_updates_retry_receipt(monkeypatch, root, message_id, task_id, failed, done):
    import asyncio

    from src.web import app_staff

    # No poll observes the queued/running attempt: the next snapshot is already terminal.
    snapshots = iter((failed, done))
    monkeypatch.setattr(app_staff.views, "member_conversation", lambda *_: next(snapshots, done))
    phases = []
    reply_seen = asyncio.Event()

    class Socket:
        async def send_json(self, frame):
            event = frame["event"]
            if event["type"] == "message.created" and event["messageId"] == message_id:
                phases.append(event["message"]["receipts"]["handled"][0]["status"])
            if event["type"] == "message.created" and event["message"]["agentRunId"] == task_id \
                    and event["message"]["body"] == "已答复":
                reply_seen.set()

    watcher = asyncio.create_task(app_staff.watch(Socket(), root, "codex-retry", interval=0))
    try:
        await asyncio.wait_for(reply_seen.wait(), timeout=2)
    finally:
        watcher.cancel()
        with pytest.raises(asyncio.CancelledError):
            await watcher
    assert phases == ["failed", "done"]


async def test_private_codex_only_uses_bound_uploads_and_sends_only_city_to_weather(home, local_client, monkeypatch):
    base, pool, service = (home[key] for key in ("base", "pool", "service"))
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")
    prompts, weather_calls = [], []

    async def weather(prompt):
        weather_calls.append(prompt)
        return "宁波预报样例 · 12 °C · Open-Meteo" if prompt == "宁波明天天气" else None

    async def codex(prompt, cwd, *, write, **kwargs):
        assert not write and not any(Path(cwd).iterdir())
        prompts.append((prompt, kwargs["resume_session_id"]))
        return external_workers.WorkerRun("codex", final_text="验收已读",
                                          session_id=THREAD_ID, exit_code=0)

    monkeypatch.setattr("src.agents.personal_codex_weather.personal_codex_weather", weather)
    monkeypatch.setattr(external_workers, "run_personal_codex", codex)
    service.execute = lambda task, work, role, member, check: execute_staff(
        service.root, task, work, role, member, check)

    def create(handle):
        answer = local_client.post(f"{base}/personal-codex-agent", json={"name": handle, "handle": handle})
        assert answer.status_code == 200, answer.text
        agent = answer.json()["id"]
        dm = local_client.post(f"{base}/dms", json={"agentId": agent}).json()["channelId"]
        return f"{base}/personal-codex-agent/{agent}/attachments", f"{base}/channels/{dm}/messages"

    upload, messages = create("codex-attachments")
    _, other_dm = create("other-codex")
    file = {"file": ("resume.txt", "合成简历片段 TEST-RESUME-ONE".encode(), "text/plain")}
    assert home["client"].post(upload, files=file).status_code == 403
    generic = local_client.post(f"{base}/artifacts/files", files=file)
    assert generic.status_code == 201, generic.text
    rejected = local_client.post(messages, json={"body": "读一下", "attachments": [generic.json()["id"]]})
    assert rejected.status_code == 409 and "重新在这个个人 Codex 私聊上传" in rejected.text and not pool.jobs

    uploaded = local_client.post(upload, files=file)
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.headers["cache-control"] == "no-store"
    file_id = uploaded.json()["id"]
    assert local_client.post(other_dm, json={"body": "读一下", "attachments": [file_id]}).status_code == 409
    assert home["client"].post(messages, json={"body": "读一下", "attachments": [file_id]}).status_code == 403
    body = {"body": "", "attachments": [file_id], "clientId": "first-attachment"}
    sent = local_client.post(messages, json=body)
    assert sent.status_code == 200, sent.text
    assert sent.json()["body"] == ""
    expected = [{"id": file_id, "version": 1, "title": "resume.txt"}]
    assert sent.json()["meta"]["artifacts"] == expected
    assert local_client.post(messages, json=body).json()["id"] == sent.json()["id"]
    first, = pool.jobs

    # A later Drive edit to this artifact is not part of the user's original grant.
    newer = local_client.post(f"{base}/artifacts/{file_id}/files",
                              files={"file": ("resume.txt", b"OTHER-DATA-NEW-VERSION", "text/plain")})
    assert newer.status_code == 201, newer.text
    await _finish(pool, first)
    assert len(prompts) == 1
    assert "TEST-RESUME-ONE" in prompts[0][0] and "OTHER-DATA-NEW-VERSION" not in prompts[0][0]
    assert "TEST-RESUME-ONE" not in weather_calls[0]
    history = local_client.get(messages).json()["messages"]
    assert next(item for item in history if item["id"] == sent.json()["id"])["meta"]["artifacts"] == expected
    task = service.collaboration("sid-owner").get(first)
    assert "TEST-RESUME-ONE" not in repr(task.collaboration["dispatch"])

    followup = local_client.post(messages, json={"body": "宁波明天天气"})
    assert followup.status_code == 200, followup.text
    second, = set(pool.jobs) - {first}
    await _finish(pool, second)
    assert weather_calls[-1] == "宁波明天天气"
    assert ("Open-Meteo" in prompts[-1][0] and "TEST-RESUME-ONE" not in prompts[-1][0]
            and prompts[-1][1] == THREAD_ID)


async def test_personal_codex_answers_in_its_private_chat_without_a_workspace_key(home, local_client, monkeypatch):
    client = local_client
    base, pool, service = (home[key] for key in ("base", "pool", "service"))
    monkeypatch.setattr("src.web.app_views.model_connected", lambda: False)
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")
    models = [{"id": "fixture-codex-model", "label": "Fixture Codex Model", "efforts": ["low", "high"],
               "defaultEffort": "low"}]
    monkeypatch.setattr(external_workers, "personal_codex_models", lambda: models)
    quota = {"windows": [{"durationMinutes": 300, "remainingPercent": 25, "resetsAt": 1796171867}]}
    monkeypatch.setattr("src.agents.personal_codex_usage.personal_codex_usage", lambda: quota)
    received = []

    async def fake_codex(prompt, cwd, *, write, **kwargs):
        assert not write and list(Path(cwd).iterdir()) == []
        assert kwargs["execution_ref"].backend_id == "codex" and kwargs["persist_session"]
        received.append((prompt, cwd, kwargs["resume_session_id"], kwargs["model"], kwargs["reasoning_effort"]))
        return external_workers.WorkerRun("codex", final_text="收到来自 Codex 的回复",
                                          session_id=THREAD_ID, exit_code=0)

    monkeypatch.setattr(external_workers, "run_personal_codex", fake_codex)
    service.execute = lambda task, work, role, member, check: execute_staff(
        service.root, task, work, role, member, check)

    status = client.get(f"{base}/personal-codex-agent")
    assert status.status_code == 200 and status.json()["status"] == "ready"
    assert status.headers["cache-control"] == "no-store"
    created = client.post(f"{base}/personal-codex-agent", json={"name": "我的 Codex", "handle": "codex-mine"})
    assert created.status_code == 200, created.text
    agent = created.json()
    assert agent["personalCodex"] is True
    assert agent["audienceMode"] == "owner" and agent["brain"]["kind"] == "codex"
    codex_base = f"{base}/personal-codex-agent/{agent['id']}"
    assert client.get(f"{codex_base}/session").json() == {"threadId": None, "running": False}
    assert client.get(f"{codex_base}/model").json() == {"model": "", "effort": "", "models": models}
    assert home["client"].get(f"{codex_base}/session").status_code == 403
    assert home["client"].put(f"{codex_base}/model", json={"model": models[0]["id"]}).status_code == 403
    assert home["client"].get(f"{codex_base}/usage").status_code == 403
    usage = client.get(f"{codex_base}/usage")
    assert usage.json() == quota and usage.headers["cache-control"] == "no-store"

    ai_status = client.get(f"{base}/ai-status").json()
    assert ai_status["any"] is True and ai_status["apiKey"] is False
    assert {"agentId": agent["id"], "state": "ready"} in ai_status["agents"]
    channel = client.post(f"{base}/dms", json={"agentId": agent["id"]}).json()["channelId"]
    sent = client.post(f"{base}/channels/{channel}/messages", json={"body": "回复一个确认词"})
    assert sent.status_code == 200, sent.text
    task_id, = pool.jobs
    await _finish(pool, task_id)
    assert len(received) == 1 and "回复一个确认词" in received[0][0]
    assert received[0][2:] == (None, "", "")
    session = client.get(f"{codex_base}/session")
    assert session.json() == {"threadId": THREAD_ID, "running": False}
    assert session.headers["cache-control"] == "no-store"
    history = client.get(f"{base}/channels/{channel}/messages").json()["messages"]
    assert [message["body"] for message in history] == ["回复一个确认词", "收到来自 Codex 的回复"]
    assert client.put(f"{codex_base}/model", json={"model": "mimo-test"}).status_code == 422
    chosen = models[0]["id"]
    assert client.put(f"{codex_base}/model", json={"model": chosen, "effort": "xhigh"}).status_code == 422
    assert client.put(f"{codex_base}/model", json={"model": "", "effort": "high"}).status_code == 422
    updated = client.put(f"{codex_base}/model", json={"model": chosen, "effort": "high"})
    assert updated.json() == {"model": chosen, "effort": "high", "models": models}
    sent = client.post(f"{base}/channels/{channel}/messages", json={"body": "接着刚才的问题"})
    assert sent.status_code == 200, sent.text
    next_id, = set(pool.jobs) - {task_id}
    await _finish(pool, next_id)
    assert len(received) == 2
    prompt, cwd, prior, model, effort = received[1]
    assert "接着刚才的问题" in prompt and "回复一个确认词" not in prompt
    assert (cwd, prior, model, effort) == (received[0][1], THREAD_ID, chosen, "high")
    assert client.get(f"{codex_base}/session").json()["threadId"] == THREAD_ID


@pytest.mark.parametrize("legacy", [False, True])
async def test_same_second_codex_failure_stays_after_its_request_and_shows_the_reason(
        home, local_client, monkeypatch, legacy):
    from types import SimpleNamespace
    from src.web import app_staff, app_views
    from src.workflow.staff.conversations import StaffConversations
    from src.workflow.tasks.tasks import TaskLedger

    base, pool, service = (home[key] for key in ("base", "pool", "service"))
    member_id = "codex-errors"
    # Force UUID ordering to disagree with the actual request/reply order.
    request_id = next(f"{n:032x}" for n in range(100) if (
        app_views.message_id(StaffConversations.request_task_id(member_id, f"{n:032x}"), "user")
        > app_views.message_id(StaffConversations.request_task_id(member_id, f"{n:032x}"), "assistant")
    ))
    monkeypatch.setattr(app_staff, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=request_id)))
    monkeypatch.setattr("src.workflow.tasks.tasks._now", lambda: "2026-11-29T09:06:05+00:00")
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")
    reason = "这段会话已在另一个 Codex 窗口打开。关闭该会话后再试"

    async def fake_codex(*args, **kwargs):
        return external_workers.WorkerRun("codex", error=reason, failure_code="session_busy", exit_code=1)

    monkeypatch.setattr(external_workers, "run_personal_codex", fake_codex)
    service.execute = lambda task, work, role, member, check: execute_staff(
        service.root, task, work, role, member, check)
    agent = local_client.post(f"{base}/personal-codex-agent",
                              json={"name": "Codex Errors", "handle": member_id}).json()
    channel = local_client.post(f"{base}/dms", json={"agentId": agent["id"]}).json()["channelId"]
    path = f"{base}/channels/{channel}/messages"
    posted = local_client.post(path, json={"body": "继续原对话"}).json()
    task_id, = pool.jobs

    with pytest.raises(ValueError, match="另一个 Codex 窗口") as failure:
        await _finish(pool, task_id)
    if legacy:
        service.collaboration("sid-owner").abort(task_id, 1, error=f"专员执行失败：ValueError: {reason}")
    else:
        pool.jobs[task_id][1]["on_failure"](failure.value)
    ledger = TaskLedger(service.root)
    assert ledger.load(task_id).error == (f"专员执行失败：ValueError: {reason}" if legacy else reason)
    persisted = ledger._path(task_id)
    original = persisted.read_bytes()
    rows = local_client.get(path).json()["messages"]
    assert persisted.read_bytes() == original
    request, receipt = rows
    assert request["id"] == posted["id"] and request["sequence"] == posted["sequence"]
    assert request["createdAt"] == receipt["createdAt"] and request["id"] > receipt["id"]
    assert request["sequence"] < receipt["sequence"]
    assert [row["body"] for row in rows] == ["继续原对话", "这件事没有完成：" + reason]


def test_personal_codex_creation_does_not_fall_back_or_accept_a_path(home, local_client, monkeypatch):
    client, base = local_client, home["base"]
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "signed_out")
    before = client.get(f"{base}/agents").json()
    refused = client.post(f"{base}/personal-codex-agent", json={"name": "Codex", "handle": "signed-out"})
    assert refused.status_code == 422 and "ChatGPT" in refused.json()["error"]["message"]
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")
    refused = client.post(f"{base}/personal-codex-agent",
                          json={"name": "Codex", "handle": "arbitrary", "project": "/unregistered"})
    assert refused.status_code == 422
    assert client.get(f"{base}/agents").json() == before


def test_local_codex_version_filters_diagnostics_and_refreshes(home, local_client, monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    cli = tmp_path / "private-install"
    monkeypatch.setattr("src.workflow.workbench.resident_projects.load_resident_projects", lambda: [])
    cli.touch()
    monkeypatch.setattr(external_workers, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(external_workers, "worker_home", lambda: None)
    monkeypatch.setattr(external_workers, "codex_home", lambda: tmp_path)
    monkeypatch.setattr(external_workers, "_personal_codex_binary", lambda: str(cli))
    monkeypatch.setattr(external_workers, "_personal_codex_cached_status", None)
    monkeypatch.setattr(external_workers, "_personal_codex_cached_models", None)
    outputs = iter([b"codex-cli 0.171.0", b"codex-cli 0.172.0\nprivate-output"])

    def check(argv, cwd, env):
        assert argv == [str(cli), "--version"]
        return subprocess.CompletedProcess(argv, 0, next(outputs), b"private-diagnostic")

    monkeypatch.setattr(external_workers, "_personal_codex_check", check)
    path = f"{home['base']}/personal-codex-agent"
    assert home["client"].get(path + "?refresh=true").status_code == 403
    result = local_client.get(path)
    assert result.headers["cache-control"] == "no-store"
    assert result.json() == {"status": "unsupported", "version": "0.171.0", "projects": []}
    assert local_client.get(path + "?refresh=true").json() == {"status": "unsupported", "projects": []}


def test_remote_owner_cannot_connect_the_hosts_codex_login(home, local_client, monkeypatch):
    def unexpected_probe():
        raise AssertionError("remote requests cannot inspect the Codex login")

    monkeypatch.setattr(external_workers, "personal_codex_status", unexpected_probe)
    path = f"{home['base']}/personal-codex-agent"
    assert home["client"].get(path).status_code == 403
    relayed = {"X-Forwarded-For": "192.0.2.5"}
    assert local_client.get(path, headers=relayed).status_code == 403
    assert local_client.post(path, headers=relayed, json={"name": "Codex", "handle": "remote"}).status_code == 403


@pytest.mark.usefixtures("isolated_personal_codex_git")
async def test_personal_codex_touches_only_the_approved_project_copy(home, local_client, monkeypatch, tmp_path):
    import json
    import subprocess

    def git(path, *args):
        return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()

    project = tmp_path / "approved-project"
    project.mkdir()
    git(project, "init", "-q")
    git(project, "config", "user.name", "Fixture")
    git(project, "config", "user.email", "fixture@example.invalid")
    (project / "app.txt").write_text("original\n")
    git(project, "add", "app.txt")
    git(project, "commit", "-qm", "Fixture")
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"projects": [{"name": "Example", "repo_root": str(project), "port": 8910}]}))
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(registry))
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")

    copies = []

    async def fake_codex(prompt, cwd, *, write, **kwargs):
        copy = Path(cwd)
        assert write and copy != project and kwargs["persist_session"]
        if not copies:
            assert kwargs["resume_session_id"] is None and "更新项目样例" in prompt
            assert (copy / "app.txt").read_text() == "original\n"
            (copy / "app.txt").write_text("updated\n")
        elif len(copies) == 1:
            assert copy == copies[0] and kwargs["resume_session_id"] == THREAD_ID
            assert (copy / "app.txt").read_text() == "updated\n"
            (copy / "app.txt").write_text("followup\n")
        else:
            assert copy == copies[0] and kwargs["resume_session_id"] == THREAD_ID
            assert (copy / "app.txt").read_text() == "followup\n"
            assert git(copy, "status", "--porcelain") == ""
        copies.append(copy)
        return external_workers.WorkerRun("codex", final_text="已修改样例", session_id=THREAD_ID, exit_code=0)

    def unexpected_verify(*_args):
        raise AssertionError("host verification would execute the newly edited code")

    monkeypatch.setattr(external_workers, "run_personal_codex", fake_codex)
    monkeypatch.setattr("src.agents.team_delivery._verify_command", unexpected_verify)
    base, pool, service = (home[key] for key in ("base", "pool", "service"))
    service.execute = lambda task, work, role, member, check: execute_staff(
        service.root, task, work, role, member, check)

    assert local_client.get(f"{base}/personal-codex-agent").json()["projects"] == ["Example"]
    created = local_client.post(f"{base}/personal-codex-agent",
                                json={"name": "Project Codex", "handle": "codex-project", "project": "Example"})
    assert created.status_code == 200, created.text
    channel = local_client.post(f"{base}/dms", json={"agentId": created.json()["id"]}).json()["channelId"]
    sent = local_client.post(f"{base}/channels/{channel}/messages", json={"body": "更新项目样例"})
    assert sent.status_code == 200, sent.text
    task_id, = pool.jobs
    await _finish(pool, task_id)
    task = service.collaboration("sid-owner").get(task_id)
    delivery = task.collaboration["delivery"]
    assert delivery["verified"] is None and delivery["files"] == ["app.txt"]
    assert git(project, "show", f"{delivery['branch']}:app.txt") == "updated"
    sent = local_client.post(f"{base}/channels/{channel}/messages", json={"body": "继续修改项目样例"})
    assert sent.status_code == 200, sent.text
    next_id, = set(pool.jobs) - {task_id}
    await _finish(pool, next_id)
    next_task = service.collaboration("sid-owner").get(next_id)
    next_branch = next_task.collaboration["delivery"]["branch"]
    assert git(project, "show", f"{next_branch}:app.txt") == "followup"
    assert (project / "app.txt").read_text() == "original\n"
    git(project, "merge", "--ff-only", next_branch)
    sent = local_client.post(f"{base}/channels/{channel}/messages", json={"body": "只读核对合并结果"})
    assert sent.status_code == 200, sent.text
    merged_id, = set(pool.jobs) - {task_id, next_id}
    await _finish(pool, merged_id)
    merged_task = service.collaboration("sid-owner").get(merged_id)
    assert merged_task.collaboration["delivery"]["files"] == []
    assert len(copies) == 3

def test_personal_codex_creation_checks_catalog_and_preserves_follow_mode(home, local_client, monkeypatch):
    path = home["base"] + "/personal-codex-agent"
    models = [{"id": "fixture-model", "label": "Fixture", "efforts": ["high", "xhigh"], "defaultEffort": "high"}]
    configured = {"model": "fixture-model", "effort": "xhigh"}
    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")
    monkeypatch.setattr(external_workers, "personal_codex_models", lambda: models)
    monkeypatch.setattr(external_workers, "personal_codex_default", lambda catalog: configured)
    form = {"name": "Alex", "handle": "alex-model"}
    assert home["client"].get(path).status_code == 403
    assert local_client.get(path).json()["cliDefault"] == configured
    for invalid in ({"model": "not-in-catalog"}, {"model": "fixture-model", "effort": "ultra"}, {"effort": "low"}):
        assert local_client.post(path, json={**form, **invalid}).status_code == 422
    response = local_client.post(path, json={**form, **configured})
    assert response.status_code == 200, response.text
    endpoint = f"{path}/{response.json()['id']}/model"
    assert local_client.get(endpoint).json() == {**configured, "models": models, "cliDefault": configured}
    follow = {"model": "", "effort": "high"}
    assert local_client.put(endpoint, json=follow).status_code == 200
    assert local_client.get(endpoint).json() == {**follow, "models": models, "cliDefault": configured}
    assert local_client.put(endpoint, json={"model": ""}).json()["effort"] == ""
