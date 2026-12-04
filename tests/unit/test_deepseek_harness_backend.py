"""Synthetic checks for the personal DeepSeek Harness backend."""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from src.agents.backends import deepseek_harness as harness
from src.agents.backends.acp import AcpResult
from src.llm import desktop_models
from src.llm.desktop_models import DesktopModel


@pytest.fixture(autouse=True)
def model_environment(monkeypatch):
    monkeypatch.delenv("VORTOONE_BUNDLED_DESKTOP", raising=False)
    for name in tuple(os.environ):
        if name.startswith(("VORTOONE_PROVIDER_", "OPENAI_", "ANTHROPIC_", "DEEPSEEK_")):
            monkeypatch.delenv(name)
    monkeypatch.setattr(desktop_models, "saved", lambda: (None, ()))


@pytest.fixture
def local_harness(tmp_path, monkeypatch):
    monkeypatch.setattr(harness.sys, "platform", "darwin")
    monkeypatch.setattr(harness, "worker_home", lambda: None)
    app = tmp_path / "DeepSeek Harness.app"
    binary = app / harness._CLI
    binary.parent.mkdir(parents=True)
    binary.write_text("fixture CLI")
    binary.chmod(0o700)
    monkeypatch.setattr(harness, "_APP", app)
    monkeypatch.setattr(harness, "_check_vendor_signature", lambda _app: True)
    monkeypatch.setattr(harness, "resolve_sandbox",
                        lambda **_kwargs: SimpleNamespace(isolated=True, backend="seatbelt"))
    return app, binary


def test_codesign_verifies_pinned_vendor_and_bundle_without_inherited_env(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(harness.subprocess, "run", run)
    assert harness._check_vendor_signature(Path("/fixture/DeepSeek Harness.app"))
    (args, kwargs), = calls
    assert args[:6] == ["/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", "=" + harness._REQUIREMENT]
    assert 'identifier "com.deepseek.dsh"' in args[5] and "NAN929V4UM" in args[5]
    assert "anchor apple generic" in args[5]
    assert set(kwargs["env"]) == {"PATH", "LC_ALL"}
    assert kwargs["stdout"] == kwargs["stderr"] == harness.subprocess.DEVNULL


async def test_untrusted_app_never_loads_key_or_starts_acp(local_harness, monkeypatch):
    monkeypatch.setattr(harness, "_check_vendor_signature", lambda _app: False)

    def unexpected(*_args, **_kwargs):
        pytest.fail("an untrusted CLI may not receive a credential")

    monkeypatch.setattr(harness, "_official_credentials", unexpected)
    monkeypatch.setattr(harness, "AcpSession", unexpected)
    assert await harness.personal_deepseek_harness_status() == "cli_untrusted"
    assert (await harness.run_personal_deepseek_harness("Synthetic")).stop_reason == "cli_untrusted"


async def test_missing_cli_and_disabled_sandbox_have_distinct_local_statuses(local_harness, monkeypatch):
    app, _ = local_harness
    monkeypatch.setattr(harness, "_APP", app.parent / "nonexistent.app")
    assert await harness.personal_deepseek_harness_status() == "cli_missing"
    monkeypatch.setattr(harness, "_APP", app)
    monkeypatch.setattr(harness, "resolve_sandbox",
                        lambda **_kwargs: SimpleNamespace(isolated=False, backend=""))
    assert await harness.personal_deepseek_harness_status() == "sandbox_unavailable"


@pytest.mark.parametrize("base", [
    "https://relay.example/v1",
    "https://api.deepseek.com.example/v1",
    "https://someone@api.deepseek.com",
    "http://api.deepseek.com",
    "https://api.deepseek.com/v1?x",
])
async def test_relay_and_lookalike_endpoints_do_not_supply_a_key(local_harness, monkeypatch, base):
    monkeypatch.setenv("OPENAI_API_BASE", base)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-relay-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", base)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-alias-key")
    assert await harness.personal_deepseek_harness_status() == "key_missing"
    assert await harness.personal_deepseek_harness_key_binding() is None


async def test_additional_official_native_profile_supplies_key_without_replacing_default(local_harness, monkeypatch):
    default = DesktopModel("chat", "https://relay.example/v1", "other-model", "fixture-relay")
    deepseek = DesktopModel("harness", "https://api.deepseek.com/v1/", "deepseek-v4-pro", "fixture-deepseek")
    monkeypatch.setattr(desktop_models, "saved", lambda: (default, (default, deepseek)))
    assert await harness.personal_deepseek_harness_status() == "ready"
    binding = await harness.personal_deepseek_harness_key_binding()
    assert binding == harness._binding("fixture-deepseek")
    assert "fixture" not in binding

    second = DesktopModel("second", "https://api.deepseek.com", "deepseek-flash", "fixture-deepseek-second")
    monkeypatch.setattr(desktop_models, "saved", lambda: (default, (default, deepseek, second)))
    assert await harness.personal_deepseek_harness_status() == "key_choice_required"


async def test_remembers_harness_only_credential_and_never_falls_back_to_another_account(
    local_harness, tmp_path, monkeypatch,
):
    default = DesktopModel("chat", "https://relay.example/v1", "other-model", "fixture-relay")
    first = DesktopModel("one", "https://api.deepseek.com/v1", "deepseek-a", "fixture-key-1")
    second = DesktopModel("two", "https://api.deepseek.com", "deepseek-b", "fixture-key-2")
    models = [default, first, second]
    monkeypatch.setattr(desktop_models, "saved", lambda: (default, tuple(models)))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    monkeypatch.chdir(tmp_path)

    view = await harness.personal_deepseek_harness_view()
    assert view == {
        "status": "key_choice_required", "credentialId": None,
        "credentials": [{"id": model.choice, "label": model.model} for model in (first, second)],
    }
    with pytest.raises(ValueError):
        harness.select_personal_deepseek_harness_credential(default.choice)
    harness.select_personal_deepseek_harness_credential(second.choice)
    assert (tmp_path / ".vortoone" / "deepseek-harness-credential").read_text() == second.choice
    assert await harness.personal_deepseek_harness_key_binding() == harness._binding(second.api_key)
    assert (await harness.personal_deepseek_harness_view())["credentialId"] == second.choice
    assert desktop_models.saved()[0] == default
    monkeypatch.setenv("OPENAI_API_BASE", first.base_url)
    monkeypatch.setenv("OPENAI_API_KEY", first.api_key)
    assert await harness.personal_deepseek_harness_key_binding() == harness._binding(second.api_key)
    with pytest.raises(ValueError):
        harness.select_personal_deepseek_harness_credential("provider:default")

    models.remove(second)
    assert await harness.personal_deepseek_harness_key_binding() is None
    assert (await harness.personal_deepseek_harness_view())["status"] == "key_choice_required"
    harness.select_personal_deepseek_harness_credential(first.choice)
    assert await harness.personal_deepseek_harness_key_binding() == harness._binding(first.api_key)


def test_desktop_reuses_the_official_deepseek_tui_key_without_overriding_explicit_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    directory = tmp_path / ".deepseek"
    directory.mkdir()
    config = directory / "config.toml"
    config.write_text('api_key = "tui-key"\n')
    monkeypatch.setattr(desktop_models, "saved", lambda: (None, ()))
    for field in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "OPENAI_API_KEY", "OPENAI_API_BASE",
                  "VORTOONE_PROVIDER_DEEPSEEK_BASE", "VORTOONE_PROVIDER_DEEPSEEK_KEY"):
        monkeypatch.delenv(field, raising=False)
    assert harness._official_key() == "tui-key"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "explicit-key")
    assert harness._official_key() == "explicit-key"
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    config.write_text('api_key = "tui-key"\nbase_url = "https://relay.example/v1"\n')
    assert not harness._official_key()


async def test_changed_credential_binding_is_blocked_before_launch(local_harness, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-before")
    prior = await harness.personal_deepseek_harness_key_binding()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-after")

    def unexpected(*_args, **_kwargs):
        pytest.fail("changed credential needs new approval")

    monkeypatch.setattr(harness, "AcpSession", unexpected)
    result = await harness.run_personal_deepseek_harness("Synthetic", credential_binding=prior)
    assert result.stop_reason == "credential_changed" and not result.text
    assert "fixture" not in result.error


async def test_launch_uses_only_official_provider_with_fresh_home_and_text_only_patch(local_harness, monkeypatch):
    _, binary = local_harness
    monkeypatch.setenv("VORTOONE_PROVIDER_DEEPSEEK_BASE", "https://api.deepseek.com/v1")
    monkeypatch.setenv("VORTOONE_PROVIDER_DEEPSEEK_KEY", "fixture-personal-key")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-relay")
    monkeypatch.setenv("HTTPS_PROXY", "http://override.invalid")
    monkeypatch.setenv("DSH_HOME", "/private/profile")
    monkeypatch.setattr(harness, "sandboxed_exec_argv", lambda root, argv, *, backend: [backend, root, *argv])
    calls = []

    class Session:
        def __init__(self, argv, *, cwd, env, decide):
            calls.append((argv, cwd, env))
            assert decide(object()) is False
            assert argv[:3] == ["seatbelt", str(Path(cwd).parent), str(binary)]
            assert argv[-2:] == ["--profile", "acp"]
            assert list(Path(cwd).iterdir()) == []
            assert list(Path(env["DSH_HOME"]).iterdir()) == []
            assert Path(env["DSH_HOME"]).parent == Path(env["HOME"])
            patch_file = Path(argv[argv.index("--patch") + 1])
            rows = {row["id"]: row for row in yaml.safe_load(patch_file.read_text())}
            assert rows["session-log-deepseek"]["config"] == {"enabled": False}
            assert rows["plugin-package-inventory-deepseek"]["config"] == {"enabled": False}
            for row in ("tool-web", "tool-bash", "tool-fs", "tool-mcp", "tool-agent-team", "tool-working-directory", "cua-macos"):
                assert rows[row]["disabled"] is True
            assert rows["acp"]["config"] == {"provider": "deepseek-official", "model": "deepseek-flash"}
            assert env["DSH_TELEMETRY_DISABLED"] == "1" and env["DSH_PERMISSION_MODE"] == "read-only"
            assert env["DEEPSEEK_BASE_URL"] == "https://api.deepseek.com/anthropic"
            assert env["DEEPSEEK_API_KEY"] == "fixture-personal-key"
            assert {"HTTPS_PROXY", "OPENAI_API_KEY", "VORTOONE_PROVIDER_DEEPSEEK_KEY"}.isdisjoint(env)
            assert "fixture-personal-key" not in patch_file.read_text()

        async def run(self, prompt, *, timeout):
            assert prompt == "Synthetic private prompt." and timeout == 120
            return AcpResult(text="Synthetic response", stop_reason="end_turn")

    monkeypatch.setattr(harness, "AcpSession", Session)
    binding = await harness.personal_deepseek_harness_key_binding()
    result = await harness.run_personal_deepseek_harness("Synthetic private prompt.", credential_binding=binding)
    assert result.text == "Synthetic response" and result.stop_reason == "end_turn"
    assert len(calls) == 1 and not Path(calls[0][1]).exists()


@pytest.mark.parametrize("upstream, reason", [
    (AcpResult(error="fixture-personal-key", text="Unfinished"), ""),
    (AcpResult(text="Unfinished", stop_reason="cancelled"), "cancelled"),
    (AcpResult(text="Unfinished", stop_reason="end_turn", tool_calls=[{"kind": "read"}]), ""),
])
async def test_private_diagnostics_and_tool_results_are_not_returned(local_harness, monkeypatch, upstream, reason):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-personal-key")
    monkeypatch.setattr(harness, "sandboxed_exec_argv", lambda *_args, **_kwargs: [])

    class Session:
        def __init__(self, *_args, **_kwargs):
            pass

        async def run(self, *_args, **_kwargs):
            return upstream

    monkeypatch.setattr(harness, "AcpSession", Session)
    result = await harness.run_personal_deepseek_harness("Synthetic")
    assert result.error and "fixture" not in result.error
    assert not result.text and result.stop_reason == reason
