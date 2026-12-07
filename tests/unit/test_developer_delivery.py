"""开发 agent 的副本与交付（``team_delivery`` / ``team_engines``）：交付 diff、只在副本里改、验证结论。

原先挂在任务小组的开发成员下（ADR-014 S2）；小组删除后（ADR-034 第 3 批）登记的开发 agent 继续用这套。
"""
import json
import stat
import subprocess
import sys
import textwrap

import pytest

from src.agents import team_delivery, team_engines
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
    OPTIONS = [{"optionId": "yes", "kind": "allow_once"}, {"optionId": "no", "kind": "reject_once"}]
    cwd = None
    while True:
        msg = read()
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1}})
        elif method == "session/new":
            cwd = params["cwd"]
            send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "s1"}})
        elif method == "session/prompt":
            sid = params["sessionId"]
            seen = {"env_file": os.path.exists(os.path.join(cwd, ".env")),
                    "before": open(os.path.join(cwd, "app.py")).read()}
            picks = {}
            target = os.path.join(cwd, "app.py")
            asks = [("edit", target, [target]), ("edit", "/etc/hosts", ["/etc/hosts"]),
                    ("execute", "pytest -q", []), ("fetch", "https://example.com", [])]
            for n, (kind, title, locations) in enumerate(asks):
                reply = call("session/request_permission", {"sessionId": sid, "options": OPTIONS, "toolCall": {
                    "toolCallId": f"t{n}", "title": title, "kind": kind,
                    "locations": [{"path": p} for p in locations]}}, 100 + n)
                picks[f"{kind}:{title}"] = reply["result"]["outcome"].get("optionId")
            if picks[f"edit:{target}"] == "yes":
                with open(target, "a") as f:
                    f.write(os.environ.get("FAKE_LINE", "VALUE = 2") + "\n")
            seen["picks"] = picks
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {
                  "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": json.dumps(seen)}}}})
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
''')


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def project(tmp_path, monkeypatch):
    repo = tmp_path / "proj"
    (repo / "tests" / "unit").mkdir(parents=True)
    (repo / "app.py").write_text("VALUE = 1\n")
    (repo / "tests" / "unit" / "test_app.py").write_text("def test_ok():\n    assert True\n")
    (repo / ".gitignore").write_text(".env\n.vortocode/\n")
    (repo / ".worktreeinclude").write_text(".env\n")       # 流水线会照它复制 .env；开发成员不能
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    (repo / ".env").write_text("SECRET=1\n")
    home = tmp_path / "workers"
    (home / "bin").mkdir(parents=True)
    fake = home / "bin" / "opencode"
    fake.write_text(f"#!{sys.executable}\n" + FAKE)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    registry = tmp_path / "resident.json"
    registry.write_text(json.dumps({"projects": [{"name": "Proj", "repo_root": str(repo), "port": 8099}]}))
    for key, value in {"VORTOONE_WORKER_HOME": str(home), "OPENAI_API_BASE": "https://relay.example/v1",
                       "OPENAI_API_KEY": "sk-relay", "VORTOONE_RESIDENT_PROJECTS": str(registry),
                       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                       "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(key, value)
    return repo


def test_complete_review_diff_keeps_the_tail_beyond_the_legacy_preview(project):
    def git(*args):
        return subprocess.run(['git', '-C', str(project), *args], check=True, capture_output=True, text=True).stdout
    baseline = git('rev-parse', 'HEAD').strip()
    git('checkout', '-b', 'fixture-full-review')
    (project / 'report.txt').write_text('公开改动证据🙂\n' * 3000 + '最后一条改动证据\n')
    git('add', 'report.txt'); git('commit', '-m', 'fixture')
    git('checkout', '--detach', baseline)
    result = team_delivery.branch_diff(str(project), 'fixture-full-review', None)
    assert len(result) > 16000 and '+最后一条改动证据' in result
    assert result == git('diff', 'HEAD...fixture-full-review')


def test_missing_complete_review_diff_is_not_reported_as_no_changes(project):
    with pytest.raises(RuntimeError, match='git diff 失败'):
        team_delivery.branch_diff(str(project), 'fixture-missing-branch', None)


def test_developer_decisions_stay_inside_the_worktree(tmp_path):
    work = tmp_path / "wt"
    work.mkdir()
    decide = team_engines.decide_for("developer", str(work))
    inside, outside = str(work / "a.py"), str(tmp_path / "other.py")
    assert decide(PermissionAsk(title=inside, kind="edit", locations=[inside]))
    assert decide(PermissionAsk(title="read", kind="read", locations=[inside]))
    assert not decide(PermissionAsk(title=outside, kind="edit", locations=[outside]))
    assert not decide(PermissionAsk(title="x", kind="edit", locations=[inside, outside]))
    assert not decide(PermissionAsk(title="改点东西", kind="edit"))            # 说不清改哪里就不放
    for kind in ("execute", "fetch", "other"):
        assert not decide(PermissionAsk(title="pytest", kind=kind, locations=[inside]))
    with pytest.raises(team_engines.EngineUnavailable):
        team_engines.decide_for("developer")


def test_verification_discounts_failures_that_also_fail_before_the_change(tmp_path, project, monkeypatch):
    from src.agents import worktree
    path = team_delivery.prepare(str(project), "task-x", 1)
    try:
        (path / "app.py").write_text("VALUE = 2\n")
        red = {"ok": False, "cmd": "python -m pytest -q tests/unit",
               "output": "FAILED tests/unit/test_a.py::test_x - boom\n1 failed, 9 passed in 1.00s"}
        monkeypatch.setattr(worktree, "run_tests", lambda *a, **k: dict(red))
        monkeypatch.setattr(worktree, "retry_failed", lambda p, result: result)
        monkeypatch.setattr(worktree, "compare_with_base", lambda root, base, result: {
            **result, "ok": True, "baseline": {"base": base, "preexisting": ["tests/unit/test_a.py::test_x"], "new": []}})
        delivery = team_delivery.finish_round(str(project), path, child_id="task-x", number=1, objective="改")
        assert delivery["verified"] is True and delivery["preexisting_failures"] == 1
        assert "另有 1 个测试在改动前的代码上同样失败" in team_delivery.describe(delivery, "Proj")

        # 输出被截断：汇总说 3 个失败，只解析出 1 个——不改判
        truncated = {**red, "output": "FAILED tests/unit/test_a.py::test_x - boom\n3 failed, 7 passed in 1.00s"}
        monkeypatch.setattr(worktree, "run_tests", lambda *a, **k: dict(truncated))
        assert team_delivery._verify(str(project), path, ["pytest"])["ok"] is False
    finally:
        team_delivery.cleanup(str(project), path)
