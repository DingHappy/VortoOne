"""双 harness 协作流的后台执行与「等额度恢复后接着做」：挂起、检查点、到点唤醒、换引擎、取消、重启对账。"""
import asyncio
import time
from pathlib import Path

import pytest

from src.agents import dual_pipeline_jobs as jobs
from src.agents import harness_registry as hr
from src.agents import harness_review as hrev
from src.agents import harness_routing, team_engines
from src.agents.backends.acp import AcpResult
from tests.unit.test_dual_pipeline_delivery import _git, _repo

WRONG = "def add(a, b):\n    return a * b\n"
RIGHT = "def add(a, b):\n    return a + b\n"


@pytest.fixture
def env(monkeypatch, tmp_path, isolated_personal_codex_git):
    repo = _repo(tmp_path / "repo")
    home = tmp_path / "home"
    home.mkdir()
    reviews = []

    async def inspect(hid):
        if hid not in {"codex", "claude-code", "opencode"}:
            return None
        return {"id": hid, "name": hid, "installed": True, "ready": True, "status": "ready"}

    async def review(hid, prompt, **_kw):
        reviews.append(hid)
        return {"harnessId": hid, "ok": True, "text": "推荐合入", "error": None}

    monkeypatch.setattr(hr, "inspect_harness", inspect)
    monkeypatch.setattr(hrev, "run_harness_turn", review)
    monkeypatch.setattr(jobs, "_repo_root", lambda _project: str(repo))
    return {"repo": repo, "home": str(home), "reviews": reviews}


def _builder(monkeypatch, script):
    """script：每次调用对应一步，("limit", 先写的内容) 表示写一半后额度用完，("write", 内容) 表示写完。"""
    prompts = []

    async def run_developer(engine, model, prompt, *, workdir, **_kw):
        prompts.append((engine, prompt))
        action, body = script[min(len(prompts), len(script)) - 1]
        if body is not None:
            (Path(workdir) / "calc.py").write_text(body, encoding="utf-8")
        if action == "limit":
            return AcpResult(error=f"{engine} 的订阅额度用完了，等额度恢复后再交给它", rate_limited=True)
        return AcpResult(text=f"{engine} 改好了")

    monkeypatch.setattr(team_engines, "run_developer", run_developer)
    return prompts


def _passes(path, cmd):
    good = "a + b" in (Path(path) / "calc.py").read_text(encoding="utf-8")
    return {"ok": good, "output": "1 passed" if good else "1 failed", "cmd": " ".join(cmd)}


async def _start(env, builder="codex", reviewer="claude-code"):
    return await hrev.run_dual_harness_pipeline(
        str(env["repo"]), "修好 add", builder, reviewer, workspace_root=env["home"], project_name="Demo",
        run_tests=_passes)


async def _resume(env, run_id, **kw):
    record = await jobs.resume(env["home"], run_id, run_tests=_passes, **kw)
    await jobs._tasks[run_id]
    return record


def _record(env, run_id):
    return harness_routing.get_pipeline_run(env["home"], run_id)


def _worktrees(repo):
    path = Path(repo) / ".vortoone" / "worktrees"
    return [p.name for p in path.iterdir()] if path.is_dir() else []


def test_builder_out_of_quota_mid_run_waits_and_resumes_from_its_half_done_changes(monkeypatch, env):
    prompts = _builder(monkeypatch, [("limit", "def add(a, b):\n    return a + b  # 写到一半\n"), ("write", None)])

    async def scenario():
        waiting = await _start(env)
        assert waiting["stage"] == "waiting_quota" and waiting["ok"] is False
        assert waiting["waiting"]["harnessId"] == "codex" and waiting["waiting"]["phase"] == "build"
        assert waiting["waiting"]["resumeAt"] > time.time()
        record = _record(env, waiting["runId"])
        assert record["stage"] == "waiting_quota" and record["attempts"] == 0     # 没做成的一轮不计数
        assert _worktrees(env["repo"]) == []                                       # 副本不跨等待保留
        checkpoint = Path(env["home"]) / ".vortoone" / "dual_pipeline" / f"{waiting['runId']}.diff"
        assert "写到一半" in checkpoint.read_text(encoding="utf-8")
        assert env["reviews"] == []

        done = await _resume(env, waiting["runId"])
        assert done["stage"] == "preparing"
        final = _record(env, waiting["runId"])
        assert final["stage"] == "done" and final["verified"] is True and final["attempts"] == 1
        assert "接着做" in prompts[1][1] and "恢复了上次做到一半的改动" in prompts[1][1]
        assert "写到一半" in _git(env["repo"], "show", f"{final['branch']}:calc.py").stdout   # 接着上次的改动做
        assert env["reviews"] == ["claude-code"]
        assert not checkpoint.exists()
        assert "lastWaiting" in final and final.get("waiting") is None

    asyncio.run(scenario())


def test_switching_to_another_builder_continues_in_the_same_run(monkeypatch, env):
    prompts = _builder(monkeypatch, [("limit", None), ("write", RIGHT)])

    async def scenario():
        waiting = await _start(env)
        await _resume(env, waiting["runId"], builder_harness_id="claude-code")
        final = _record(env, waiting["runId"])
        assert final["stage"] == "done" and final["builderHarnessId"] == "claude-code"
        assert [engine for engine, _ in prompts] == ["codex", "claude-code"]
        assert "还没来得及改动项目文件" in prompts[1][1]

    asyncio.run(scenario())


def test_reviewer_out_of_quota_waits_in_the_review_phase_and_does_not_rebuild(monkeypatch, env):
    prompts = _builder(monkeypatch, [("write", RIGHT)])
    calls = []

    async def limited_review(hid, prompt, **_kw):
        calls.append(hid)
        if hid == "claude-code":
            return {"harnessId": hid, "ok": False, "text": "", "error": "rate limit", "rateLimited": True}
        return {"harnessId": hid, "ok": True, "text": "推荐合入", "error": None}

    monkeypatch.setattr(hrev, "run_harness_turn", limited_review)

    async def scenario():
        waiting = await _start(env)
        assert waiting["stage"] == "waiting_quota" and waiting["waiting"]["phase"] == "review"
        assert waiting["branch"]                                   # 代码已经落到交付分支
        await _resume(env, waiting["runId"], reviewer_harness_id="opencode")
        final = _record(env, waiting["runId"])
        assert final["stage"] == "done" and final["reviewOk"] is True and final["reviewerHarnessId"] == "opencode"
        assert len(prompts) == 1                                   # 只补审查，不重写代码
        assert calls == ["claude-code", "opencode"]

    asyncio.run(scenario())


def test_wake_checks_the_quota_first_then_resumes_when_it_has_recovered(monkeypatch, env):
    _builder(monkeypatch, [("limit", None), ("write", RIGHT)])
    blocked = {"value": "codex 的订阅额度用完了"}
    monkeypatch.setattr("src.agents.harness_quotas.harness_block_reason", lambda *a, **k: blocked["value"])
    estimates = iter([1800, 5400])                              # 进入等待时估 30 分钟，醒来后台账说还要更久
    monkeypatch.setattr("src.agents.harness_quotas.estimate_resume_at",
                        lambda *a, **k: time.time() + next(estimates))

    async def scenario():
        waiting = await _start(env)
        run_id = waiting["runId"]
        record = _record(env, run_id)

        await jobs._wake_one(env["home"], record)                  # 还没恢复：往后推，不动手
        later = _record(env, run_id)
        assert later["stage"] == "waiting_quota" and later["waiting"]["resumeAt"] > record["waiting"]["resumeAt"]

        blocked["value"] = ""
        monkeypatch.setattr(jobs, "resume", _auto_resume_with(env))
        await jobs._wake_one(env["home"], later)
        await jobs._tasks[run_id]
        assert _record(env, run_id)["stage"] == "done"

    asyncio.run(scenario())


def _auto_resume_with(env):
    original = jobs.resume

    async def resume(root, run_id, **kw):
        return await original(root, run_id, run_tests=_passes, **kw)

    return resume


def test_waiting_more_than_a_day_stops_and_keeps_the_changes(monkeypatch, env):
    _builder(monkeypatch, [("limit", RIGHT)])
    monkeypatch.setattr("src.agents.harness_quotas.harness_block_reason", lambda *a, **k: "额度用完了")

    async def scenario():
        waiting = await _start(env)
        record = _record(env, waiting["runId"])
        record["waiting"]["deadline"] = int(time.time()) - 1
        await jobs._wake_one(env["home"], record)
        final = _record(env, waiting["runId"])
        assert final["stage"] == "interrupted" and "24 小时" in final["error"]
        assert (Path(env["home"]) / ".vortoone" / "dual_pipeline" / f"{waiting['runId']}.diff").exists()

    asyncio.run(scenario())


def test_cancel_drops_the_checkpoint_and_finished_runs_cannot_be_cancelled_or_resumed(monkeypatch, env):
    _builder(monkeypatch, [("limit", RIGHT)])

    async def scenario():
        waiting = await _start(env)
        run_id = waiting["runId"]
        cancelled = jobs.cancel(env["home"], run_id)
        assert cancelled["stage"] == "cancelled"
        assert not (Path(env["home"]) / ".vortoone" / "dual_pipeline" / f"{run_id}.diff").exists()
        with pytest.raises(ValueError):
            jobs.cancel(env["home"], run_id)
        with pytest.raises(ValueError, match="不能接着做"):
            await jobs.resume(env["home"], run_id)

    asyncio.run(scenario())


def test_cancelling_a_running_pipeline_stops_the_background_task(monkeypatch, env):
    state = {}

    async def slow_builder(engine, model, prompt, *, workdir, **_kw):
        (Path(workdir) / "calc.py").write_text(RIGHT, encoding="utf-8")
        state["gate"].set()
        await asyncio.sleep(60)
        return AcpResult(text="不该走到这里")

    monkeypatch.setattr(team_engines, "run_developer", slow_builder)

    async def scenario():
        state["gate"] = asyncio.Event()
        run = await hrev.start_dual_pipeline(str(env["repo"]), "修好 add", "codex", "claude-code",
                                             workspace_root=env["home"], project_name="Demo", run_tests=_passes)
        jobs.spawn(env["home"], run.run_id, hrev.drive_dual_pipeline(run))
        await state["gate"].wait()
        task = jobs._tasks[run.run_id]
        jobs.cancel(env["home"], run.run_id)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _record(env, run.run_id)["stage"] == "cancelled"
        assert _worktrees(env["repo"]) == []
        assert not (Path(env["home"]) / ".vortoone" / "dual_pipeline" / f"{run.run_id}.diff").exists()

    asyncio.run(scenario())


def test_restart_marks_running_runs_interrupted_and_saves_their_half_done_changes(monkeypatch, env):
    from src.agents import team_delivery

    async def scenario():
        run = await hrev.start_dual_pipeline(str(env["repo"]), "修好 add", "codex", "claude-code",
                                             workspace_root=env["home"], project_name="Demo")
        harness_routing.update_pipeline_run(env["home"], run.run_id, stage="building")
        path = team_delivery.prepare(str(env["repo"]), run.child_id, 1, run_hooks=False)
        (path / "calc.py").write_text("def add(a, b):\n    return a + b  # 重启前写的\n", encoding="utf-8")
        return run

    run = asyncio.run(scenario())               # 模拟进程在编码中途退出：副本还在、记录停在 building

    assert jobs.recover(env["home"]) == 1
    record = _record(env, run.run_id)
    assert record["stage"] == "interrupted" and "接着做" in record["error"]
    assert _worktrees(env["repo"]) == []
    checkpoint = Path(env["home"]) / ".vortoone" / "dual_pipeline" / f"{run.run_id}.diff"
    assert "重启前写的" in checkpoint.read_text(encoding="utf-8")

    prompts = _builder(monkeypatch, [("write", None)])
    asyncio.run(_resume(env, run.run_id))
    final = _record(env, run.run_id)
    assert final["stage"] == "done"
    assert "重启前写的" in _git(env["repo"], "show", f"{final['branch']}:calc.py").stdout
    assert "恢复了上次做到一半的改动" in prompts[0][1]


def test_waiting_and_running_runs_survive_history_trimming(env):
    for _ in range(harness_routing._MAX_RUNS + 5):
        harness_routing.create_pipeline_run(env["home"], project="Demo", task="t", focus="",
                                            builder_harness_id="codex", reviewer_harness_id="claude-code")
    waiting = harness_routing.list_pipeline_runs(env["home"], limit=50)[-1]
    harness_routing.update_pipeline_run(env["home"], waiting["id"], stage="waiting_quota")
    for _ in range(harness_routing._MAX_RUNS):
        rec = harness_routing.create_pipeline_run(env["home"], project="Demo", task="t", focus="",
                                                  builder_harness_id="codex", reviewer_harness_id="claude-code")
        harness_routing.update_pipeline_run(env["home"], rec["id"], stage="done")
    assert harness_routing.get_pipeline_run(env["home"], waiting["id"])["stage"] == "waiting_quota"


def test_endpoints_start_in_background_resume_with_another_engine_and_cancel(monkeypatch, tmp_path, env):
    from fastapi.testclient import TestClient

    from src.web import app_views
    from src.web.server import app

    monkeypatch.chdir(env["home"])
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-jobs-token")
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(tmp_path / "resident_projects.json"))
    org = app_views.home_id(env["home"])
    base = f"/api/app/organizations/{org}/projects/Demo"
    owner = {"Authorization": "Bearer owner-jobs-token", "Origin": "http://testserver"}
    spawned = []

    def fake_spawn(root, run_id, coro):
        spawned.append(run_id)
        coro.close()                          # 后台执行在别的用例里测；这里只看接口的认领与校验

    monkeypatch.setattr(jobs, "spawn", fake_spawn)
    client = TestClient(app)
    assert client.post(f"/api/app/organizations/{org}/projects", headers=owner,
                       json={"name": "Demo", "repoRoot": str(env["repo"])}).status_code == 200

    started = client.post(f"{base}/dual-pipeline", headers=owner, json={
        "task": "修好 add", "builderHarnessId": "codex", "reviewerHarnessId": "claude-code", "background": True})
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["accepted"] is True and body["stage"] == "preparing" and spawned == [body["runId"]]
    run_id = body["runId"]

    harness_routing.update_pipeline_run(env["home"], run_id, stage="waiting_quota", phase="build",
                                        waiting={"harnessId": "codex", "phase": "build", "resumeAt": 0})
    # 换的引擎额度也用完了：拒绝并说清楚
    monkeypatch.setattr("src.agents.harness_quotas.harness_block_reason",
                        lambda root, hid, name="", **_: f"{name} 的订阅额度用完了" if hid == "opencode" else "")
    refused = client.post(f"{base}/dual-pipelines/{run_id}/resume", headers=owner,
                          json={"builderHarnessId": "opencode"})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "harness_rate_limited"

    resumed = client.post(f"{base}/dual-pipelines/{run_id}/resume", headers=owner,
                          json={"builderHarnessId": "claude-code"})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["run"]["builderHarnessId"] == "claude-code" and spawned[-1] == run_id
    assert _record(env, run_id)["stage"] == "preparing"
    again = client.post(f"{base}/dual-pipelines/{run_id}/resume", headers=owner, json={})
    assert again.status_code == 409 and again.json()["error"]["code"] == "pipeline_not_resumable"

    assert client.post(f"/api/app/organizations/{org}/projects/Other/dual-pipelines/{run_id}/cancel",
                       headers=owner).status_code == 404                 # 记录不属于这个项目
    no_origin = {"Authorization": "Bearer owner-jobs-token"}
    assert client.post(f"{base}/dual-pipelines/{run_id}/cancel", headers=no_origin).status_code == 403
    cancelled = client.post(f"{base}/dual-pipelines/{run_id}/cancel", headers=owner)
    assert cancelled.status_code == 200 and cancelled.json()["run"]["stage"] == "cancelled"
    assert client.post(f"{base}/dual-pipelines/{run_id}/cancel", headers=owner).status_code == 409
