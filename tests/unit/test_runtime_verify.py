"""运行时验证：把"真能跑起来"接进隔离流水线的最终集成验证。

覆盖三层：
- verify_profiles schema（serve/check/auto/ready_timeout 解析；auto_verify_profiles 只取 project+auto，
  并把 verify.yaml 解析错误暴露出来而非静默吞掉）；
- worktree.run_runtime_check 两种形态（自包含 cmd / serve+check 探活）+ 危险命令拦截；
- worktree.verify_branch 把运行时验证并进集成验证：**从目标分支自己的 verify.yaml 读**（不是主工作区）、
  单测先过才跑、任一红/配置坏则整体红、单测红则跳过。
用真实临时 git 仓库 + 无端口的确定性命令（文件存在性探活），不触网、不占端口。
"""

import subprocess
import time
from pathlib import Path

import pytest

from src.agents import worktree
from src.agents.verify_profiles import auto_verify_profiles, load_verify_profiles


def _git(path, *a):
    subprocess.run(["git", "-C", str(path), *a], check=True, capture_output=True)


def _init_repo(path):
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@t")
    _git(path, "config", "user.name", "t")
    (path / "a.txt").write_text("hello\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")
    _git(path, "branch", "vorto/feature")


def _write_verify_yaml(path, body: str):
    """写 verify.yaml 到主工作区（给 load/auto_verify_profiles 直接读的用例用）。"""
    d = path / ".vortoone"
    d.mkdir(parents=True, exist_ok=True)
    (d / "verify.yaml").write_text(body, encoding="utf-8")


def _commit_verify_yaml_on_branch(path, body: str, branch="vorto/feature"):
    """把 verify.yaml 提交到**目标分支**上（模拟本次 PR/分支自带的运行时验证配置），再切回 main
    让出该分支——否则 verify_branch 无法为已被检出的分支建 worktree。"""
    _git(path, "checkout", "-q", branch)
    _write_verify_yaml(path, body)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "add verify.yaml")
    _git(path, "checkout", "-q", "main")


# ---------------------------------------------------------------- schema

def test_verify_profile_parses_serve_check_auto(tmp_path):
    _write_verify_yaml(tmp_path, """
profiles:
  web-smoke:
    serve: python -m http.server 8123
    check: curl -sf http://localhost:8123
    ready_timeout: 40
    auto: true
""")
    profs = load_verify_profiles(str(tmp_path))["profiles"]
    p = profs["web-smoke"]
    assert p["serve"].startswith("python -m http.server")
    assert p["check"].startswith("curl")
    assert p["ready_timeout"] == 40
    assert p["auto"] is True
    assert p["source"] == "project"


def test_serve_only_profile_without_cmd_is_valid(tmp_path):
    # 有 serve+check 即合法，cmd 可省略（展示回落到 check）
    _write_verify_yaml(tmp_path, """
smoke:
  serve: sleep 30
  check: 'true'
""")
    p = load_verify_profiles(str(tmp_path))["profiles"]["smoke"]
    assert p["serve"] == "sleep 30" and p["check"] == "true"
    assert p["cmd"] == "true"                       # 无 cmd → 展示回落 check


def test_verify_profile_parses_browser_defaults(tmp_path):
    _write_verify_yaml(tmp_path, """
profiles:
  web:
    serve: npm run dev
    auto: true
    browser:
      url: http://127.0.0.1:3000/
""")
    loaded = load_verify_profiles(str(tmp_path))
    assert loaded["ok"] is True
    browser = loaded["profiles"]["web"]["browser"]
    assert browser == {
        "url": "http://127.0.0.1:3000/",
        "wait_until": "load",
        "full_page": True,
        "fail_on_console_error": True,
        "console_error_ignore": [],
    }
    assert loaded["profiles"]["web"]["cmd"] == "http://127.0.0.1:3000/"


@pytest.mark.parametrize("body, expected", [
    ("browser: {url: https://example.com}", "loopback"),
    ("browser: {url: 'http://127.0.0.1:3000', wait_until: later}", "wait_until"),
    ("browser: {url: 'http://127.0.0.1:3000', console_error_ignore: nope}", "字符串列表"),
])
def test_verify_profile_rejects_invalid_browser_config(tmp_path, body, expected):
    _write_verify_yaml(tmp_path, f"profiles:\n  web:\n    serve: npm run dev\n    {body}\n")
    loaded = load_verify_profiles(str(tmp_path))
    assert loaded["ok"] is False
    assert expected in loaded["error"]


def test_verify_profile_rejects_browser_without_serve(tmp_path):
    _write_verify_yaml(tmp_path, """
profiles:
  web:
    cmd: 'true'
    browser:
      url: http://127.0.0.1:3000/
""")
    loaded = load_verify_profiles(str(tmp_path))
    assert loaded["ok"] is False and "必须同时配置 serve" in loaded["error"]


def test_auto_verify_profiles_only_project_and_auto(tmp_path):
    (tmp_path / "tests" / "unit").mkdir(parents=True)   # 触发内置 unit profile（不应被自动跑）
    _write_verify_yaml(tmp_path, """
profiles:
  smoke:
    cmd: 'true'
    auto: true
  manual:
    cmd: 'true'
""")
    autos, err = auto_verify_profiles(str(tmp_path))
    assert err == ""
    assert {p["name"] for p in autos} == {"smoke"}   # manual 没 auto、unit 是内置 → 都排除


def test_auto_verify_profiles_empty_when_no_yaml(tmp_path):
    _init_repo(tmp_path)
    autos, err = auto_verify_profiles(str(tmp_path))
    assert autos == [] and err == ""                 # 没配 → 空、无错 → 流水线只跑单测


def test_auto_verify_profiles_reports_parse_error(tmp_path):
    _write_verify_yaml(tmp_path, "profiles: {smoke: {cmd: 'true'")   # 括号不闭合 → YAML 坏
    autos, err = auto_verify_profiles(str(tmp_path))
    assert autos == [] and err                       # 坏配置 → 暴露错误（调用方据此判红，不静默跳过）


# ---------------------------------------------------------------- run_runtime_check

def test_runtime_check_simple_cmd_pass(tmp_path):
    r = worktree.run_runtime_check(tmp_path, {"name": "ok", "cmd": "exit 0"})
    assert r["ok"] is True and r["name"] == "ok"
    assert r["sandbox"]["policy"] == "off" and "显式关闭" in r["output"]


def test_runtime_check_simple_cmd_fail(tmp_path):
    r = worktree.run_runtime_check(tmp_path, {"name": "bad", "cmd": "exit 3"})
    assert r["ok"] is False


def test_runtime_check_requires_sandbox_unless_explicitly_off(tmp_path, monkeypatch):
    from src.sandbox import policy as sb
    monkeypatch.delenv("VORTOONE_SANDBOX", raising=False)
    monkeypatch.setattr(sb, "sandbox_backend", lambda: "")
    r = worktree.run_runtime_check(tmp_path, {"name": "blocked", "cmd": "echo nope"})
    assert r["ok"] is False
    assert "无人值守" in r["output"]
    assert r["sandbox"]["allowed"] is False


def test_runtime_check_rejects_dangerous(tmp_path):
    r = worktree.run_runtime_check(tmp_path, {"name": "danger", "cmd": "rm -rf /"})
    assert r["ok"] is False
    assert "拒绝执行高危" in r["output"]


def test_runtime_check_serve_then_check_passes(tmp_path):
    # serve 起 1 秒后写出 READY；check 探到 READY 即通过（无端口、确定性）
    prof = {
        "name": "web",
        "serve": "sh -c 'sleep 1; echo up > READY; sleep 30'",
        "check": "test -f READY",
        "ready_timeout": 15,
    }
    r = worktree.run_runtime_check(tmp_path, prof)
    assert r["ok"] is True
    assert "serve:" in r["cmd"] and "check:" in r["cmd"]
    assert (tmp_path / "READY").exists()            # serve 确实起过并写了文件


def test_runtime_check_serve_crash_reported(tmp_path):
    # serve 立刻退出（崩溃）→ 判失败
    prof = {
        "name": "web",
        "serve": "sh -c 'echo boom; exit 1'",
        "check": "test -f NEVER",
        "ready_timeout": 6,
    }
    r = worktree.run_runtime_check(tmp_path, prof)
    assert r["ok"] is False


def test_runtime_check_serve_rejects_dangerous_serve(tmp_path):
    prof = {"name": "x", "serve": "rm -rf /", "check": "true", "ready_timeout": 5}
    r = worktree.run_runtime_check(tmp_path, prof)
    assert r["ok"] is False and "拒绝执行高危" in r["output"]


def test_runtime_check_serve_with_cmd_probe_passes(tmp_path):
    # 向后兼容：serve + cmd（无 check、无 browser）用 cmd 当探活，探到即通过。
    prof = {
        "name": "legacy",
        "serve": "sh -c 'sleep 1; echo up > READY; sleep 30'",
        "cmd": "test -f READY",
        "ready_timeout": 15,
    }
    r = worktree.run_runtime_check(tmp_path, prof)
    assert r["ok"] is True
    assert "serve:" in r["cmd"] and "cmd:" in r["cmd"]


def test_runtime_check_serve_with_failing_cmd_probe_is_not_vacuously_green(tmp_path):
    # 回归护栏：serve 起来但 cmd 探活始终失败，绝不能空转判绿（曾因丢了 cmd 回退而假通过）。
    prof = {
        "name": "legacy",
        "serve": "sh -c 'sleep 30'",
        "cmd": "test -f NEVER",
        "ready_timeout": 1,
    }
    r = worktree.run_runtime_check(tmp_path, prof)
    assert r["ok"] is False


def test_runtime_check_probe_uses_remaining_deadline(tmp_path, monkeypatch):
    timeouts = []
    stopped = []
    monkeypatch.setattr("src.agents.shell.run_command_background",
                        lambda *_a, **_k: {"ok": True, "id": "bg-deadline"})
    monkeypatch.setattr("src.agents.shell.read_background",
                        lambda *_a, **_k: {"ok": True, "status": "running", "output": ""})
    monkeypatch.setattr("src.agents.shell.stop_background", lambda bid: stopped.append(bid))

    def fake_run(*_args, **kwargs):
        timeouts.append(kwargs["timeout"])
        return subprocess.CompletedProcess([], 1, stdout="", stderr="not ready")

    monkeypatch.setattr(worktree.subprocess, "run", fake_run)
    started = time.monotonic()
    result = worktree.run_runtime_check(tmp_path, {
        "name": "deadline", "serve": "sleep 30", "check": "false", "ready_timeout": 1,
    })
    elapsed = time.monotonic() - started

    assert result["ok"] is False and stopped == ["bg-deadline"]
    assert timeouts and max(timeouts) <= 1
    assert elapsed < 1.5


def test_runtime_check_browser_uses_primary_workspace_evidence_and_cleans_up(
        tmp_path, monkeypatch):
    root = tmp_path / "repo"
    worktree_path = tmp_path / "temporary-worktree"
    root.mkdir()
    worktree_path.mkdir()
    stopped = []

    monkeypatch.setattr("src.agents.shell.run_command_background",
                        lambda *_a, **_k: {"ok": True, "id": "bg-1"})
    monkeypatch.setattr("src.agents.shell.read_background",
                        lambda *_a, **_k: {"ok": True, "status": "running", "output": "ready"})
    monkeypatch.setattr("src.agents.shell.stop_background", lambda bid: stopped.append(bid))

    def fake_probe(config, screenshot_path, timeout_seconds=30):
        path = screenshot_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"png")
        return {
            "ok": True, "requested_url": config["url"], "final_url": config["url"],
            "title": "ok", "screenshot_path": str(path), "console_errors": [],
            "page_errors": [], "blocked_requests": [], "elapsed_seconds": 0.1,
            "output": "browser verify passed",
        }

    monkeypatch.setattr("src.browser.verify.run_browser_probe", fake_probe)
    profile = {
        "name": "../../web",
        "serve": "sleep 30",
        "browser": {"url": "http://127.0.0.1:3000/"},
        "ready_timeout": 5,
    }
    result = worktree.run_runtime_check(
        worktree_path, profile, repo_root=root, run_id="../run")

    screenshot = result["screenshot_path"]
    assert result["ok"] is True and stopped == ["bg-1"]
    assert str(root / ".vortoone" / "artifacts" / "browser-verify") in screenshot
    assert ".." not in str(screenshot).replace(str(root), "")
    assert str(worktree_path) not in screenshot


# ---------------------------------------------------------------- verify_branch 集成（从分支自己的配置读）

_AUTO_GREEN = "profiles:\n  smoke:\n    cmd: 'true'\n    auto: true\n"
_AUTO_RED = "profiles:\n  smoke:\n    cmd: 'false'\n    auto: true\n"


def test_verify_branch_runs_runtime_after_unit_green(tmp_path):
    _init_repo(tmp_path)
    _commit_verify_yaml_on_branch(tmp_path, _AUTO_GREEN)
    res = worktree.verify_branch(str(tmp_path), "vorto/feature", ["true"], "wt-rt1", True)
    assert res["ok"] is True
    assert len(res["runtime"]) == 1 and res["runtime"][0]["ok"] is True
    assert res["runtime"][0]["name"] == "smoke"


def test_verify_branch_runtime_red_fails_overall(tmp_path):
    _init_repo(tmp_path)
    _commit_verify_yaml_on_branch(tmp_path, _AUTO_RED)
    res = worktree.verify_branch(str(tmp_path), "vorto/feature", ["true"], "wt-rt2", True)
    assert res["ok"] is False                       # 单测过但运行时红 → 整体红
    assert res["runtime"][0]["ok"] is False


def test_verify_branch_skips_runtime_when_unit_red(tmp_path):
    _init_repo(tmp_path)
    _commit_verify_yaml_on_branch(tmp_path, _AUTO_GREEN)
    res = worktree.verify_branch(str(tmp_path), "vorto/feature", ["false"], "wt-rt3", True)
    assert res["ok"] is False
    assert "runtime" not in res                      # 单测就红 → 不跑运行时（省时）


def test_verify_branch_broken_yaml_fails_not_silently_skipped(tmp_path):
    _init_repo(tmp_path)
    _commit_verify_yaml_on_branch(tmp_path, "profiles: {smoke: {cmd: 'true'")   # 坏 YAML
    res = worktree.verify_branch(str(tmp_path), "vorto/feature", ["true"], "wt-rt4", True)
    assert res["ok"] is False                        # 坏配置 → 判红，不静默降级成"只跑单测"
    assert res["runtime"][0]["ok"] is False and res["runtime"][0]["name"] == "verify.yaml"


def test_verify_branch_reads_branch_config_not_workspace(tmp_path):
    # 分支自带 auto 运行时验证，但主工作区**没有** verify.yaml → 仍应按分支配置跑（finding 2）
    _init_repo(tmp_path)
    _commit_verify_yaml_on_branch(tmp_path, _AUTO_RED)
    assert not (tmp_path / ".vortoone" / "verify.yaml").exists()   # 主工作区确实没有
    res = worktree.verify_branch(str(tmp_path), "vorto/feature", ["true"], "wt-rt5", True)
    assert res["ok"] is False and res["runtime"][0]["name"] == "smoke"


def test_verify_branch_runtime_flag_off_is_unchanged(tmp_path):
    _init_repo(tmp_path)
    _commit_verify_yaml_on_branch(tmp_path, _AUTO_RED)   # 有配置但没开 runtime → 不跑
    res = worktree.verify_branch(str(tmp_path), "vorto/feature", ["true"], "wt-rt6")
    assert res["ok"] is True and "runtime" not in res


def test_verify_branch_runtime_on_but_no_yaml_ok(tmp_path):
    _init_repo(tmp_path)                                 # 没有 verify.yaml
    res = worktree.verify_branch(str(tmp_path), "vorto/feature", ["true"], "wt-rt7", True)
    assert res["ok"] is True and "runtime" not in res   # 没配 → 只跑单测，不影响


def test_verify_branch_browser_evidence_survives_worktree_cleanup(tmp_path, monkeypatch):
    _init_repo(tmp_path)
    _commit_verify_yaml_on_branch(tmp_path, """
profiles:
  browser-smoke:
    serve: sleep 30
    auto: true
    browser:
      url: http://127.0.0.1:3000/
""")

    def fake_probe(config, screenshot_path, timeout_seconds=30):
        screenshot_path.parent.mkdir(parents=True, exist_ok=True)
        screenshot_path.write_bytes(b"image")
        return {
            "ok": True, "requested_url": config["url"], "final_url": config["url"],
            "title": "fixture", "screenshot_path": str(screenshot_path), "console_errors": [],
            "page_errors": [], "blocked_requests": [], "elapsed_seconds": 0.1, "output": "ok",
        }

    monkeypatch.setattr("src.browser.verify.run_browser_probe", fake_probe)
    result = worktree.verify_branch(
        str(tmp_path), "vorto/feature", ["true"], "wt-browser-evidence", True)
    screenshot = result["runtime"][0]["screenshot_path"]
    assert result["ok"] is True
    assert not (tmp_path / ".vortoone" / "worktrees" / "wt-browser-evidence").exists()
    assert screenshot and Path(screenshot).read_bytes() == b"image"


# ---------------------------------------------------------------- dev_auto 端到端

# ---------------------------------------------------------------- 集成验证的改动面分档与提速（真机 2026-10-11）

def _commit_on_branch(path, files: dict, branch="vorto/feature"):
    _git(path, "checkout", "-q", branch)
    for name, body in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(body, encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "change")
    _git(path, "checkout", "-q", "main")


def test_verify_branch_skips_suite_for_docs_only_branch(tmp_path):
    """只加文档：集成验证如实跳过（跳过≠通过）。真机：只加一个 .md，串行全量跑了 600s 超时判失败。"""
    _init_repo(tmp_path)
    _commit_on_branch(tmp_path, {"docs/e2e-check.md": "端到端验收\n"})
    res = worktree.verify_branch(str(tmp_path), "vorto/feature", ["false"], "wt-docs", True, "main")
    assert res["ok"] is True and res["skipped"] is True and "docs/e2e-check.md" in res["output"]


def test_verify_branch_runs_suite_when_code_changed_or_base_unknown(tmp_path):
    _init_repo(tmp_path)
    _commit_on_branch(tmp_path, {"docs/x.md": "x\n", "src/a.py": "x = 1\n"})
    assert worktree.verify_branch(str(tmp_path), "vorto/feature", ["false"], "wt-code", True, "main")["ok"] is False
    assert worktree.verify_branch(str(tmp_path), "vorto/feature", ["false"], "wt-nobase", True)["ok"] is False
    assert worktree.verify_branch(str(tmp_path), "vorto/feature", ["false"], "wt-badbase", True, "no-such")["ok"] is False


def test_parallel_pytest_and_timeout_are_opt_in(monkeypatch):
    monkeypatch.delenv("VORTOONE_TEST_WORKERS", raising=False)
    monkeypatch.delenv("VORTOONE_TEST_TIMEOUT", raising=False)
    assert worktree._parallel_pytest(["python", "-m", "pytest", "-q"]) == ["python", "-m", "pytest", "-q"]
    assert worktree._test_timeout() == 1200
    monkeypatch.setenv("VORTOONE_TEST_WORKERS", "auto")
    monkeypatch.setenv("VORTOONE_TEST_TIMEOUT", "1500")
    assert worktree._parallel_pytest(["python", "-m", "pytest", "-q"])[-4:] == ["-n", "auto", "--dist", "loadfile"]
    assert worktree._parallel_pytest(["npm", "test"]) == ["npm", "test"]                 # 只动 pytest
    assert worktree._parallel_pytest(["pytest", "-n", "2"]) == ["pytest", "-n", "2"]     # 已指定就不加
    assert worktree._test_timeout() == 1500
    monkeypatch.setenv("VORTOONE_TEST_TIMEOUT", "abc")
    assert worktree._test_timeout() == 1200


def test_sandboxed_tests_get_a_writable_throwaway_cache(tmp_path, monkeypatch):
    """沙箱里 $HOME 只读：给测试一个跑完即删的 XDG_CACHE_HOME（真机：jedi 写 ~/.cache 失败让用例红）。"""
    import os
    from types import SimpleNamespace

    import src.sandbox.policy as policy

    decision = SimpleNamespace(allowed=True, isolated=True, backend="bwrap", reason="",
                               to_dict=lambda: {"backend": "bwrap"})
    monkeypatch.setattr(policy, "resolve_sandbox", lambda **_: decision)
    monkeypatch.setattr(policy, "sandboxed_exec_argv", lambda worktree, cmd, backend: cmd)
    seen = {}

    monkeypatch.setenv("VORTOONE_IM_ROLE", "notify")          # 宿主服务的运行配置
    monkeypatch.setenv("VORTOONE_CRON", "1")
    monkeypatch.setenv("VORTOCODE_HEARTBEAT", "1")            # 改名前的旧名字也不许漏进去

    def fake_run(cmd, cwd, env, **_kw):
        seen["leaked"] = sorted(key for key in env if key.startswith(("VORTOONE_", "VORTOCODE_"))
                                and key != "VORTOONE_IN_SANDBOX")
        seen["cache"] = env.get("XDG_CACHE_HOME")
        seen["exists_during"] = os.path.isdir(seen["cache"] or "")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")
    monkeypatch.setattr(worktree.subprocess, "run", fake_run)
    assert worktree.run_tests(tmp_path, ["pytest", "-q"])["ok"] is True
    assert seen["exists_during"] and not os.path.exists(seen["cache"])      # 跑时存在、跑完删掉
    assert seen["leaked"] == []                                             # 宿主的 VORTOONE_* 不进测试


def _red(*ids, cmd="python -m pytest -q"):
    summary = "\n".join(f"FAILED {test} - AssertionError" for test in ids)
    return {"ok": False, "output": f"...\n{summary}\n{len(ids)} failed", "cmd": cmd}


def test_flaky_failures_pass_on_rerun_and_are_reported(monkeypatch, tmp_path):
    reruns = []

    def rerun(path, cmd=None, timeout=None, **_kw):
        reruns.append(cmd)
        return {"ok": True, "output": "2 passed", "cmd": " ".join(cmd)}
    monkeypatch.setattr(worktree, "run_tests", rerun)
    result = worktree.retry_failed(tmp_path, _red("tests/a.py::t1", "tests/b.py::t2"))
    assert result["ok"] and result["flaky"] == ["tests/a.py::t1", "tests/b.py::t2"]
    assert "重跑通过" in result["output"] and len(reruns) == 1 and reruns[0][-2:] == ["tests/a.py::t1", "tests/b.py::t2"]
    assert "不稳定测试" in worktree.baseline_note(result)


def test_real_failures_stay_red_and_only_they_go_to_the_baseline_check(monkeypatch, tmp_path):
    monkeypatch.setattr(worktree, "run_tests", lambda path, cmd=None, **_kw: _red("tests/b.py::t2"))
    result = worktree.retry_failed(tmp_path, _red("tests/a.py::t1", "tests/b.py::t2"))
    assert not result["ok"] and result["flaky"] == ["tests/a.py::t1"]
    assert worktree.failed_test_ids(result["output"]) == ["tests/b.py::t2"]           # 下一关只看仍然失败的
    monkeypatch.setattr(worktree, "run_tests", lambda path, cmd=None, **_kw: _red("tests/a.py::t1", "tests/b.py::t2"))
    original = _red("tests/a.py::t1", "tests/b.py::t2")
    assert worktree.retry_failed(tmp_path, original) is original                      # 全部仍失败：原样交下去


def test_retry_is_skipped_when_it_cannot_be_trusted(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(worktree, "run_tests", lambda *a, **k: calls.append(1) or {"ok": False, "output": "测试超时（>1200s）"})
    timed_out = _red("tests/a.py::t1")
    assert worktree.retry_failed(tmp_path, timed_out) is timed_out                    # 重跑超时：不改判
    not_pytest = _red("tests/a.py::t1", cmd="npm test")
    unparsed = {"ok": False, "output": "collection error", "cmd": "pytest -q"}
    too_many = _red(*[f"tests/a.py::t{i}" for i in range(60)])
    for result in (not_pytest, unparsed, too_many, {"ok": True, "output": "", "cmd": "pytest"}):
        assert worktree.retry_failed(tmp_path, result) is result
    assert len(calls) == 1
    monkeypatch.setattr(worktree, "run_tests", lambda *a, **k: {"ok": False, "output": "INTERNALERROR", "cmd": "pytest"})
    assert worktree.retry_failed(tmp_path, timed_out) is timed_out                    # 重跑红了但读不出是谁
