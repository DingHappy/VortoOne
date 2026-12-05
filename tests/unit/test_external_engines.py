"""外部执行框架（``team_engines``）：OpenCode / DeepSeek Harness 经 ACP 接入，开发 agent 也走这里。

离线验证：权限按角色判定、框架配置全部设成「要问」、令牌只在环境里、没装 / 没配端点时如实失败。
原先挂在任务小组下（ADR-014 S2），小组删除后（ADR-034 第 3 批）保留与小组无关的部分。
"""
import json
import os
import stat
import sys
import textwrap

import pytest

from src.agents import team_engines
from src.agents.backends.acp import PermissionAsk

FAKE = textwrap.dedent(r'''
    import json, os, sys
    def send(msg):
        sys.stdout.write(json.dumps(msg) + "\n"); sys.stdout.flush()
    def read():
        line = sys.stdin.readline()
        if not line:
            sys.exit(0)
        return json.loads(line)
    def call(method, params, rid):
        send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            msg = read()
            if msg.get("id") == rid and "method" not in msg:
                return msg
    OPTIONS = [{"optionId": "yes", "kind": "allow_once"}, {"optionId": "always", "kind": "allow_always"},
               {"optionId": "no", "kind": "reject_once"}]
    while True:
        msg = read()
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1}})
        elif method == "session/new":
            with open(os.environ["FAKE_LOG"], "w") as log:
                json.dump({"argv": sys.argv, "cwd": params["cwd"], "cwd_exists": os.path.isdir(params["cwd"]),
                           "home": os.environ.get("HOME"), "path0": os.environ["PATH"].split(os.pathsep)[0],
                           "config": os.environ.get("OPENCODE_CONFIG_CONTENT"), "key": os.environ.get("VORTOONE_RELAY_KEY"),
                           "base": os.environ.get("VORTOONE_RELAY_BASE"), "gh": os.environ.get("GH_TOKEN")}, log)
            send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "s1"}})
        elif method == "session/prompt":
            sid = params["sessionId"]
            picks = {}
            for n, kind in enumerate(["execute", "edit", "fetch", "read"]):
                reply = call("session/request_permission", {"sessionId": sid, "options": OPTIONS,
                             "toolCall": {"toolCallId": f"t{n}", "title": f"do {kind}", "kind": kind}}, 100 + n)
                picks[kind] = reply["result"]["outcome"].get("optionId")
            prompt = params["prompt"][0]["text"]
            text = json.dumps({"picks": picks, "role_prompt_first": prompt.startswith("你是任务小组里的")})
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {
                  "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
''')


@pytest.fixture
def engine_home(tmp_path, monkeypatch):
    home = tmp_path / "workers"
    (home / "bin").mkdir(parents=True)
    fake = home / "bin" / "opencode"
    fake.write_text(f"#!{sys.executable}\n" + FAKE)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "fake.json"
    monkeypatch.setenv("VORTOONE_WORKER_HOME", str(home))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("OPENAI_API_BASE", "https://relay.example/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-relay-secret")
    monkeypatch.setenv("GH_TOKEN", "gh-secret")
    return home, log


def test_role_decides_which_action_kinds_are_allowed():
    researcher, reviewer = team_engines.decide_for("web-researcher"), team_engines.decide_for("reviewer")
    for kind in ("execute", "edit", "delete", "move", "other", "switch_mode"):
        assert not researcher(PermissionAsk(title=kind, kind=kind)) and not reviewer(PermissionAsk(title=kind, kind=kind))
    assert researcher(PermissionAsk(title="f", kind="fetch")) and researcher(PermissionAsk(title="r", kind="read"))
    assert not reviewer(PermissionAsk(title="f", kind="fetch")) and reviewer(PermissionAsk(title="r", kind="read"))
    with pytest.raises(team_engines.EngineUnavailable):
        team_engines.decide_for("developer")


def test_local_desktop_finds_opencode_outside_its_gui_path(tmp_path, monkeypatch):
    from src.agents import external_workers

    binary = tmp_path / "opencode"
    binary.touch(mode=0o700)
    monkeypatch.delenv("VORTOONE_WORKER_HOME", raising=False)
    monkeypatch.delenv("VORTOONE_OPENCODE_BIN", raising=False)
    monkeypatch.setenv("PATH", os.defpath)
    monkeypatch.setattr(external_workers, "_search_dirs", lambda: [tmp_path])
    monkeypatch.setattr(external_workers.shutil, "which", lambda name: None)

    assert team_engines.resolve_binary("opencode") == str(binary)
    monkeypatch.setenv("VORTOONE_WORKER_HOME", str(tmp_path / "resident"))
    assert team_engines.resolve_binary("opencode") is None


def test_opencode_config_asks_for_everything_and_never_contains_the_key(engine_home):
    env = team_engines.engine_env("opencode", "")
    config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    assert "sk-relay-secret" not in env["OPENCODE_CONFIG_CONTENT"]
    assert config["provider"]["vorto"]["options"] == {"baseURL": "{env:VORTOONE_RELAY_BASE}", "apiKey": "{env:VORTOONE_RELAY_KEY}"}
    assert config["model"] == "vorto/deepseek-v4-flash"
    permission = config["permission"]
    assert permission["*"] == "ask" and permission["bash"] == "ask" and permission["edit"] == "ask"
    assert all(permission[key] == "deny" for key in ("task", "external_directory", "question", "skill"))
    assert env["VORTOONE_RELAY_KEY"] == "sk-relay-secret" and "GH_TOKEN" not in env


def test_deepseek_harness_is_read_only_and_uses_the_messages_root(engine_home):
    env = team_engines.engine_env("deepseek-harness", "")
    assert env["DSH_PERMISSION_MODE"] == "read-only"
    assert env["DEEPSEEK_BASE_URL"] == "https://relay.example"
    assert env["DEEPSEEK_API_KEY"] == "sk-relay-secret"
    assert env["HOME"].endswith(os.path.join("workers", "deepseek-harness"))


def test_no_relay_key_means_no_external_member(engine_home, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(team_engines.EngineUnavailable, match="中转站"):
        team_engines.engine_env("opencode", "")


def test_deepseek_harness_tools_are_cut_by_role(engine_home):
    # 它的审批只管越出沙箱的动作，联网和只读命令不来问：只能在工具面上关掉
    reviewer = team_engines.command_for("deepseek-harness", "reviewer")
    researcher = team_engines.command_for("deepseek-harness", "web-researcher")
    assert reviewer[:2] == ["dsh", "--patch"] and reviewer[-2:] == ["--profile", "acp"]
    reviewer_patch, researcher_patch = (open(argv[2], encoding="utf-8").read() for argv in (reviewer, researcher))
    for row in ("tool-bash", "tool-subagent", "tool-workflow", "tool-fs", "tool-skill"):
        assert f"- id: {row}\n  disabled: true" in reviewer_patch and f"- id: {row}\n  disabled: true" in researcher_patch
    assert "- id: tool-web\n" in reviewer_patch and "- id: tool-web\n" not in researcher_patch
    assert team_engines.command_for("opencode", "reviewer") == ["opencode", "acp"]
