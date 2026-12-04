"""Trusted recovery decisions and their propagation; entirely offline."""

from dataclasses import replace
from pathlib import Path

import pytest

from src.agents.backends.execution import ExecutionFailure, ExecutionRef, ExecutionResult, ExecutionSnapshot, ExecutionState
from src.agents.backends.recovery import RecoveryRequired, decide_failure_recovery


def failed():
    return ExecutionSnapshot(ExecutionRef("test.vendor", "host/runtime", "attempt"), ExecutionState.FAILED, 1,
                             error=ExecutionFailure("unavailable", "unavailable", effect="not_started"))


def uncertain():
    return replace(failed(), error=ExecutionFailure("rate_limited", "quota", effect="possible"))


def test_only_confirmed_not_started_failure_can_use_a_fallback():
    source = failed()
    decision = decide_failure_recovery(source, expected_ref=source.ref, unavailable=True)
    assert decision.action == "fallback" and decision.reason == "not_started_unavailable"
    assert decide_failure_recovery(source, expected_ref=source.ref, unavailable=False).action == "fail"


@pytest.mark.parametrize("state", list(ExecutionState))
def test_non_failed_states_never_authorize_a_fallback(state):
    source = replace(failed(), state=state)
    decision = decide_failure_recovery(source, expected_ref=source.ref, unavailable=True)
    assert (decision.action == "fallback") == (state == ExecutionState.FAILED)


@pytest.mark.parametrize("effect", ["possible", "unknown"])
def test_availability_does_not_override_effect_uncertainty(effect):
    source = replace(failed(), error=ExecutionFailure("rate_limited", "quota", effect=effect))
    assert decide_failure_recovery(source, expected_ref=source.ref, unavailable=True).action == "inspect"


@pytest.mark.parametrize("field,value", [
    ("backend_id", "other"), ("instance_id", "other-host"), ("run_id", "another-attempt"),
    ("task_id", "another-task"), ("session_id", "another-session"), ("turn_id", "another-turn"),
])
def test_identity_mismatch_is_not_a_retry_grant(field, value):
    source = failed()
    expected = replace(source.ref, **{field: value})
    assert decide_failure_recovery(source, expected_ref=expected, unavailable=True).reason == "identity_unconfirmed"


def test_missing_error_conflicting_result_and_explicit_refusal_are_conservative():
    source = failed()
    for changed in (replace(source, error=None), replace(source, result=ExecutionResult("partial work"))):
        assert decide_failure_recovery(changed, expected_ref=source.ref, unavailable=True).action == "inspect"
    denied = replace(source, error=ExecutionFailure("denied", "no", retryable=False, effect="not_started"))
    assert decide_failure_recovery(denied, expected_ref=source.ref, unavailable=True).action == "fail"
    assert decide_failure_recovery(None, expected_ref=source.ref, unavailable=True).action == "inspect"


@pytest.mark.parametrize("entry", ["isolated", "dependent", "generic"])
async def test_uncertain_attempt_retains_worktree_and_reuse_cannot_delete_it(tmp_path, monkeypatch, entry):
    from src.agents import worktree
    from tests.unit.test_worktree import _init_repo

    _init_repo(tmp_path)
    factories, calls = [], []

    class PartialAttempt:
        """An attempt that changed files and then failed with effects unknown."""

        def __init__(self, root):
            self.root = root

        async def run_turn(self, message, *args, **kwargs):
            calls.append(self.root)
            (Path(self.root) / "partial.txt").write_text("retained change")
            raise RecoveryRequired("quota after start", uncertain())

    def build(root):
        return PartialAttempt(root)

    async def invoke():
        if entry == "isolated":
            return await worktree.run_isolated_task(str(tmp_path), "wt-recovery", "do work", build)
        if entry == "dependent":
            return await worktree.run_dependent_on_branch(str(tmp_path), "wt-recovery", "recovery-branch",
                                                          "do work", build, "work")
        return await worktree.in_worktree(str(tmp_path), "wt-recovery", lambda path: build(str(path)).run_turn("do work"))

    if entry == "dependent":
        worktree.ensure_branch(tmp_path, "recovery-branch")
        result = await invoke()
        assert result["failure_kind"] == "recovery_required"
    else:
        with pytest.raises(RecoveryRequired):
            await invoke()
    retained = tmp_path / ".vortoone" / "worktrees" / "wt-recovery"
    try:
        assert (retained / "partial.txt").read_text() == "retained change"
        assert not (tmp_path / "partial.txt").exists() and not factories and len(calls) == 1
        with pytest.raises(RuntimeError, match="已存在"):
            await invoke()
        assert (retained / "partial.txt").exists() and len(calls) == 1
    finally:
        worktree.remove_worktree(tmp_path, retained)  # Explicit fixture cleanup, after inspecting the attempt.


