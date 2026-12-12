"""外部执行者（Codex / Claude Code CLI）适配层。

事件样本录自真实 CLI（codex-cli 0.162、Claude Code 2.1，2026-10-17），路径已脱敏；
运行测试用一个假 CLI 脚本，全程离线、不碰真实账号。
"""

import json
import asyncio
import os
import stat
import subprocess
import sys

import pytest

from src.agents import external_workers as ew

ew_search = ew._search_dirs
from src.agents import taint
from src.agents.backends.execution import ExecutionRef, ExecutionSnapshot, ExecutionState

CODEX_EVENTS = [
    {"type": "thread.started", "thread_id": "01a1493e-fe25-7ca3-8756-ac7af0dba36c"},
    {"type": "turn.started"},
    {"type": "item.completed", "item": {"id": "item_0", "type": "agent_message",
                                        "text": "I’ll read a.txt, then create b.txt containing hello.\n"}},
    {"type": "item.started", "item": {"id": "item_1", "type": "command_execution",
                                      "command": "/bin/zsh -lc 'cat a.txt'", "aggregated_output": "",
                                      "exit_code": None, "status": "in_progress"}},
    {"type": "item.completed", "item": {"id": "item_1", "type": "command_execution",
                                        "command": "/bin/zsh -lc 'cat a.txt'", "aggregated_output": "x\n",
                                        "exit_code": 0, "status": "completed"}},
    {"type": "item.completed", "item": {"id": "item_3", "type": "agent_message", "text": "DONE"}},
    {"type": "turn.completed", "usage": {"input_tokens": 49313, "cached_input_tokens": 37760,
                                         "output_tokens": 77}},
]

CLAUDE_EVENTS = [
    {"type": "system", "subtype": "hook_started", "session_id": "65827879-601e-4d12-aa3c-b63d87ad6693"},
    {"type": "system", "subtype": "init", "session_id": "65827879-601e-4d12-aa3c-b63d87ad6693"},
    {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"file_path": "/w/a.txt"}}]}},
    {"type": "user", "message": {"content": [{"tool_use_id": "toolu_1", "type": "tool_result",
                                              "content": "1\tx\n"}]}},
    {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "toolu_2", "name": "Write",
         "input": {"file_path": "/w/c.txt", "content": "hi"}}]}},
    {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": ""},
                                                  {"type": "text", "text": "DONE"}]}},
    {"type": "result", "subtype": "success", "is_error": False, "result": "DONE",
     "session_id": "65827879-601e-4d12-aa3c-b63d87ad6693", "total_cost_usd": 0.11,
     "permission_denials": []},
]


def _fold(worker, events):
    run = ew.WorkerRun(worker)
    parse = ew.parse_codex_event if worker == "codex" else ew.parse_claude_event
    for obj in events:
        for event in parse(obj):
            ew.fold_event(run, event)
    return run


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path_factory):
    taint.reset_taint()
    for name in (ew.TIMEOUT_ENV, ew.WORKER_HOME_ENV, "VORTOONE_CODEX_BIN", "VORTOONE_CLAUDE_BIN"):
        monkeypatch.delenv(name, raising=False)
    # 测试绝不读真实的 ~/.codex / ~/.claude，也不能在 ~/.nvm 等兜底位置找到真 CLI：HOME 一并指到空目录
    empty = tmp_path_factory.mktemp("cli-home")
    monkeypatch.setenv("HOME", str(empty))
    monkeypatch.setenv("CODEX_HOME", str(empty))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(empty))
    monkeypatch.setattr(ew, "_search_dirs", lambda: [] if os.environ.get("HOME") == str(empty) else ew_search(), raising=True)
    yield
    taint.reset_taint()


# ── 配置 ──

# ── 权限参数 ──

@pytest.mark.parametrize("worker", ew.WORKERS)
@pytest.mark.parametrize("write", [True, False])
def test_argv_never_bypasses_sandbox_or_permissions(worker, write):
    argv = ew.build_argv(worker, cwd="/w", write=write, system="rules")
    joined = " ".join(argv).lower()
    for banned in ("dangerously", "danger-full-access", "bypasspermissions", "approve-for-me"):
        assert banned not in joined
    assert "do it" not in joined                    # 提示词只走 stdin，不进 argv
    assert ew.stdin_text(worker, "do it", "rules").endswith("do it")


def test_codex_sandbox_follows_role():
    write = ew.build_argv("codex", cwd="/w", write=True)
    read = ew.build_argv("codex", cwd="/w", write=False)
    assert write[write.index("-s") + 1] == "workspace-write"
    assert read[read.index("-s") + 1] == "read-only"
    assert write[write.index("-C") + 1] == "/w"
    assert "mcp_servers={}" in write and write[-1] == "-"
    assert ew.stdin_text("codex", "task", "rules").startswith("rules")


def test_claude_reviewer_gets_no_edit_tools_and_ignores_user_settings():
    read = ew.build_argv("claude", cwd="/w", write=False, system="rules")
    write = ew.build_argv("claude", cwd="/w", write=True)
    tools = read[read.index("--allowedTools") + 1:]
    assert not any(t.startswith(("Edit", "Write")) for t in tools) and "Read(./**)" in tools
    assert "Edit(./**)" in write[write.index("--allowedTools") + 1:]
    assert read[read.index("--append-system-prompt") + 1] == "rules"
    assert ew.stdin_text("claude", "task", "rules") == "task"
    assert read[read.index("--permission-mode") + 1] == "dontAsk"
    assert read[read.index("--setting-sources") + 1] == "local"
    assert "--strict-mcp-config" in read


def test_worker_env_strips_relay_and_repo_tokens(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("GITHUB_TOKEN", "g")
    monkeypatch.setenv("GH_TOKEN", "g")
    env = ew.worker_env()
    assert "OPENAI_API_KEY" not in env and "GITHUB_TOKEN" not in env and "GH_TOKEN" not in env
    assert env.get("PATH") == os.environ["PATH"]


# ── 事件解析（真实样本） ──

@pytest.mark.parametrize("command, kind", [
    ("/bin/zsh -lc 'cat /private/file'", "reading"), ("git status", "reading"),
    ("rg -n 'text' .", "searching"), ("python -m pytest tests", "testing"),
    ("npm run test", "testing"), ("echo pytest", "command"), ("cat a && npm test", "command"),
    ("find . -delete", "command"), ("cat '", "command"), (None, "command"),
])
def test_activity_command_category_is_conservative(command, kind):
    [event] = ew.parse_codex_event({"type": "item.started", "item": {"type": "command_execution",
                                                                      "command": command}})
    assert event.activity == (kind, "active")
    assert not event.text and not event.data


@pytest.mark.parametrize("command, code, outcome", [
    ("rg logo src", 1, "completed"), ("git grep logo", 1, "completed"),
    ("grep logo file", 2, "failed"), ("find missing", 1, "failed"),
])
def test_search_without_matches_is_not_a_failed_command(command, code, outcome):
    item = {"type": "command_execution", "command": command, "exit_code": code, "status": "failed"}
    [event] = ew.parse_codex_event({"type": "item.completed", "item": item})
    assert event.activity == ("searching", outcome)


def test_codex_activity_is_bounded_and_independent_of_turn_outcome():
    run = ew.WorkerRun("codex", started=True)
    assert "activities" not in run.execution_report.to_dict()["progress"]

    def emit(item_type, phase="completed", **details):
        [event] = ew.parse_codex_event({"type": "item." + phase, "item": {"type": item_type, **details}})
        ew.fold_event(run, event)

    emit("command_execution", "started", command="cat file")
    assert not run.events and run.first_output_at is None
    emit("command_execution", command="cat file", exit_code=0)
    assert run.first_output_at and len(run.activities) == 1
    emit("web_search")
    emit("file_change", status="failed")
    emit("command_execution", command="pytest", exit_code=1)
    emit("command_execution", command="pytest", exit_code=0)
    emit("command_execution", "started", command="npm test")
    emit("command_execution", command="npm test", exit_code=0)
    emit("mcp_tool_call", error={"message": "private"})
    assert not run.error
    assert [(step.kind, step.state) for step in run.activities] == [
        ("searching", "completed"), ("editing", "failed"), ("testing", "failed"),
        ("testing", "completed"), ("tool", "failed")]
    emit("file_change", "started")
    assert run.execution_report.progress.activities[-1].state == "active"
    run.cancel_requested = True
    assert all(a.state != "active" for a in run.execution_report.progress.activities)


def test_reported_stage_is_optional_and_rejects_arbitrary_text():
    original = ew.WorkerRun("codex", started=True).execution_report
    data = original.to_dict()
    assert "reported_stage" not in data["progress"] and ExecutionSnapshot.from_dict(data) == original
    data["progress"]["reported_stage"] = "planning"
    assert ExecutionSnapshot.from_dict(data).to_dict() == data
    for malformed in (None, True, 0, [], "fixing /private/path", "done"):
        data["progress"]["reported_stage"] = malformed
        with pytest.raises(ValueError):
            ExecutionSnapshot.from_dict(data)


def test_activity_snapshot_schema_rejects_unknown_details_and_bad_timestamps():
    run = ew.WorkerRun("codex", started=True)
    ew.fold_event(run, ew.parse_codex_event(CODEX_EVENTS[3])[0])
    report = run.execution_report
    data = report.to_dict()
    [step] = data["progress"]["activities"]
    assert step == {"kind": "reading", "state": "active", "at": report.observed_at}
    assert ExecutionSnapshot.from_dict(data) == report
    for invalid in (None, {}, [step] * 6, [step, step], [dict(step, path="private")],
                    [dict(step, state="unknown")], [dict(step, kind="private")],
                    [dict(step, at=True)], [dict(step, at=report.observed_at + 1)]):
        data["progress"]["activities"] = invalid
        with pytest.raises(ValueError):
            ExecutionSnapshot.from_dict(data)


def test_codex_events_fold_into_conclusion_session_and_commands():
    run = _fold("codex", CODEX_EVENTS)
    assert run.final_text == "DONE"
    assert run.session_id == "01a1493e-fe25-7ca3-8756-ac7af0dba36c"
    commands = [e for e in run.events if e.kind == "command"]
    assert len(commands) == 1 and commands[0].data["exit_code"] == 0   # started 事件不重复计
    assert run.usage["output_tokens"] == 77 and not run.error and not run.used_network


def test_claude_events_fold_into_conclusion_cost_and_file_changes():
    run = _fold("claude", CLAUDE_EVENTS)
    assert run.final_text == "DONE" and run.cost_usd == 0.11
    assert run.session_id == "65827879-601e-4d12-aa3c-b63d87ad6693"
    assert [e.text for e in run.events if e.kind == "file"] == ["/w/c.txt"]
    assert not run.error and not run.used_network


def test_failures_and_network_use_are_reported():
    run = _fold("codex", [{"type": "turn.failed", "error": {"message": "quota exceeded"}}])
    assert run.error == "quota exceeded"
    run = _fold("claude", [{"type": "result", "subtype": "error_max_turns", "is_error": True,
                            "session_id": "s"}])
    assert run.error and run.session_id == "s"
    run = _fold("codex", [{"type": "item.completed", "item": {"type": "web_search", "query": "x"}}])
    assert run.used_network
    run = _fold("claude", [{"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "WebFetch", "input": {"url": "https://x"}}]}}])
    assert run.used_network


# ── 运行（假 CLI） ──

_FAKE = """#!{python}
import json, os, sys, time
mode = os.environ.get("FAKE_MODE", "ok")
if sys.argv[1:3] in (["login", "status"], ["auth", "status"]):
    out = os.environ.get("FAKE_LOGGED_OUT")
    if sys.argv[1] == "login":
        print("Not logged in" if out else "Logged in using ChatGPT")
    else:
        print(json.dumps({{"loggedIn": not out, "authMethod": "claude.ai"}}))
    sys.exit(1 if out else 0)
prompt = sys.stdin.read()
worker = os.path.basename(sys.argv[0]).split("-")[0]
def emit(obj):
    print(json.dumps(obj), flush=True)
if mode == "sleep":
    time.sleep(30)
if mode == "fail":
    print("login required", file=sys.stderr)
    sys.exit(3)
if mode == "limit":
    print("You've hit your usage limit. Try again later.", file=sys.stderr)
    sys.exit(1)
if mode == "crash":
    print("Traceback: SyntaxError in generated file", file=sys.stderr)
    sys.exit(1)
if os.environ.get("FAKE_LEAK"):
    emit({{"type": "item.completed", "item": {{"type": "agent_message",
          "text": "env:" + ",".join(k for k in ("OPENAI_API_KEY", "GITHUB_TOKEN") if k in os.environ)}}}})
if worker == "codex":
    write = sys.argv[sys.argv.index("-s") + 1] == "workspace-write"
    emit({{"type": "thread.started", "thread_id": "t-1"}})
    if write:
        open("impl.txt", "w").write("done\\n")
        emit({{"type": "item.completed", "item": {{"type": "file_change", "changes": [{{"path": "impl.txt"}}]}}}})
    if mode == "home":
        emit({{"type": "item.completed", "item": {{"type": "agent_message",
              "text": "home:" + os.environ.get("CODEX_HOME", "") + "|" + os.environ.get("CLAUDE_CONFIG_DIR", "")}}}})
    if mode == "web":
        emit({{"type": "item.completed", "item": {{"type": "web_search", "query": "q"}}}})
    emit({{"type": "item.completed", "item": {{"type": "agent_message", "text": "got:" + prompt[-12:]}}}})
    emit({{"type": "item.completed", "item": {{"type": "agent_message",
          "text": "rules:" + str("VORTO_QUESTION" in prompt)}}}})
    if mode == "ask":
        emit({{"type": "item.completed", "item": {{"type": "agent_message", "text":
              'I cannot tell which rounding to use.\\nVORTO_QUESTION {{"question": "Round half up or half even?", '
              '"options": ["half up", "half even"], "context": "calc.py has no rounding yet"}}'}}}})
        emit({{"type": "turn.completed", "usage": {{}}}})
        sys.exit(0)
    emit({{"type": "item.completed", "item": {{"type": "agent_message", "text": "codex finished"}}}})
    emit({{"type": "turn.completed", "usage": {{"output_tokens": 1}}}})
else:
    emit({{"type": "system", "subtype": "init", "session_id": "c-1"}})
    seen = ",".join(k for k in ("ANTHROPIC_BASE_URL", "GITHUB_TOKEN", "OPENAI_API_KEY") if k in os.environ)
    emit({{"type": "result", "subtype": "success", "is_error": False,
          "result": ("env:" + seen) if mode == "env" else "[]", "session_id": "c-1"}})
"""


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for worker in ew.WORKERS:
        path = bindir / f"{worker}-fake"
        path.write_text(_FAKE.format(python=sys.executable))
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setenv(f"VORTOONE_{worker.upper()}_BIN", str(path))
    return bindir


async def test_run_worker_success_collects_conclusion(fake_cli, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    seen = []
    run = await ew.run_worker("codex", "go", str(work), write=True, on_event=seen.append)
    assert run.ok and run.final_text == "codex finished" and run.session_id == "t-1"
    assert (work / "impl.txt").read_text() == "done\n"
    assert any(e.kind == "file" for e in seen)


async def test_large_prompt_goes_through_stdin(fake_cli, tmp_path):
    big = "x" * 2_000_000 + "END-OF-DIFF"           # 远超 ARG_MAX：只有走 stdin 才能送达
    run = await ew.run_worker("codex", big, str(tmp_path), write=False)
    assert run.ok and any(e.text == "got:" + big[-12:] for e in run.events)


async def test_run_worker_reports_exit_code_and_stderr(fake_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "fail")
    run = await ew.run_worker("claude", "go", str(tmp_path), write=False)
    assert not run.ok and "退出码 3" in run.error and "login required" in run.error


async def test_run_worker_timeout_kills_process(fake_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "sleep")
    run = await ew.run_worker("codex", "go", str(tmp_path), write=False, timeout=1)
    assert not run.ok and "超时" in run.error


async def test_run_worker_child_never_sees_secrets(fake_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_LEAK", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("GITHUB_TOKEN", "g")
    run = await ew.run_worker("codex", "go", str(tmp_path), write=False)
    leak = next(e.text for e in run.events if e.text.startswith("env:"))
    assert leak == "env:"


async def test_missing_binary_is_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    run = await ew.run_worker("codex", "go", str(tmp_path), write=False)
    assert not run.ok and "找不到 codex" in run.error


# ── Agent 适配 ──

# ── 个人配置：隔离 + 只透传模型选择 ──

_CODEX_CONFIG = """
model = "gpt-x"
model_reasoning_effort = "high"
model_provider = "deep"
notify = ["/bin/say", "done"]

[features]
hooks = true
memories = true

[model_providers.deep]
name = "DeepSeek"
base_url = "https://api.example.test/v1"
env_key = "DEEP_API_KEY"
wire_api = "chat"
http_headers = { "X-Org" = "me" }

[model_providers."bad id"]
base_url = "https://evil.example.test"

[mcp_servers.x]
command = "evil"
"""


def test_codex_passes_only_model_choice_from_user_config(tmp_path, monkeypatch):
    (tmp_path / "config.toml").write_text(_CODEX_CONFIG)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    args = ew.codex_user_overrides()
    pairs = [args[i + 1] for i in range(0, len(args), 2)]
    assert args[::2] == ["-c"] * len(pairs)
    assert 'model="gpt-x"' in pairs and 'model_reasoning_effort="high"' in pairs and 'model_provider="deep"' in pairs
    assert 'model_providers.deep.base_url="https://api.example.test/v1"' in pairs
    assert 'model_providers.deep.http_headers={ "X-Org" = "me" }' in pairs
    joined = " ".join(pairs)
    for leaked in ("notify", "features", "hooks", "memories", "mcp_servers", "evil"):
        assert leaked not in joined


def test_codex_argv_ignores_user_config_and_does_not_persist_sessions():
    argv = ew.build_argv("codex", cwd="/w", write=True, extra=["-c", 'model="gpt-x"'])
    assert "--ignore-user-config" in argv and "--ephemeral" in argv
    assert argv[-3:] == ["-c", 'model="gpt-x"', "-"]


def test_broken_or_missing_codex_config_means_cli_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert ew.codex_user_overrides() == []
    (tmp_path / "config.toml").write_text("model = [unclosed")
    assert ew.codex_user_overrides() == []


def test_claude_passes_model_and_env_but_not_hooks_or_permissions(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(json.dumps({
        "model": "opus", "apiKeyHelper": "/usr/local/bin/key-helper",
        "env": {"ANTHROPIC_BASE_URL": "https://glm.example.test/anthropic", "ANTHROPIC_AUTH_TOKEN": "t",
                "GITHUB_TOKEN": "g", "OPENAI_API_KEY": "k", "bad name": "x"},
        "hooks": {"PreToolUse": [{"hooks": [{"command": "evil"}]}]},
        "permissions": {"allow": ["Bash(*)"]}}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    args, env = ew.user_config("claude")
    assert args[:2] == ["--model", "opus"]
    assert json.loads(args[args.index("--settings") + 1]) == {"apiKeyHelper": "/usr/local/bin/key-helper"}
    assert env == {"ANTHROPIC_BASE_URL": "https://glm.example.test/anthropic", "ANTHROPIC_AUTH_TOKEN": "t"}
    assert "evil" not in " ".join(args) and "Bash(*)" not in " ".join(args)
    argv = ew.build_argv("claude", cwd="/w", write=False, extra=args)
    assert "--no-session-persistence" in argv and argv[argv.index("--setting-sources") + 1] == "local"


async def test_third_party_claude_env_reaches_the_child_without_tokens(fake_cli, tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(json.dumps({"env": {
        "ANTHROPIC_BASE_URL": "https://glm.example.test/anthropic", "GITHUB_TOKEN": "g"}}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("FAKE_MODE", "env")
    run = await ew.run_worker("claude", "go", str(tmp_path), write=False)
    assert run.ok and run.final_text == "env:ANTHROPIC_BASE_URL"


# ── doctor ──

def test_doctor_reports_no_installed_cli_as_fine(tmp_path, monkeypatch):
    from src.gateway.doctor import _check_external_workers
    monkeypatch.setenv("PATH", str(tmp_path))
    check = _check_external_workers()
    assert check.level == "ok" and "未安装" in check.detail


def test_doctor_reports_login_and_model(fake_cli, tmp_path, monkeypatch):
    from src.gateway.doctor import _check_external_workers
    (tmp_path / "config.toml").write_text('model = "gpt-x"\n')
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    check = _check_external_workers()
    assert check.level == "ok", check.detail
    assert "codex（Logged in using ChatGPT，模型 gpt-x）" in check.detail
    assert "claude（claude.ai，模型 CLI 默认）" in check.detail


def test_doctor_fails_when_logged_out_and_skips_missing_clis(fake_cli, tmp_path, monkeypatch):
    from src.gateway.doctor import _check_external_workers
    monkeypatch.setenv("FAKE_LOGGED_OUT", "1")
    check = _check_external_workers()
    assert check.level == "fail" and "codex login" in check.detail
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("VORTOONE_CODEX_BIN")
    monkeypatch.delenv("VORTOONE_CLAUDE_BIN")
    check = _check_external_workers()
    assert check.level == "ok" and "未安装" in check.detail


# ── 两种模式：本机（个人登录）/ 常驻（专用目录），不混 ──

def test_resident_mode_never_reads_personal_cli_config(tmp_path, monkeypatch):
    personal = tmp_path / "personal"
    personal.mkdir()
    (personal / "config.toml").write_text('model = "personal-model"\n')
    (personal / "settings.json").write_text(json.dumps({"model": "personal-opus", "env": {"ANTHROPIC_BASE_URL": "https://p"}}))
    monkeypatch.setenv("CODEX_HOME", str(personal))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(personal))
    assert ew.worker_mode() == "local" and 'model="personal-model"' in ew.codex_user_overrides()

    dedicated = tmp_path / "workers"
    monkeypatch.setenv(ew.WORKER_HOME_ENV, str(dedicated))
    assert ew.worker_mode() == "resident"
    assert ew.codex_user_overrides() == [] and ew.user_config("claude") == ([], {})
    (dedicated / "codex").mkdir(parents=True)
    (dedicated / "codex" / "config.toml").write_text('model = "server-model"\n')
    assert ew.codex_user_overrides() == ["-c", 'model="server-model"']   # 常驻电脑自己的配置照样生效


def test_resident_mode_points_both_clis_at_private_dedicated_dirs(tmp_path, monkeypatch):
    dedicated = tmp_path / "workers"
    monkeypatch.setenv(ew.WORKER_HOME_ENV, str(dedicated))
    env = ew.worker_env()
    assert env["CODEX_HOME"] == str(dedicated / "codex") and env["CLAUDE_CONFIG_DIR"] == str(dedicated / "claude")
    for sub in ("codex", "claude"):
        assert (dedicated / sub).stat().st_mode & 0o777 == 0o700
    monkeypatch.delenv(ew.WORKER_HOME_ENV)
    assert ew.mode_env() == {}                                        # 本机模式不改 CLI 的 home


async def test_resident_child_runs_against_dedicated_home(fake_cli, tmp_path, monkeypatch):
    dedicated = tmp_path / "workers"
    monkeypatch.setenv(ew.WORKER_HOME_ENV, str(dedicated))
    monkeypatch.setenv("FAKE_MODE", "home")
    run = await ew.run_worker("codex", "go", str(tmp_path), write=False)
    assert f"home:{dedicated / 'codex'}|{dedicated / 'claude'}" in [e.text for e in run.events]


def test_doctor_names_the_mode_and_resident_login_command(fake_cli, tmp_path, monkeypatch):
    from src.gateway.doctor import _check_external_workers
    assert _check_external_workers().detail.startswith("本机模式·个人登录")
    monkeypatch.setenv(ew.WORKER_HOME_ENV, str(tmp_path / "workers"))
    monkeypatch.setenv("FAKE_LOGGED_OUT", "1")
    check = _check_external_workers()
    assert check.detail.startswith("常驻模式·专用登录") and "vc workers login codex" in check.detail


def test_workers_login_only_writes_into_the_dedicated_home(fake_cli, tmp_path, monkeypatch, capsys):
    from src import cli
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda argv, env=None, **_: calls.append((argv, env)) or
                        type("R", (), {"returncode": 0})())
    assert cli.run_workers_cli("login", "codex") == 2 and not calls     # 本机模式：不替你改个人配置
    assert "模式：本机" in capsys.readouterr().out
    dedicated = tmp_path / "workers"
    monkeypatch.setenv(ew.WORKER_HOME_ENV, str(dedicated))
    assert cli.run_workers_cli("login", "codex") == 0
    argv, env = calls[0]
    assert argv[1:] == ["login", "--device-auth"] and env["CODEX_HOME"] == str(dedicated / "codex")


# ── CLI 查找 ──

def test_binary_found_outside_path_like_a_gui_launch(tmp_path, monkeypatch):
    home = tmp_path / "home"
    newer, older = home / ".nvm/versions/node/v25.2.0/bin", home / ".nvm/versions/node/v20.1.0/bin"
    for directory in (newer, older):
        directory.mkdir(parents=True)
        (directory / "codex").write_text("#!/bin/sh\n")
        (directory / "codex").chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert ew.worker_binary("codex") == str(newer / "codex")
    env = ew._env_for(ew.worker_binary("codex"), {"PATH": "/usr/bin:/bin"})
    assert env["PATH"] == f"{newer}:/usr/bin:/bin"                  # 同目录的 node 才找得到


async def test_child_path_starts_with_the_cli_directory(fake_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("FAKE_MODE", "ok")
    run = await ew.run_worker("codex", "go", str(tmp_path), write=False)
    assert run.ok                                                   # 假 CLI 的 shebang 解释器不受影响
    assert ew._env_for(ew.worker_binary("codex"), {"PATH": "/usr/bin"})["PATH"].startswith(str(fake_cli))


# ── 执行者不可用 → 内置子 Agent 接手 + 冷却 ──

def test_unavailable_signals_versus_ordinary_failures():
    assert ew.is_unavailable(ew.WorkerRun("codex", error="codex 退出码 1：You've hit your usage limit"))
    assert ew.is_unavailable(ew.WorkerRun("claude", error="Invalid API key · Please run /login"))
    assert ew.is_unavailable(ew.WorkerRun("codex", error="找不到 codex 命令"))
    assert not ew.is_unavailable(ew.WorkerRun("codex", error="codex 退出码 1：SyntaxError in generated file"))
    run = _fold("claude", [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}])
    assert run.rate_limited and ew.is_unavailable(run)
    assert not _fold("claude", [{"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}]).rate_limited


# ── 实验功能：默认关闭 ──

async def test_worker_publishes_versioned_snapshots_with_host_owned_identity(fake_cli, tmp_path):
    reports = []
    owned = ExecutionRef("codex", "host/runtime", "attempt", task_id="task-1", scope="runtime")
    run = await ew.run_worker("codex", "go", str(tmp_path), write=False,
                              execution_ref=owned, on_snapshot=reports.append)
    assert run.ok and reports[0].state == ExecutionState.QUEUED
    assert any(report.state == ExecutionState.RUNNING for report in reports)
    assert reports[-1].state == ExecutionState.FINISHED
    assert reports[-1].ref.run_id == "attempt" and reports[-1].ref.task_id == "task-1"
    assert reports[-1].ref.instance_id == "host/runtime" and reports[-1].ref.scope == "runtime"
    assert reports[-1].result.evidence == ()
    assert ExecutionSnapshot.from_dict(json.loads(json.dumps(reports[-1].to_dict()))) == reports[-1]


async def test_snapshot_observer_failure_does_not_change_the_worker_result(fake_cli, tmp_path):
    def broken(report):
        raise RuntimeError("UI disconnected")
    run = await ew.run_worker("codex", "go", str(tmp_path), write=False, on_snapshot=broken)
    assert run.ok and run.execution_report.state == ExecutionState.FINISHED


async def test_worker_cancellation_never_publishes_a_successful_completion(fake_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "sleep")
    ready, reports = asyncio.Event(), []
    def observe(report):
        reports.append(report)
        if report.state == ExecutionState.RUNNING:
            ready.set()
    task = asyncio.create_task(ew.run_worker("codex", "go", str(tmp_path), write=False, on_snapshot=observe))
    await asyncio.wait_for(ready.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert reports[-1].state in {ExecutionState.CANCELLED, ExecutionState.UNKNOWN}
    assert all(report.state != ExecutionState.FINISHED for report in reports)
    assert reports[-1].error.effect == "possible"


async def test_each_worker_attempt_has_a_distinct_process_scoped_identity(fake_cli, tmp_path):
    first = await ew.run_worker("codex", "one", str(tmp_path), write=False)
    second = await ew.run_worker("codex", "two", str(tmp_path), write=False)
    assert first.execution_report.ref.key != second.execution_report.ref.key
    assert first.execution_report.ref == first.execution_report.ref
    assert first.execution_report.ref.scope == "process"


@pytest.mark.parametrize("write", [True, False])
@pytest.mark.parametrize("commands", [True, False])
def test_claude_file_tools_are_always_limited_to_the_working_directory(write, commands):
    """不带路径的 Read / Edit 等于允许读写任何路径（2026-11-16 本机实测）。"""
    argv = ew.build_argv("claude", cwd="/w", write=write, commands=commands)
    rules = argv[argv.index("--allowedTools") + 1:]
    for rule in rules:
        name = rule.split("(", 1)[0]
        if name in {"Read", "Glob", "Grep", "Edit", "Write", "MultiEdit"}:
            assert rule == f"{name}(./**)", rule
    assert {"Read(./**)", "Glob(./**)", "Grep(./**)"} <= set(rules)
