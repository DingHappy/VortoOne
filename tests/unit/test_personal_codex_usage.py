import os
import sys
from types import SimpleNamespace

import pytest

from src.agents import personal_codex_usage as usage


@pytest.fixture
def fake_codex(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.delenv("VORTOONE_WORKER_HOME", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("HTTPS_PROXY", "fixture-must-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-must-not-leak")
    monkeypatch.setenv("OPENAI_BASE_URL", "fixture-must-not-leak")
    binary = tmp_path / "codex"
    binary.write_text(f"#!{sys.executable}\n" + '''
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
home = Path(os.environ["CODEX_HOME"])
assert "fixture-must-not-leak" not in os.environ.values()
if args == ["--version"]:
    print("codex-cli 0.172.0")
elif args[0] == "login":
    assert args[-1] == "status"
    print("Not logged in" if (home / "signed-out").exists() else "Logged in using ChatGPT", file=sys.stderr)
else:
    assert args[:3] == ["app-server", "--stdio", "--strict-config"]
    assert 'chatgpt_base_url="https://chatgpt.com/backend-api/"' in args
    assert 'forced_login_method="chatgpt"' in args and 'model_provider="openai"' in args
    assert 'features.hooks=false' in args and 'otel.exporter="none"' in args
    assert Path.cwd() != home
    assert "log_dir=" + json.dumps(str(Path.cwd())) in args
    assert not any(arg.startswith("sqlite_home=") for arg in args)
    (home / "pid").write_text(str(os.getpid()))
    read = lambda: json.loads(sys.stdin.readline())
    reply = lambda obj: print(json.dumps(obj), flush=True)
    assert read() == {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "vortoone", "version": "1"}}}
    reply({"id": 1, "result": {"fixture": "never returned"}})
    assert read() == {"method": "initialized"}
    assert read() == {"id": 2, "method": "account/rateLimits/read"}
    reply({"method": "account/rateLimits/updated", "params": {"ignored": True}})
    if (home / "failure").exists():
        reply({"id": 2, "error": {"code": -32600, "message": "fixture-sensitive-error"}})
    elif (home / "timeout").exists():
        time.sleep(20)
    else:
        reply({"id": 2, "result": {"accountId": "fixture-account", "rateLimits": {"planType": "fixture-plan"},
            "rateLimitsByLimitId": {"codex": {"limitId": "codex", "primary": {
                "usedPercent": 37, "windowDurationMins": 300, "resetsAt": 1796000000},
                "secondary": {"usedPercent": 12, "windowDurationMins": 10080}},
              "codex_other": {"primary": {"usedPercent": 99}}}}})
    assert sys.stdin.read() == ""
''', encoding="utf-8")
    binary.chmod(0o700)
    monkeypatch.setattr(usage, "_personal_codex_binary", lambda: str(binary))
    return tmp_path


def test_usage_reads_only_general_windows_and_reaps_server(fake_codex):
    assert usage.personal_codex_usage() == {"windows": [
        {"remainingPercent": 63, "durationMinutes": 300, "resetsAt": 1796000000},
        {"remainingPercent": 88, "durationMinutes": 10080, "resetsAt": None},
    ]}
    assert {path.name for path in fake_codex.iterdir()} == {"codex", "pid"}
    with pytest.raises(ProcessLookupError):
        os.kill(int((fake_codex / "pid").read_text()), 0)


@pytest.mark.parametrize("mode", ["failure", "timeout"])
def test_server_failure_is_sanitized_and_reaps_server(fake_codex, monkeypatch, mode):
    (fake_codex / mode).touch()
    monkeypatch.setattr(usage, "_RPC_TIMEOUT", 0.5)
    with pytest.raises(usage.PersonalCodexUsageUnavailable, match="暂时无法读取 Codex 用量") as caught:
        usage.personal_codex_usage()
    assert "fixture" not in str(caught.value)
    with pytest.raises(ProcessLookupError):
        os.kill(int((fake_codex / "pid").read_text()), 0)


def test_signed_out_never_starts_server(fake_codex):
    (fake_codex / "signed-out").touch()
    with pytest.raises(usage.PersonalCodexUsageUnavailable, match="登录"):
        usage.personal_codex_usage()
    assert not (fake_codex / "pid").exists()


def test_legacy_weekly_only_window_does_not_assume_duration_or_expose_other_buckets():
    assert usage._windows({"rateLimits": {
        "primary": {"usedPercent": 120, "windowDurationMins": 10080, "resetsAt": True},
        "secondary": {"usedPercent": float("inf")},
    }}) == [{"remainingPercent": 0, "durationMinutes": 10080, "resetsAt": None}]
    with pytest.raises(usage.PersonalCodexUsageUnavailable):
        usage._windows({"rateLimits": {"limitId": "codex_other", "primary": {"usedPercent": 1}}})
