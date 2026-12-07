"""The private Antigravity adapter reuses ACP without starting the real CLI."""
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents.backends import antigravity
from src.agents.backends.acp import AcpError, AcpResult


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(antigravity, "_binary", lambda: "/opt/bin/agy")
    monkeypatch.setattr(antigravity, "resolve_sandbox",
                        lambda **kwargs: SimpleNamespace(isolated=True, backend="seatbelt"))
    return tmp_path


async def test_personal_antigravity_launch_has_empty_workspace_and_no_inherited_env(desktop, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "unrelated-fixture")
    monkeypatch.setenv("VORTOONE_PROVIDER_GEMINI_KEY", "another-fixture")
    monkeypatch.setenv("AGY_ADC_AUTH", "true")
    monkeypatch.setenv("HTTPS_PROXY", "http://override.invalid")
    monkeypatch.setattr(antigravity, "sandboxed_exec_argv", lambda root, argv, *, backend: [backend, root, *argv])
    calls = []

    class Session:
        def __init__(self, argv, *, cwd, env):
            calls.append((argv, cwd, env))
            assert list(Path(cwd).iterdir()) == []
            assert Path(env["HOME"]).parent == Path(cwd).parent

        async def run(self, prompt, *, timeout):
            assert prompt == "Test text." and timeout == 120
            return AcpResult(text="Answer", stop_reason="end_turn", tool_calls=[{"title": "private"}])

    monkeypatch.setattr(antigravity, "AcpSession", Session)
    receipt = await antigravity.run_personal_antigravity("Test text.")
    assert (receipt.text, receipt.stop_reason, receipt.tool_calls) == ("Answer", "end_turn", [])
    assert await antigravity.personal_antigravity_status() == "ready"
    (argv, cwd, env), = calls
    assert argv[:4] == ["seatbelt", str(Path(cwd).parent), "/opt/bin/agy", "acp"]
    assert "--sandbox" in argv and "--include-default-customizations=false" in argv
    assert argv[argv.index("--gemini-dir") + 1] == str(desktop / ".vortoone" / "antigravity")
    assert set(env) == {"HOME", "PATH", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                        "XDG_CACHE_HOME"}
    assert not Path(cwd).exists()
    settings = desktop / ".vortoone" / "antigravity" / "antigravity-cli" / "settings.json"
    assert settings.stat().st_mode & 0o777 == 0o600
    policy = settings.read_text()
    assert '"command(*)"' in policy and '"read_file(*)"' in policy and '"useG1Credits": false' in policy


@pytest.mark.parametrize("result, expected", [
    (AcpResult(error="框架报错：Authentication required"), "连接 Antigravity"),
    (AcpResult(error="raw token", text="partial"), "没有取得"),
    (AcpResult(text="partial", stop_reason="cancelled"), "已取消"),
    (AcpResult(stop_reason="end_turn"), "没有取得"),
])
async def test_failed_or_incomplete_turn_returns_sanitized_receipt(desktop, monkeypatch, result, expected):
    monkeypatch.setattr(antigravity, "sandboxed_exec_argv", lambda *args, **kwargs: [])
    profile_home = desktop / "Antigravity profile"
    monkeypatch.setattr(Path, "home", lambda: profile_home)

    class Session:
        def __init__(self, *_args, **_kwargs):
            pass

        async def run(self, *_args, **_kwargs):
            return result

    monkeypatch.setattr(antigravity, "AcpSession", Session)
    receipt = await antigravity.run_personal_antigravity("Hello")
    assert expected in receipt.error and not receipt.text
    assert "raw token" not in receipt.error
    assert receipt.stop_reason == ("cancelled" if result.stop_reason == "cancelled" else "")
    if result.error == "框架报错：Authentication required":
        assert str(profile_home) not in receipt.error and "--login" not in receipt.error


async def test_approved_turn_requiring_login_clears_cached_connection(desktop, monkeypatch):
    monkeypatch.setattr(antigravity, "_verified_connection", ("/opt/bin/agy", desktop))
    monkeypatch.setattr(antigravity, "sandboxed_exec_argv", lambda root, argv, *, backend: argv)

    async def run(*_args, **_kwargs):
        return AcpResult(error="框架报错：Authentication required")

    monkeypatch.setattr(antigravity.AcpSession, "run", run)
    assert await antigravity.personal_antigravity_status() == "ready"
    assert "连接 Antigravity" in (await antigravity.run_personal_antigravity("Hello")).error
    assert await antigravity.personal_antigravity_status() == "check_required"


async def test_unsafe_profile_is_preserved_and_not_launched(desktop, monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail("must not launch without the expected policy")

    monkeypatch.setattr(antigravity, "AcpSession", unexpected)
    config = antigravity._prepare_profile() / "antigravity-cli" / "settings.json"
    configuration = '{"permissions": {"allow": ["command(*)"]}}'
    config.write_text(configuration)
    receipt = await antigravity.run_personal_antigravity("Hello")
    assert receipt.error and config.read_text() == configuration


async def test_no_sandbox_does_not_create_profile_or_launch(desktop, monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail("must not launch without OS sandbox")

    monkeypatch.setattr(antigravity, "AcpSession", unexpected)
    monkeypatch.setattr(antigravity, "resolve_sandbox",
                        lambda **kwargs: SimpleNamespace(isolated=False, backend=""))
    receipt = await antigravity.run_personal_antigravity("Hello")
    assert receipt.error and not (desktop / ".vortoone").exists()


@pytest.fixture
def oauth_fixture(desktop, monkeypatch):
    pytest.importorskip("fcntl")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/fixture.json")
    monkeypatch.setattr(antigravity, "sandboxed_exec_argv", lambda root, argv, *, backend: [backend, root, *argv])
    launches = []
    closed = []

    async def start(session):
        launches.append(session)

    async def close(session):
        closed.append(session)

    monkeypatch.setattr(antigravity.AcpSession, "_start", start)
    monkeypatch.setattr(antigravity.AcpSession, "_close", close)
    return desktop, launches, closed


@pytest.mark.parametrize("already_ready", [False, True])
async def test_connect_checks_ready_then_only_authenticates_if_needed(oauth_fixture, monkeypatch, already_ready):
    desktop, launches, closed = oauth_fixture
    requests = []
    home = desktop / ".vortoone" / "antigravity"
    ready = already_ready

    async def request(session, method, params):
        nonlocal ready
        requests.append(method)
        assert all(key not in session.env for key in ("GEMINI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS"))
        assert session.argv[session.argv.index("--gemini-dir") + 1] == str(home)
        if method == "initialize":
            assert params["clientCapabilities"] == {
                "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False,
            }
            return {"protocolVersion": 1, "authMethods": [{"id": "oauth-personal"}]}
        if method == "session/new":
            assert params == {"cwd": session.cwd, "mcpServers": []}
            assert list(Path(session.cwd).iterdir()) == []
            if not ready:
                raise AcpError("框架报错：Authentication required")
            return {"sessionId": "mock-session"}
        assert method == "authenticate" and params == {"methodId": "oauth-personal"}
        ready = True
        return {"private": "discarded"}

    monkeypatch.setattr(antigravity.AcpSession, "_request", request)
    receipt = await antigravity.connect_personal_antigravity()
    assert receipt.stop_reason == "authenticated" and not receipt.error and not receipt.text
    expected = ["initialize", "session/new"]
    if not already_ready:
        expected += ["initialize", "authenticate", "initialize", "session/new"]
    assert requests == expected and closed == launches
    assert await antigravity.personal_antigravity_status() == "ready"
    assert requests == expected and closed == launches
    if not already_ready:
        initial, oauth, verification = launches
        assert oauth.argv[1] == str(home)
        assert initial.argv[1] == str(Path(initial.cwd).parent)
        assert verification.argv[1] == str(Path(verification.cwd).parent)
        assert len({session.env["HOME"] for session in launches}) == 3


@pytest.mark.parametrize("signed_in", [True, False])
async def test_verify_existing_login_never_starts_oauth(oauth_fixture, monkeypatch, signed_in):
    _, launches, closed = oauth_fixture
    requests = []
    monkeypatch.setattr(antigravity, "_verified_connection", None)

    async def request(_session, method, _params):
        requests.append(method)
        if method == "initialize":
            return {"protocolVersion": 1}
        assert method == "session/new"
        if not signed_in:
            raise AcpError("框架报错：Authentication required")
        return {"sessionId": "mock-session"}

    monkeypatch.setattr(antigravity.AcpSession, "_request", request)
    result = await antigravity.connect_personal_antigravity(verify_only=True)
    assert result.stop_reason == ("authenticated" if signed_in else "login_required")
    assert await antigravity.personal_antigravity_status() == ("ready" if signed_in else "check_required")
    assert requests == ["initialize", "session/new"] and closed == launches


async def test_status_never_starts_cli_or_creates_profile(oauth_fixture):
    desktop, launches, closed = oauth_fixture
    for _ in range(2):
        assert await antigravity.personal_antigravity_status() == "check_required"
    assert not launches and not closed and not (desktop / ".vortoone").exists()


async def test_first_connect_initializes_only_the_private_profile(oauth_fixture, monkeypatch):
    desktop, launches, closed = oauth_fixture
    profile = desktop / ".vortoone" / "antigravity"
    installation_id = profile / "antigravity-cli" / "installation_id"
    authenticated = False

    async def request(session, method, _params):
        nonlocal authenticated
        if method == "initialize":
            return {"protocolVersion": 1, "authMethods": [{"id": "oauth-personal"}]}
        writable = session.argv[1] == str(profile)
        if method == "authenticate":
            assert writable and installation_id.is_file()
            authenticated = True
            return {}
        assert method == "session/new"
        if not installation_id.exists():
            if not writable:
                raise AcpError(f"框架报错：Failed to start Antigravity: open {installation_id}: operation not permitted")
            installation_id.write_text("fixture installation ID")
        if not authenticated:
            raise AcpError("框架报错：Authentication required")
        return {"sessionId": "initialized-session"}

    monkeypatch.setattr(antigravity.AcpSession, "_request", request)
    assert await antigravity.personal_antigravity_status() == "check_required"
    assert not installation_id.exists() and not authenticated and not launches
    assert (await antigravity.connect_personal_antigravity()).stop_reason == "authenticated"
    assert closed == launches
    assert [session.argv[1] == str(profile) for session in launches] == [False, True, False, True, False]


async def test_unrelated_profile_error_does_not_enable_writes(oauth_fixture, monkeypatch):
    desktop, launches, _ = oauth_fixture
    profile = desktop / ".vortoone" / "antigravity"

    async def request(_session, method, _params):
        if method == "initialize":
            return {"protocolVersion": 1}
        raise AcpError(f"框架报错：open {profile / 'unexpected-file'}: operation not permitted")

    monkeypatch.setattr(antigravity.AcpSession, "_request", request)
    receipt = await antigravity.connect_personal_antigravity()
    assert receipt.error and not receipt.stop_reason
    assert len(launches) == 1 and launches[0].argv[1] != str(profile)


@pytest.mark.parametrize("failure", ["not-advertised", "terminal", "not-persisted", "missing-receipt", "wrong-session-id"])
async def test_connect_never_reports_unverified_authentication(oauth_fixture, monkeypatch, failure):
    _, launches, closed = oauth_fixture
    called = []

    async def request(_session, method, params):
        called.append(method)
        if method == "initialize":
            return {"protocolVersion": 1, "authMethods": [
                {"id": "oauth-business" if failure == "not-advertised" else "oauth-personal",
                 "type": "terminal" if failure == "terminal" else "agent"},
            ]}
        if method == "authenticate":
            assert params == {"methodId": "oauth-personal"}
            return None if failure == "missing-receipt" else {}
        assert method == "session/new"
        if failure == "wrong-session-id":
            return {"sessionId": 123}
        raise AcpError("框架报错：Authentication required")

    monkeypatch.setattr(antigravity.AcpSession, "_request", request)
    receipt = await antigravity.connect_personal_antigravity()
    assert not receipt.stop_reason and receipt.error and not receipt.text
    assert ("authenticate" in called) == (failure in {"not-persisted", "missing-receipt"})
    assert closed == launches


async def test_connect_timeout_closes_process_and_unlocks_profile(oauth_fixture, monkeypatch):
    _, launches, closed = oauth_fixture
    pending = asyncio.Event()

    async def request(_session, _method, _params):
        await pending.wait()

    monkeypatch.setattr(antigravity.AcpSession, "_request", request)
    receipt = await antigravity.connect_personal_antigravity(timeout=0.05)
    assert "超时" in receipt.error and not receipt.stop_reason
    assert len(launches) == 1 and closed == launches

    async def ready(_session, method, _params):
        return {"protocolVersion": 1} if method == "initialize" else {"sessionId": "mock-session"}

    monkeypatch.setattr(antigravity.AcpSession, "_request", ready)
    assert (await antigravity.connect_personal_antigravity()).stop_reason == "authenticated"


async def test_another_connect_returns_busy_without_starting(oauth_fixture):
    fcntl = pytest.importorskip("fcntl")
    _, launches, _ = oauth_fixture
    directory = antigravity._prepare_profile()
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        receipt = await antigravity.connect_personal_antigravity()
        assert receipt.stop_reason == "busy" and receipt.error and not launches
    finally:
        os.close(fd)
