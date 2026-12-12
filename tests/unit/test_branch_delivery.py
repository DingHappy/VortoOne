"""交付分支：推送分支并开 PR、不在本地合进默认分支；交叉审查空回答不算通过；额度台账的拦截时间。"""
import asyncio
import subprocess
from pathlib import Path

import pytest

from src.agents import harness_review as hrev


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "test@vortoone.local")
    _git(path, "config", "user.name", "VortoOne Test")
    (path / "tests" / "unit").mkdir(parents=True)          # 让内置的 unit 校验配置生效
    (path / "tests" / "unit" / "test_calc.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return path


def _with_origin(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    repo = _repo(tmp_path / "repo")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "checkout", "-q", "-b", "vorto/team-demo-r1")
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "fix add")
    _git(repo, "checkout", "-q", "main")
    return repo, remote


def test_delivery_pushes_the_branch_and_opens_a_pr_without_touching_main(monkeypatch, tmp_path):
    repo, remote = _with_origin(tmp_path)
    calls = []

    def fake_gh(root, *args, timeout=60):
        calls.append(args)
        url = "https://github.com/example/demo/pull/7" if any(a == "create" for c in calls for a in c) else ""
        return subprocess.CompletedProcess(["gh", *args], 0, url + "\n" if url else "", "")

    monkeypatch.setattr(hrev.shutil, "which", lambda name: "/usr/bin/gh" if name == "gh" else None)
    monkeypatch.setattr(hrev, "_gh", fake_gh)

    result = hrev.deliver_branch(str(repo), "vorto/team-demo-r1")

    assert result["mode"] == "pull_request" and result["pushed"] is True
    assert result["prUrl"] == "https://github.com/example/demo/pull/7"
    assert result["base"] == "main" and result["intoBranch"] == "main"
    create = next(c for c in calls if "create" in c)
    assert create[create.index("--base") + 1] == "main" and "--body-file" in create
    assert _git(remote, "rev-parse", "refs/heads/vorto/team-demo-r1").stdout.strip()
    assert _git(remote, "rev-parse", "main").stdout == _git(repo, "rev-parse", "main").stdout   # main 没被合
    assert "a - b" in (repo / "calc.py").read_text(encoding="utf-8")


def test_without_gh_the_branch_is_still_pushed_and_the_result_says_so(monkeypatch, tmp_path):
    repo, remote = _with_origin(tmp_path)
    monkeypatch.setattr(hrev.shutil, "which", lambda name: None)

    result = hrev.deliver_branch(str(repo), "vorto/team-demo-r1")

    assert result["pushed"] is True and result["prUrl"] is None
    assert "gh" in result["message"]
    assert _git(remote, "rev-parse", "refs/heads/vorto/team-demo-r1").stdout.strip()


def test_only_delivery_branches_are_delivered_and_never_merged_into_the_default_branch(tmp_path):
    repo = _repo(tmp_path / "repo")
    _git(repo, "branch", "feature-x")
    with pytest.raises(ValueError, match="交付分支"):
        hrev.deliver_branch(str(repo), "feature-x")
    _git(repo, "branch", "vorto/team-demo-r1")
    with pytest.raises(ValueError, match="默认分支"):
        hrev.deliver_branch(str(repo), "vorto/team-demo-r1")
    with pytest.raises(ValueError, match="默认分支"):
        hrev.merge_branch_into_current(str(repo), "vorto/team-demo-r1")


def test_delivery_confirmation_never_switches_remote_local_or_head(tmp_path):
    repo, remote = _with_origin(tmp_path)
    branch = "vorto/team-demo-r1"
    _git(repo, "switch", "-qc", "work")
    preview = hrev.delivery_plan(str(repo), branch)
    assert preview["mode"] == "pull_request" and preview["base"] == "work"
    assert str(remote) not in str(preview)
    # Replacing a push destination, losing the remote, or adding one must require a new preview.
    _git(repo, "remote", "set-url", "--push", "origin", str(tmp_path / "other.git"))
    with pytest.raises(ValueError, match="重新核对"):
        hrev.deliver_branch(str(repo), branch, confirmation=preview["confirmation"])
    _git(repo, "remote", "remove", "origin")
    with pytest.raises(ValueError, match="重新核对"):
        hrev.deliver_branch(str(repo), branch, confirmation=preview["confirmation"])
    local = hrev.delivery_plan(str(repo), branch)
    assert local["mode"] == "local_merge" and local["base"] == "work"
    _git(repo, "remote", "add", "origin", str(remote))
    with pytest.raises(ValueError, match="重新核对"):
        hrev.deliver_branch(str(repo), branch, confirmation=local["confirmation"])
    _git(repo, "branch", "-f", branch, "main")
    with pytest.raises(ValueError, match="重新核对"):
        hrev.deliver_branch(str(repo), branch, confirmation=preview["confirmation"])
    assert _git(remote, "branch", "--list", branch).stdout == ""
    assert "a - b" in (repo / "calc.py").read_text()


def test_local_confirmation_expires_when_the_same_base_advances(tmp_path):
    repo, _ = _with_origin(tmp_path)
    branch = "vorto/team-demo-r1"
    _git(repo, "remote", "remove", "origin")
    _git(repo, "switch", "-qc", "work")
    local = hrev.delivery_plan(str(repo), branch)
    _git(repo, "commit", "--allow-empty", "-qm", "base advanced")
    before = _git(repo, "rev-parse", "HEAD").stdout
    with pytest.raises(ValueError, match="重新核对"):
        hrev.deliver_branch(str(repo), branch, confirmation=local["confirmation"])
    assert _git(repo, "rev-parse", "HEAD").stdout == before


def test_multiple_push_destinations_are_never_presented_as_a_single_target(tmp_path):
    repo, remote = _with_origin(tmp_path)
    branch = "vorto/team-demo-r1"
    _git(repo, "remote", "set-url", "--push", "origin", str(remote))
    plan = hrev.delivery_plan(str(repo), branch)
    _git(repo, "remote", "set-url", "--push", "--add", "origin", str(tmp_path / "second.git"))
    with pytest.raises(ValueError, match="多个推送地址") as error:
        hrev.delivery_plan(str(repo), branch)
    assert str(tmp_path) not in str(error.value)
    with pytest.raises(ValueError, match="多个推送地址"):
        hrev.deliver_branch(str(repo), branch, confirmation=plan["confirmation"])
    assert _git(remote, "branch", "--list", branch).stdout == ""


def test_remote_without_origin_never_silently_merges(tmp_path):
    repo, _ = _with_origin(tmp_path)
    _git(repo, "switch", "-qc", "work")
    _git(repo, "remote", "rename", "origin", "upstream")
    with pytest.raises(ValueError, match="origin"):
        hrev.delivery_plan(str(repo), "vorto/team-demo-r1")
    assert "a - b" in (repo / "calc.py").read_text()


def test_github_compare_link_is_built_only_for_github_remotes(tmp_path):
    repo = _repo(tmp_path / "repo")
    _git(repo, "remote", "add", "origin", "git@github.com:example/demo.git")
    assert hrev._github_compare_url(str(repo), "main", "vorto/team-x-r1") == (
        "https://github.com/example/demo/compare/main...vorto/team-x-r1?expand=1")
    _git(repo, "remote", "set-url", "origin", "https://gitlab.example.com/a/b.git")
    assert hrev._github_compare_url(str(repo), "main", "vorto/team-x-r1") is None


def test_an_empty_first_review_followed_by_a_real_one_passes(monkeypatch, tmp_path, isolated_personal_codex_git):
    repo = _repo(tmp_path / "repo")
    _git(repo, "checkout", "-q", "-b", "vorto/team-demo-r1")
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "fix add")
    answers = iter(["", "推荐合入"])

    async def review(hid, prompt, **_kw):
        return {"harnessId": hid, "ok": True, "text": next(answers), "error": None}

    monkeypatch.setattr(hrev, "run_harness_turn", review)
    result = asyncio.run(hrev.run_cross_harness_review(str(repo), "vorto/team-demo-r1", "claude-code", base="main"))

    assert result["ok"] is True and result["review"] == "推荐合入" and result["error"] is None


def test_delivery_commit_and_pr_title_come_from_the_task_not_the_internal_id():
    from src.agents.team_delivery import delivery_commit_message

    assert delivery_commit_message("dual-1", 1, "") == "team(dual-1): 第 1 轮"
    long_title = "给" * 100
    assert delivery_commit_message("dual-1", 2, long_title).splitlines()[0] == "给" * 71 + "…"
    message = delivery_commit_message("dual-1", 1, "\n## 修好 calc.add 的加法\n\n现在返回的是差。")
    assert message.splitlines()[0] == "修好 calc.add 的加法"     # 开 PR 时的标题取的就是这一行
    assert "现在返回的是差" in message and "VortoOne 开发交付：team(dual-1)" in message


def _set_quota(root, harness_id, **entry):
    from src.agents import harness_quotas

    store = harness_quotas._load_store(str(root))
    store[harness_id] = entry
    harness_quotas._save_store(str(root), store)


def test_block_reason_follows_the_recorded_reset_time(tmp_path):
    from datetime import datetime, timedelta, timezone

    from src.agents.harness_quotas import harness_block_reason

    now = 1_900_000_000.0
    assert harness_block_reason(str(tmp_path), "codex", now_ts=now) == ""
    _set_quota(tmp_path, "codex", rateLimitStatus="rate_limited", rateLimitedResetsAt=int(now + 1800))
    reason = harness_block_reason(str(tmp_path), "codex", name="Codex", now_ts=now)
    assert reason.startswith("Codex 的订阅额度用完了") and "30 分钟" in reason
    assert harness_block_reason(str(tmp_path), "codex", now_ts=now + 3600) == ""     # 过了刷新时间就放行

    window = {"remainingPercent": 0, "resetsAt": int(now + 7200), "durationMinutes": 300}
    _set_quota(tmp_path, "codex", windows=[window])
    assert "额度用完了" in harness_block_reason(str(tmp_path), "codex", now_ts=now)

    # 没有刷新时间的限流记录只拦一小时，不会把引擎永久挡住
    recent = datetime.fromtimestamp(now - 600, timezone.utc).isoformat()
    _set_quota(tmp_path, "codex", rateLimitStatus="rate_limited", lastRateLimitedAt=recent)
    assert harness_block_reason(str(tmp_path), "codex", now_ts=now)
    old = (datetime.fromtimestamp(now, timezone.utc) - timedelta(hours=2)).isoformat()
    _set_quota(tmp_path, "codex", rateLimitStatus="rate_limited", lastRateLimitedAt=old)
    assert harness_block_reason(str(tmp_path), "codex", now_ts=now) == ""


