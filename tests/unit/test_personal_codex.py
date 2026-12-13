import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents import external_workers as workers


_SESSION = "01a22682-8efe-72d1-950b-ca8c5c60daad"
_OTHER_SESSION = "01a22682-8efe-72d1-950b-ca8c5c60daae"


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(workers, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(workers, "_personal_codex_cached_status", None)
    monkeypatch.setattr(workers, "_personal_codex_cached_models", None)
    monkeypatch.delenv("VORTOONE_WORKER_HOME", raising=False)
    home, project = tmp_path / "personal-auth", tmp_path / "workspace root" / ".vortoone" / "project"
    home.mkdir()
    project.mkdir(parents=True)
    (tmp_path / "session").write_text(_SESSION, encoding="ascii")
    (tmp_path / "other-session").write_text(_OTHER_SESSION, encoding="ascii")
    monkeypatch.setenv("CODEX_HOME", str(home))
    for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL", "HTTPS_PROXY",
                "GITHUB_TOKEN", "NODE_OPTIONS"):
        monkeypatch.setenv(key, "fixture-do-not-inherit")
    binary = tmp_path / "codex"
    binary.write_text(f"#!{sys.executable}\n" + '''
import json
import os
import sys
from pathlib import Path

argv = sys.argv[1:]
assert "fixture-do-not-inherit" not in os.environ.values()
runtime = Path(__file__).parent
if argv == ["--version"]:
    print("codex-cli 0.172.0")
elif argv[0] == "login":
    assert argv[-1] == "status"
    print((runtime / "status").read_text().strip(), file=sys.stderr)
elif argv == ["debug", "models", "--bundled"]:
    assert os.environ["CODEX_HOME"] == os.getcwd()
    assert Path(os.getcwd()) != runtime / "personal-auth"
    print((runtime / "catalog").read_text())
elif argv[0] == "exec":
    (runtime / "launch").write_text(json.dumps({
        "argv": argv, "stdin": sys.stdin.read(), "cwd": os.getcwd(), "home": os.environ["CODEX_HOME"],
        "team_token": os.environ.get("VORTO_TEAM_MCP_TOKEN"),
    }))
    if (runtime / "missing-rollout").exists():
        session = argv[argv.index("resume") + 1]
        print("fixture-private note: no rollout found for thread id " + session, file=sys.stderr)
        sys.exit(1)
    if (runtime / "active-writer").exists():
        session = (runtime / "session").read_text()
        print("fixture-private note: thread-store conflict: thread " + session + " already has an active writer",
              file=sys.stderr)
        sys.exit(1)
    thread = "synthetic-thread" if "--ephemeral" in argv else (runtime / "session").read_text()
    if not (runtime / "no-thread").exists():
        print(json.dumps({"type": "thread.started", "thread_id": thread}))
    if (runtime / "activities").exists():
        print((runtime / "activities").read_text())
    if (runtime / "only-messages").exists():
        print(json.dumps({"type": "turn.completed", "usage": {"output_tokens": 2}}))
        sys.exit(0)
    print(json.dumps({"type": "item.completed", "item": {"type": "command_execution",
              "command": "fixture-private-command", "aggregated_output": "fixture-sensitive-output", "exit_code": 0}}))
    if (runtime / "quota-error").exists():
        mode = (runtime / "quota-error").read_text()
        error = {"code": "usage_limit_reached", "message": "fixture-private"}
        if mode == "direct":
            print(json.dumps({"type": "turn.failed", "error": error}))
            sys.exit(1)
        if mode.startswith("retry"):
            error = {"message": "429 retrying fixture-private"}
        print(json.dumps({"type": "error", **error}))
        if mode == "pending":
            sys.exit(1)
        if not mode.endswith("recovered"):
            print(json.dumps({"type": "turn.failed", "error": {"message": "fixture-private"}}))
            sys.exit(1)
    if (runtime / "login-error").exists():
        print(json.dumps({"type": "error", "code": "login_required", "message": "fixture-private"}))
        print(json.dumps({"type": "turn.failed", "error": {"message": "fixture-private"}}))
        sys.exit(1)
    if (runtime / "model-error").exists():
        mode = (runtime / "model-error").read_text()
        private = "fixture-private prompt /private/credentials"
        if mode == "stderr":
            print("model_not_found: " + private, file=sys.stderr)
            print(json.dumps({"type": "error", "message": private}))
        else:
            print(json.dumps({"type": "error", "code": "model_not_found", "message": private}))
            if mode == "terminal":
                print(json.dumps({"type": "turn.failed", "error": {"message": private}}))
        if mode != "recovered":
            sys.exit(1)
    if (runtime / "fail").exists():
        print("fixture-sensitive-stderr", file=sys.stderr)
        print(json.dumps({"type": "turn.failed", "error": {"message": "429 fixture-sensitive-error"}}))
        sys.exit(1)
    print(json.dumps({"type": "error", "message": "fixture-sensitive-retry"}))
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Synthetic answer"}}))
    if (runtime / "second-thread").exists():
        print(json.dumps({"type": "thread.started", "thread_id": (runtime / "other-session").read_text()}))
    if (runtime / "incomplete").exists():
        sys.exit(0)
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 6}}))
else:
    sys.exit(70)
''', encoding="utf-8")
    binary.chmod(0o700)
    (tmp_path / "status").write_text("Logged in using ChatGPT", encoding="ascii")
    monkeypatch.setattr(workers, "worker_binary", lambda name: str(binary))
    calls = []

    def isolated(binary, cwd, config, write):
        calls.append((cwd, config, write))
        return True

    monkeypatch.setattr(workers, "_personal_codex_isolated", isolated)
    return SimpleNamespace(root=tmp_path, home=home, project=project, probes=calls)


def test_same_path_cli_upgrade_and_forced_refresh_replace_both_caches(fixture):
    binary = fixture.root / "codex"
    catalog = fixture.root / "catalog"

    def choices(model):
        catalog.write_text(json.dumps({"models": [{"slug": model, "visibility": "list"}]}))

    choices("model-one")
    assert workers.personal_codex_availability() == {"status": "ready", "version": "0.172.0"}
    assert workers.personal_codex_models()[0]["id"] == "model-one"
    replacement = fixture.root / "new-cli"
    replacement.write_text(binary.read_text().replace("0.172.0", "0.177.3"))
    replacement.chmod(0o700)
    replacement.replace(binary)
    choices("model-two")
    assert workers.personal_codex_availability() == {"status": "ready", "version": "0.177.3"}
    assert workers.personal_codex_models()[0]["id"] == "model-two"
    assert len(fixture.probes) == 2

    (fixture.root / "status").write_text("Not logged in")
    choices("model-three")
    assert workers.personal_codex_status() == "ready"
    assert workers.personal_codex_availability(refresh=True) == {"status": "signed_out", "version": "0.177.3"}
    assert workers.personal_codex_models()[0]["id"] == "model-three"
    assert not (fixture.root / "launch").exists()


def test_subscription_status_has_short_cache_and_fails_closed_without_sandbox(fixture, monkeypatch):
    assert workers.personal_codex_status() == "ready"
    assert len(fixture.probes) == 1
    assert workers.personal_codex_status() == "ready"
    assert len(fixture.probes) == 1
    monkeypatch.setattr(workers, "_personal_codex_cached_status", None)
    monkeypatch.setattr(workers, "_personal_codex_isolated", lambda *args: False)
    assert workers.personal_codex_status() == "unsupported"


@pytest.mark.parametrize("status", ["API key configured - sk-demo", "Logged in using access token",
                                     "launch error: Logged in using ChatGPT", "Not logged in"])
async def test_other_authentication_and_unknown_status_never_launch(fixture, status):
    (fixture.root / "status").write_text(status, encoding="ascii")
    assert workers.personal_codex_status() == "signed_out"
    run = await workers.run_personal_codex("fixture only", str(fixture.project), write=True)
    assert not run.started and run.failure_code == "unavailable" and not (fixture.root / "launch").exists()
    assert run.execution_report.error.code == "login_required"
    assert status not in run.error


@pytest.mark.parametrize("write", [False, True])
async def test_subscription_launch_uses_scoped_profile_and_stdin(fixture, write):
    snapshots = []
    events = []
    run = await workers.run_personal_codex("message from fixture --trust", str(fixture.project),
                                          write=write, system="owner prompt", model="gpt-5.4",
                                          on_snapshot=snapshots.append, on_event=events.append)
    assert run.ok and run.final_text == "Synthetic answer" and run.session_id == "synthetic-thread"
    launch = json.loads((fixture.root / "launch").read_text())
    flags = launch["argv"]
    config = [value for flag, value in zip(flags, flags[1:]) if flag == "-c"]
    assert launch["stdin"] == "owner prompt\n\n---\n\nmessage from fixture --trust"
    assert launch["cwd"] == str(fixture.project.resolve()) and launch["home"] == str(fixture.home.resolve())
    assert all(flag in flags for flag in ("--ignore-user-config", "--ignore-rules", "--strict-config", "--ephemeral"))
    assert "message from fixture --trust" not in flags and "--trust" not in flags and "-s" not in flags
    assert 'model_provider="openai"' in config and 'forced_login_method="chatgpt"' in config
    assert 'approval_policy="never"' in config and 'web_search="disabled"' in config and 'mcp_servers={}' in config
    assert 'features.hooks=false' in config and 'features.skip_host_skill_discovery=true' in config
    assert fixture.probes == [(fixture.project.resolve(), flags[flags.index("-c"):flags.index("-m")], write)]
    expected = "write" if write else "read"
    profile = next(value for value in config if value.startswith("permissions."))
    assert f'"{fixture.project.resolve()}"="{expected}"' in profile
    assert f'"{fixture.project.resolve() / ".git"}"="read"' in profile
    assert f'"{fixture.home.resolve()}"="deny"' in profile and 'network={enabled=false}' in profile
    assert f'projects={{{json.dumps(str(fixture.project.resolve()))}={{trust_level="untrusted"}}}}' in config
    assert run.usage == {"input_tokens": 10, "output_tokens": 6}
    assert snapshots[0].state.value == "queued"
    assert any(snapshot.state.value == "running" for snapshot in snapshots[1:-1])
    assert snapshots[-1].state.value == "finished"
    assert snapshots[-1].result.summary == "Synthetic answer"
    assert not any("fixture-private" in repr(event) or "fixture-sensitive" in repr(event) for event in events)


def _messages(fixture, *texts):
    (fixture.root / "activities").write_text("\n".join(json.dumps({
        "type": "item.completed", "item": {"type": "agent_message", "text": text}}) for text in texts))


@pytest.mark.parametrize("consult", [True, False])
async def test_channel_reports_are_optional_private_and_never_an_answer(fixture, consult):
    from src.agents.team_engines import run_cli_developer

    reports, receipts = [], []
    ref = workers.ExecutionRef("codex", "staff-test", "run", task_id="task-channel-test")
    session = SimpleNamespace(execution=SimpleNamespace(ref=ref),
                              remember=lambda thread, **kwargs: receipts.append(thread))
    _messages(fixture, "【VortoOne进展】正在核对资料", "【VortoOne进展】正在核对资料", "【VortoOne进展】正在排查原因",
              "【VortoOne进展】正在整理方案", "【VortoOne进展】正在落实要求", "【VortoOne进展】已定位原因，正在修复",
              "【VortoOne进展】正在核对改动", "【VortoOne进展】未知", "【VortoOne进展】正在核对资料\nfixture-private",
              "fixture-private【VortoOne进展】正在核对资料")
    result = await run_cli_developer("codex", "gpt-5.4", "fixture", timeout=30, child_id=ref.task_id,
        workdir=str(fixture.project), execution_ref=ref, on_snapshot=reports.append,
        personal_codex=True, channel_session=session, consult=consult)
    prompt = json.loads((fixture.root / "launch").read_text())["stdin"]
    assert "【VortoOne进展】正在核对资料" in prompt and ("【VortoOne进展】正在落实要求" in prompt) is not consult
    assert result.text == "Synthetic answer" and not result.error and receipts == [_SESSION]
    before_output = [s for s in reports if s.progress.reported_stage and not s.progress.first_output_at]
    expected = ["checking", "investigating", "planning"]
    assert [s.progress.reported_stage for s in before_output] == (
        expected if consult else [*expected, "implementing", "fixing", "reviewing"])
    assert all(s.result is None for s in before_output)
    assert reports[-1].result.usage.output_tokens == 6
    assert "【VortoOne进展】" not in repr(reports) and "fixture-private" not in repr(reports)


@pytest.mark.parametrize("enabled", [True, False])
async def test_progress_is_reserved_only_for_opted_in_channels(fixture, enabled):
    (fixture.root / "only-messages").touch()
    _messages(fixture, "【VortoOne进展】正在核对资料", "【VortoOne进展】正在核对资料\nfixture-private")
    events = []
    run = await workers.run_personal_codex("fixture", str(fixture.project), write=True,
        persist_session=True, channel_stages=enabled, on_event=events.append)
    assert run.ok and run.usage == {"output_tokens": 2}
    if enabled:
        assert not run.final_text and run.first_output_at is None
        assert "fixture-private" not in repr((events, run))
        assert not any(e.kind == "message" for e in events + run.events)
    else:
        assert run.final_text == "【VortoOne进展】正在核对资料\nfixture-private"
        assert not run.reported_stage


async def test_channel_resume_requires_sealed_home_and_keeps_stages_out_of_the_answer(fixture, monkeypatch):
    from src.agents import codex_work_runtime as native

    runtime = fixture.root.resolve() / "native-account"
    runtime.mkdir(mode=0o700)
    profile = SimpleNamespace(runtime=runtime, thread=_SESSION, identity="login", seal="success")
    options = dict(channel_stages=True, write=True, persist_session=True, resume_session_id=_SESSION,
                   model="gpt-fixture")
    async def send(**overrides):
        return await workers.run_personal_codex("continue", str(fixture.project), **{**options, **overrides})

    monkeypatch.setattr(native, "prepare_runtime", lambda home, cwd: "login")
    monkeypatch.setattr(native, "check_runtime", lambda home, thread, seal: seal == "success")
    assert not (await send()).started
    options["work_profile"] = profile
    assert not (await send(write=False)).started
    assert not (await send(resume_session_id=_OTHER_SESSION)).started
    assert not (await send(channel_stages=False)).started
    assert not (await send(persist_session=False)).started
    profile.identity = "changed"
    assert not (await send()).started
    profile.identity, profile.seal = "login", "changed"
    assert not (await send()).started
    assert not (fixture.root / "launch").exists()
    profile.seal = "success"
    _messages(fixture, "【VortoOne进展】正在核对改动")
    run = await send()
    assert run.session_id == _SESSION and run.ok and run.final_text == "Synthetic answer"
    launch = json.loads((fixture.root / "launch").read_text())
    assert launch["home"] == str(runtime)
    assert launch["argv"][-3:] == ["resume", _SESSION, "-"]
    assert 'cli_auth_credentials_store="file"' in launch["argv"]
    assert launch["cwd"] == str(fixture.project.resolve())
    permissions = next(flag for flag in launch["argv"] if flag.startswith("permissions."))
    for denied in (runtime, fixture.home.resolve()):
        assert f'{json.dumps(str(denied))}="deny"' in permissions


async def test_normal_progress_heading_remains_a_valid_answer(fixture):
    (fixture.root / "only-messages").touch()
    _messages(fixture, "【进展】已按要求整理表格")
    run = await workers.run_personal_codex("fixture", str(fixture.project), write=False,
                                            persist_session=True, channel_stages=True)
    assert run.ok and run.final_text == "【进展】已按要求整理表格" and not run.reported_stage


async def test_identity_change_clears_channel_report(fixture):
    _messages(fixture, "【VortoOne进展】正在整理方案")
    (fixture.root / "second-thread").touch()
    run = await workers.run_personal_codex("fixture", str(fixture.project), write=False,
                                            persist_session=True, channel_stages=True)
    assert run.failure_code == "session_identity" and not run.reported_stage
    assert not run.execution_report.progress.reported_stage


async def test_private_activities_keep_only_display_categories(fixture):
    snapshots, events = [], []
    command = {"type": "command_execution", "command": "rg fixture-private /private/credentials"}
    changes = {"type": "file_change", "changes": [{"path": "/private/credentials"}]}
    (fixture.root / "activities").write_text("\n".join(json.dumps({"type": phase, "item": item})
        for item in (command, changes) for phase in ("item.started", "item.completed")))
    run = await workers.run_personal_codex("fixture", str(fixture.project), write=True, persist_session=True,
                                           on_snapshot=snapshots.append, on_event=events.append)
    assert run.ok
    first = next(s.progress for s in snapshots if s.progress.activities)
    assert first.first_output_at is None and first.activities[-1].state == "active"
    assert [(a.kind, a.state) for a in snapshots[-1].progress.activities] == [
        ("searching", "completed"), ("editing", "completed"), ("command", "completed")]
    assert not any(e.kind == "activity" for e in events)
    for private in ("fixture-private", "/private/credentials", "fixture-sensitive"):
        assert private not in repr((events, snapshots, run))


async def test_fresh_sandbox_probe_failure_or_resident_mode_never_launches(fixture, monkeypatch):
    monkeypatch.setattr(workers, "_personal_codex_isolated", lambda *args: False)
    result = await workers.run_personal_codex("fixture only", str(fixture.project), write=False)
    assert not result.started and not (fixture.root / "launch").exists()
    monkeypatch.setenv("VORTOONE_WORKER_HOME", str(fixture.root / "resident"))
    assert workers.personal_codex_status() == "unsupported"
    result = await workers.run_personal_codex("fixture only", str(fixture.project), write=False)
    assert not result.started and not (fixture.root / "launch").exists()


async def test_private_login_failure_survives_generic_terminal_error(fixture):
    (fixture.root / "login-error").touch()
    reply = await workers.run_personal_codex("fixture", str(fixture.project), write=False)
    assert not reply.ok and not reply.rate_limited and reply.execution_report.error.code == "login_required"
    assert "fixture-private" not in repr(reply)


@pytest.mark.parametrize("mode, expected", [
    ("direct", "rate_limited"), ("pending", "rate_limited"), ("terminal", "rate_limited"),
    ("retry", "backend_error"), ("recovered", None), ("retry-recovered", None),
])
async def test_subscription_limit_display_requires_specific_evidence_and_a_failed_turn(fixture, mode, expected):
    (fixture.root / "quota-error").write_text(mode)
    snapshots = []
    reply = await workers.run_personal_codex("fixture", str(fixture.project), write=False, on_snapshot=snapshots.append)
    assert reply.ok == (expected is None)
    assert not reply.rate_limited  # A display hint cannot put this worker into the scheduler's wait queue.
    assert (snapshots[-1].error.code if snapshots[-1].error else None) == expected
    if reply.ok:
        assert all(s.error is None for s in snapshots)
    assert "fixture-private" not in repr((reply, snapshots))


async def test_cli_error_keeps_rate_limit_signal_without_raw_diagnostics(fixture, caplog):
    (fixture.root / "fail").touch()
    reply = await workers.run_personal_codex("fixture only", str(fixture.project), write=True)
    assert reply.started and not reply.ok and reply.rate_limited and reply.exit_code == 1
    assert reply.execution_report.error.code == "rate_limited"
    assert "用量" in reply.error
    assert "fixture-sensitive" not in repr(reply) and "fixture-sensitive" not in caplog.text


@pytest.mark.parametrize("mode", ["pending", "terminal", "stderr", "recovered"])
async def test_personal_codex_model_error_is_actionable_and_private(fixture, caplog, mode):
    (fixture.root / "model-error").write_text(mode)
    events = []
    run = await workers.run_personal_codex("fixture-private", str(fixture.project), write=False, on_event=events.append)
    if mode == "recovered":
        assert run.ok and not run.error
    else:
        assert not run.ok and not run.rate_limited
        assert run.execution_report.error.code == "model_unavailable"
        assert run.error == "所选模型当前不可用，请更新本机 Codex CLI 或切换模型后重试"
    for private in ("fixture-private", "/private/credentials", "model_not_found"):
        assert private not in repr((run, events)) and private not in caplog.text


def test_personal_codex_model_unavailable_classifies_plain_and_structured_errors():
    for message in ("model_not_found", "The model 'private' does not exist or you do not have access to it.",
                    "The model is not supported when using Codex with a ChatGPT account."):
        event = workers._personal_codex_error(message)
        assert "切换模型" in event.text and "private" not in event.text
    assert workers._personal_codex_error("404 not found").text == "本机 Codex 执行失败"


def test_sandbox_probe_checks_synthetic_links_and_fails_closed_on_no_effect(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    auth = tmp_path / "private-auth"
    conf = workers._personal_codex_permissions(project, auth, True)

    def fake_sandbox(argv, cwd, env):
        assert cwd == project and Path(env["CODEX_HOME"]) != auth
        visible, hidden, alias, target = map(Path, argv[-5:-1])
        assert visible.read_text() == "vortoone\n" and hidden.read_text() == "outside\n"
        assert alias.is_symlink() and alias.resolve() == hidden
        assert not target.exists()
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(workers, "_personal_codex_check", fake_sandbox)
    assert not workers._personal_codex_isolated("/test/codex", project, conf, True)
    assert list(project.iterdir()) == []


async def test_partial_reply_without_completed_turn_does_not_count_as_success(fixture):
    (fixture.root / "incomplete").touch()
    run = await workers.run_personal_codex("fixture only", str(fixture.project), write=False)
    assert run.started and not run.ok and run.failure_code == "incomplete_turn"
    assert "fixture-sensitive-retry" not in repr(run)


def test_bundled_models_are_filtered_and_cached_without_personal_config(fixture):
    catalog = fixture.root / "catalog"
    catalog.write_text(json.dumps({"models": [
        {"slug": "gpt-fixture", "display_name": "Fixture model", "visibility": "list",
         "supported_reasoning_levels": [
             {"effort": "low"}, {"effort": "xhigh"}, {"effort": "low"}, {"effort": "bad"},
             {"effort": ["high"]}, "invalid",
         ], "default_reasoning_level": "xhigh"},
        {"slug": "gpt-fixture", "display_name": "Duplicate", "visibility": "list"},
        {"slug": "gpt-hidden", "display_name": "Hidden", "visibility": "hide"},
        {"slug": "--trust", "display_name": "Invalid", "visibility": "list"},
        {"slug": "gpt-plain", "display_name": "Multi\nline", "visibility": "list",
         "supported_reasoning_levels": [{"effort": "max"}], "default_reasoning_level": "low"},
        "not a model",
    ]}), encoding="utf-8")
    expected = [
        {"id": "gpt-fixture", "label": "Fixture model", "efforts": ["low", "xhigh"], "defaultEffort": "xhigh"},
        {"id": "gpt-plain", "label": "gpt-plain", "efforts": ["max"], "defaultEffort": ""},
    ]
    choices = workers.personal_codex_models()
    assert choices == expected
    choices[0]["efforts"].append("high")
    catalog.unlink()
    assert workers.personal_codex_models() == expected


@pytest.mark.parametrize("write", [False, True])
async def test_durable_turn_records_uuid_and_resumes_exact_thread(fixture, write):
    started = []
    fresh = await workers.run_personal_codex("first", str(fixture.project), write=write,
                                             persist_session=True, on_snapshot=started.append)
    launch = json.loads((fixture.root / "launch").read_text())
    assert fresh.ok and fresh.session_id == _SESSION
    assert any(snapshot.ref.session_id == _SESSION for snapshot in started)
    assert "--ephemeral" not in launch["argv"] and "resume" not in launch["argv"]
    assert not any(flag.startswith("model_reasoning_effort=") for flag in launch["argv"])
    resumed = await workers.run_personal_codex("follow up --last", str(fixture.project), write=write,
                                               persist_session=True, resume_session_id=fresh.session_id,
                                               model="gpt-fixture")
    launch = json.loads((fixture.root / "launch").read_text())
    argv = launch["argv"]
    assert resumed.ok and resumed.session_id == fresh.session_id and resumed.run_id != fresh.run_id
    assert argv[-3:] == ["resume", _SESSION, "-"]
    assert argv[argv.index("-m") + 1] == "gpt-fixture"
    assert all(flag in argv for flag in ('model_provider="openai"', 'approval_policy="never"', "--ignore-rules"))
    assert all(flag not in argv for flag in ("--ephemeral", "--last", "--all"))
    assert launch["stdin"] == "follow up --last"
    assert launch["cwd"] == str(fixture.project.resolve())


@pytest.mark.parametrize("session", [None, _SESSION])
async def test_reasoning_effort_comes_from_catalog_on_fresh_and_resumed_turns(fixture, session):
    (fixture.root / "catalog").write_text(json.dumps({"models": [
        {"slug": "gpt-fixture", "display_name": "Fixture model", "visibility": "list",
         "supported_reasoning_levels": [{"effort": "high"}], "default_reasoning_level": "high"},
    ]}), encoding="utf-8")
    run = await workers.run_personal_codex("fixture", str(fixture.project), write=False,
                                           model="gpt-fixture", reasoning_effort="high",
                                           persist_session=True, resume_session_id=session)
    assert run.ok
    argv = json.loads((fixture.root / "launch").read_text())["argv"]
    i = argv.index('model_reasoning_effort="high"')
    assert argv[i - 1] == "-c"
    if session:
        assert argv[i + 1:] == ["resume", session, "-"]
    rejected = await workers.run_personal_codex("fixture", str(fixture.project), write=False,
                                                model="gpt-fixture", reasoning_effort="xhigh")
    assert not rejected.started and rejected.failure_code == "invalid_request"


async def test_invalid_reasoning_effort_never_launches(fixture):
    requested = 'high" --trust'
    run = await workers.run_personal_codex("fixture", str(fixture.project), write=False,
                                           reasoning_effort=requested)
    assert not run.started and run.failure_code == "invalid_request"
    assert requested not in run.error and not (fixture.root / "launch").exists()


@pytest.mark.parametrize("persist,session", [(True, "--last"), (True, ""), (True, ".."), (False, _SESSION)])
async def test_invalid_resume_does_not_launch(fixture, persist, session):
    run = await workers.run_personal_codex("hello", str(fixture.project), write=False,
                                           persist_session=persist, resume_session_id=session)
    assert not run.started and run.failure_code == "invalid_request"
    assert not (fixture.root / "launch").exists()


@pytest.mark.parametrize("marker,expected,code", [
    ("no-thread", None, "session_identity"),
    ("no-thread", _SESSION, "session_identity"),
    ("second-thread", None, "session_identity"),
    ("second-thread", _SESSION, "session_identity"),
    ("missing-rollout", _SESSION, "session_lost"),
    ("active-writer", _SESSION, "session_busy"),
    ("active-writer", _OTHER_SESSION, "process_exit"),
    ("other-session", _OTHER_SESSION, "session_identity"),
])
async def test_unconfirmed_thread_does_not_return_a_reply_or_new_thread(fixture, marker, expected, code):
    (fixture.root / marker).touch()
    events = []
    run = await workers.run_personal_codex("fixture", str(fixture.project), write=False,
                                           persist_session=True, resume_session_id=expected, on_event=events.append)
    assert run.started and not run.ok and run.failure_code == code
    assert not run.session_id and not run.final_text and not run.execution_report.progress.activities
    assert not any(event.data.get("session_id") == _OTHER_SESSION for event in events)
    assert "fixture-private" not in run.error


async def test_concurrent_resume_of_same_uuid_is_rejected_and_releases_after_exit(fixture, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    original = workers._run_worker_process

    async def hold(*args, **kwargs):
        started.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(workers, "_run_worker_process", hold)

    async def resume():
        return await workers.run_personal_codex("fixture", str(fixture.project), write=False,
                                                persist_session=True, resume_session_id=_SESSION)

    running = asyncio.create_task(resume())
    try:
        await asyncio.wait_for(started.wait(), 3)
        busy = await resume()
        assert not busy.started and busy.failure_code == "session_busy"
    finally:
        release.set()
        assert (await running).ok
    assert (await resume()).ok


_TEAM_TOKEN = "t" * 43
_TEAM_URL = "http://127.0.0.1:43123/"


async def test_team_tools_add_one_local_server_with_the_token_in_the_environment(fixture, monkeypatch):
    """团队频道里给个人 Codex 团队工具（ADR-038）：只此一个本机服务、按角色放行、免审批；令牌不进命令行。"""
    probes = []
    monkeypatch.setattr(workers, "_personal_codex_port_closed",
                        lambda binary, cwd, config, url: probes.append((config, url)) or True)
    run = await workers.run_personal_codex("fixture only", str(fixture.project), write=False,
                                          team_mcp=(_TEAM_URL, _TEAM_TOKEN, ("read_topic", "post")))
    assert run.ok
    launch = json.loads((fixture.root / "launch").read_text())
    flags = launch["argv"]
    config = [value for flag, value in zip(flags, flags[1:]) if flag == "-c"]
    [server] = [value for value in config if value.startswith("mcp_servers")]
    assert server == ('mcp_servers.vortoone_team={url="http://127.0.0.1:43123/",'
                      'bearer_token_env_var="VORTO_TEAM_MCP_TOKEN",default_tools_approval_mode="approve",'
                      'enabled_tools=["post","read_topic"]}')
    assert _TEAM_TOKEN not in " ".join(flags) and launch["team_token"] == _TEAM_TOKEN
    [(probed, url)] = probes                      # 运行前实测：带着这份配置，沙箱里的命令连不上这个端口
    assert url == _TEAM_URL and server in probed and 'network={enabled=false}' in " ".join(probed)


async def test_without_team_tools_codex_gets_no_server_and_no_token(fixture):
    run = await workers.run_personal_codex("fixture only", str(fixture.project), write=False)
    launch = json.loads((fixture.root / "launch").read_text())
    assert run.ok and launch["team_token"] is None and "mcp_servers={}" in launch["argv"]


async def test_team_tools_never_run_when_the_sandbox_can_reach_the_port(fixture, monkeypatch):
    monkeypatch.setattr(workers, "_personal_codex_port_closed", lambda *args: False)
    run = await workers.run_personal_codex("fixture only", str(fixture.project), write=False,
                                          team_mcp=(_TEAM_URL, _TEAM_TOKEN, ("post",)))
    assert not run.started and run.failure_code == "unavailable" and not (fixture.root / "launch").exists()


@pytest.mark.parametrize("team_mcp, extra", [
    (("http://192.0.2.1:43123/", _TEAM_TOKEN, ("post",)), {}),
    (("http://127.0.0.1:43123/x", _TEAM_TOKEN, ("post",)), {}),
    (("http://127.0.0.1:99999/", _TEAM_TOKEN, ("post",)), {}),
    ((_TEAM_URL, "short", ("post",)), {}),
    ((_TEAM_URL, _TEAM_TOKEN, ("post", "shell")), {}),
    ((_TEAM_URL, _TEAM_TOKEN, ()), {}),
    ((_TEAM_URL, _TEAM_TOKEN, ("post",)), {"persist_session": True}),
])
async def test_malformed_team_tools_are_refused_before_launch(fixture, monkeypatch, team_mcp, extra):
    monkeypatch.setattr(workers, "_personal_codex_port_closed", lambda *args: True)
    run = await workers.run_personal_codex("fixture only", str(fixture.project), write=False, team_mcp=team_mcp,
                                          **extra)
    assert not run.started and run.failure_code == "invalid_request" and not (fixture.root / "launch").exists()

def _local_catalog(fixture):
    (fixture.home / "models_cache.json").write_text(json.dumps({"identity": "private", "models": [
        {"slug": "gpt-6.3-astra", "display_name": "GPT-6.3-Astra", "visibility": "list",
         "supported_reasoning_levels": [{"effort": level} for level in ("high", "xhigh", "ultra", "unknown")],
         "default_reasoning_level": "high", "base_instructions": "private"},
        {"slug": "gpt-hidden", "visibility": "hide"}, {"slug": "gpt/invalid", "visibility": "list"},
    ]}), encoding="utf-8")
    (fixture.home / "config.toml").write_text(
        'model = "gpt-6.3-astra"\nmodel_reasoning_effort = "xhigh"\nservice_tier = "private"\n', encoding="utf-8")


@pytest.mark.parametrize("session", [None, _SESSION])
async def test_visible_personal_model_and_effort_follow_cli_but_do_not_import_user_config(fixture, session):
    _local_catalog(fixture)
    assert workers.personal_codex_models() == [
        {"id": "gpt-6.3-astra", "label": "GPT-6.3-Astra", "efforts": ["high", "xhigh", "ultra"],
         "defaultEffort": "high"}]
    assert workers.personal_codex_default() == {"model": "gpt-6.3-astra", "effort": "xhigh"}
    for override in ("", "high"):
        run = await workers.run_personal_codex("fixture", str(fixture.project), write=False, persist_session=True,
                                               resume_session_id=session, reasoning_effort=override)
        argv = json.loads((fixture.root / "launch").read_text())["argv"]
        assert run.ok and "--ignore-user-config" in argv
        assert argv[argv.index("-m") + 1] == run.resolved_model == "gpt-6.3-astra"
        assert run.resolved_effort == (override or "xhigh")
        assert f'model_reasoning_effort="{run.resolved_effort}"' in argv
        assert not any("service_tier" in flag for flag in argv)


def test_local_catalog_hides_bundled_models_and_rechecks_local_visibility(fixture):
    _local_catalog(fixture)
    (fixture.root / "catalog").write_text(json.dumps({"models": [{"slug": "gpt-hidden", "visibility": "list"}]}))
    assert workers.personal_codex_models()[0]["id"] == "gpt-6.3-astra"
    cfg = fixture.home / "config.toml"
    cfg.write_text('model = "gpt-6.3-astra"\nmodel_provider = "private"\n')
    assert workers.personal_codex_default() == {}
    cfg.write_text('model = "gpt-6.3-astra"\nmodel_reasoning_effort = "not-a-level"\n')
    assert workers.personal_codex_default() == {"model": "gpt-6.3-astra", "effort": ""}
    cache = fixture.home / "models_cache.json"
    cache.write_text(json.dumps({"models": [{"slug": "gpt-6.3-astra", "visibility": "hide"}]}))
    assert workers.personal_codex_models() == [] and not workers.personal_codex_default()
    cache.write_text("{")
    assert workers.personal_codex_models()[0]["id"] == "gpt-hidden"
    cache.unlink()
    cache.symlink_to(cfg)
    assert workers.personal_codex_models()[0]["id"] == "gpt-hidden"


def test_managed_turn_does_not_inherit_another_models_effort(fixture):
    from src.workflow.staff.codex_managed import _turn_model
    from src.workflow.staff.codex_session_control import ControlError

    _local_catalog(fixture)
    pinned = {"model": "previous", "reasoning_effort": "low"}
    assert _turn_model(pinned, {"model": "gpt-6.3-astra", "effort": ""}) == ("gpt-6.3-astra", "")
    assert _turn_model(pinned, {"model": "", "effort": ""}) == ("gpt-6.3-astra", "xhigh")
    assert _turn_model({"model": "", "reasoning_effort": "high"}, {}) == ("gpt-6.3-astra", "high")
    with pytest.raises(ControlError):
        _turn_model({}, {"model": "", "effort": "low"})
