"""Channel verification uses only a bounded snapshot and an isolated, fixed test runner."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

from src.agents import codex_channel_verify as checks
from tests.unit.test_codex_project_sync import git

TEST = "frontend/tests/change.test.ts"
LIB = "frontend/src/change.ts"
TAP = b"# tests 2\n# pass 2\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n"


@pytest.fixture
def delivery(tmp_path, isolated_personal_codex_git):
    repo = tmp_path / "repo"
    (repo / "frontend/tests").mkdir(parents=True)
    (repo / "frontend/src").mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    git(repo, "commit", "--allow-empty", "-qm", "base")
    (repo / LIB).write_bytes(b"export const n: number = 42;\r\n")
    (repo / TEST).write_text("""
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import {execFileSync} from "node:child_process";
import {n} from "../src/change";
test("secret-description", () => {
  console.log("secret-test-output");
  assert.equal(n, 42);
  assert.equal(process.env.TEST_SENTINEL, undefined);
  assert.throws(() => execFileSync("/usr/bin/true"));
  assert.throws(() => fs.writeFileSync("frontend/src/change.ts", ""));
  assert.throws(() => fs.readFileSync(OUTSIDE));
});
""".replace("OUTSIDE", json.dumps(str(repo / LIB))))
    (repo / "frontend/tests/linked.test.ts").symlink_to(repo / LIB)
    (repo / "frontend/node_modules").mkdir()
    (repo / "frontend/node_modules/injected.js").write_text("throw Error()")
    (repo / "frontend/.env").write_text("secret")
    git(repo, "add", "-f", "frontend")
    git(repo, "commit", "-qm", "first delivery")
    (repo / LIB).write_text("export const n: number = 3;")
    return repo, git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^")


def test_snapshot_is_pinned_to_git_blobs_not_checkout_or_symlinks(delivery, tmp_path):
    repo, head, _ = delivery
    dest = tmp_path / "snapshot"
    assert checks._snapshot(repo, head, [LIB], dest) == [TEST]
    assert {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()} == {TEST, LIB}
    assert (dest / LIB).read_bytes() == b"export const n: number = 42;\r\n"
    assert not checks._select(["frontend/src/../../change.ts", "frontend/tests/change.test.ts;cmd"], {TEST})


def test_without_a_supported_sandbox_never_fall_back_to_host(delivery, monkeypatch):
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")
    monkeypatch.setattr(checks.sys, "platform", "linux")
    monkeypatch.setattr(checks, "_run", lambda *_: pytest.fail("no host fallback"))
    result = checks.verify_delivery(*delivery)
    assert result["verified"] is None and result["verify_cmd"] == ""
    assert "系统不支持" in result["verify_output"]


def test_sandbox_probe_failure_never_runs_test_code(delivery, monkeypatch):
    calls = []
    monkeypatch.setattr(checks.sys, "platform", "darwin")
    monkeypatch.setattr(checks, "_SANDBOX", sys.executable)
    monkeypatch.setattr(checks, "_node", lambda _: Path(sys.executable))
    monkeypatch.setattr(checks, "_run", lambda root, node, args: calls.append(args) or (1, b"private"))
    result = checks.verify_delivery(*delivery)
    assert result["verified"] is None and "private" not in str(result)
    assert len(calls) == 1 and "--test" not in calls[0]


@pytest.mark.parametrize("status, output, expected", [
    (0, TAP, True), (1, TAP, False), (0, b"", False), (-1, b"", False), (0, TAP + TAP, False),
    (0, TAP.replace(b"pass 2", b"pass 0").replace(b"skipped 0", b"skipped 2"), None),
    (1, TAP.replace(b"pass 2", b"pass 1").replace(b"fail 0", b"fail 1"), False),
])
def test_only_complete_success_is_green_and_test_text_never_reaches_the_card(status, output, expected):
    result = checks._summary([TEST], status, b"private\n" + output)
    assert result["verified"] is expected
    assert result["verify_cmd"] == "node --test " + TEST
    assert "private" not in str(result)


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS Seatbelt")
def test_real_node_uses_read_only_commit_no_credentials_and_no_subprocess(delivery, monkeypatch):
    repo, head, base = delivery
    monkeypatch.setenv("TEST_SENTINEL", "private")
    result = checks.verify_delivery(repo, head, base)
    if result["verified"] is None and ("Node.js" in result["verify_output"] or "系统不支持" in result["verify_output"]):
        pytest.skip("this Mac does not have an available sandboxed Node")
    assert result["verified"] is True, result
    assert "1 项通过" in result["verify_output"] and "secret" not in str(result)
    git(repo, "add", LIB)
    git(repo, "commit", "-qm", "break check")
    failed = checks.verify_delivery(repo, git(repo, "rev-parse", "HEAD"), head)
    assert failed["verified"] is False
    assert "1 项失败" in failed["verify_output"] and "secret" not in str(failed)
