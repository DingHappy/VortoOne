"""macOS personal exec can follow a signed app update without migrating managed threads."""
import subprocess

import pytest

from src.agents import external_workers as workers


@pytest.fixture
def mac(tmp_path, monkeypatch):
    current = tmp_path / "installed"
    embedded = tmp_path / "embedded"
    for binary in (current, embedded):
        binary.write_text("fixture")
    monkeypatch.setattr(workers.sys, "platform", "darwin")
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    monkeypatch.delenv("VORTOONE_CODEX_BIN", raising=False)
    monkeypatch.delenv("VORTOONE_WORKER_HOME", raising=False)
    monkeypatch.setattr(workers, "_MAC_CODEX", str(embedded))
    monkeypatch.setattr(workers, "worker_binary", lambda _: str(current))
    probes = []
    values = {str(current): "0.172.0", str(embedded): "0.177.1", "signature": 0}

    def probe(argv, cwd, env):
        probes.append(argv[0])
        if argv[0] == "/usr/bin/codesign":
            assert "--verify" in argv and "--strict" in argv
            assert argv[-1] == str(embedded) and "subject.OU" in argv[-2]
            return subprocess.CompletedProcess(argv, values["signature"], b"", b"")
        assert argv[1:] == ["--version"] and env["CODEX_HOME"] == str(cwd)
        return subprocess.CompletedProcess(argv, 0, ("codex-cli " + values[argv[0]]).encode(), b"")

    monkeypatch.setattr(workers, "_personal_codex_check", probe)
    workers._prefer_mac_codex.cache_clear()
    yield str(current), str(embedded), probes, values
    workers._prefer_mac_codex.cache_clear()


def test_signed_newer_exec_and_usage_preserve_history_binary(mac, monkeypatch):
    from src.agents import codex_app_server, personal_codex_usage
    from src.workflow.staff import codex_external_catalog

    current, embedded, probes, values = mac
    assert workers._personal_codex_exec_binary() == personal_codex_usage._personal_codex_binary() == embedded
    assert probes == ["/usr/bin/codesign", embedded, current]
    assert codex_app_server._personal_codex_binary() == codex_external_catalog._personal_codex_binary() == current
    values[current] = "0.180.0"
    monkeypatch.setattr(workers, "personal_codex_status", lambda: "missing")
    workers.personal_codex_availability(refresh=True)
    assert workers._personal_codex_exec_binary() == current


def test_unverified_or_invalid_bundle_is_not_selected(mac):
    current, embedded, probes, values = mac
    values["signature"] = 1
    assert workers._personal_codex_exec_binary() == current
    assert probes == ["/usr/bin/codesign"]
    values["signature"] = 0
    values[embedded] = "bad"
    workers._prefer_mac_codex.cache_clear()
    assert workers._personal_codex_exec_binary() == current


@pytest.mark.parametrize("key,value", [
    ("VORTOONE_CODEX_BIN", "/explicit/codex"),
    ("VORTOONE_BUNDLED_DESKTOP", "0"),
    ("VORTOONE_WORKER_HOME", "/resident"),
])
def test_do_not_reselect_explicit_or_non_desktop_cli(mac, monkeypatch, key, value):
    current, _, probes, _ = mac
    monkeypatch.setenv(key, value)
    assert workers._personal_codex_exec_binary() == current
    assert not probes
