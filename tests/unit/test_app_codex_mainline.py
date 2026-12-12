"""The project picker previews one local Git base without reading a whole branch list."""
import json
import subprocess

import pytest

from src.agents import codex_project_sync, harness_review
from tests.unit.test_app_personal_codex import home, local_client  # noqa: F401


def test_mainline_preview_only_reads_the_selected_project_for_a_local_owner(home, local_client, monkeypatch, tmp_path):
    repo = tmp_path / "private-repo"
    repo.mkdir()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q", "-b", "main")
    git("-c", "user.name=Example", "-c", "user.email=owner@example.invalid",
        "commit", "-q", "--allow-empty", "-m", "private subject")
    git("switch", "-q", "-c", "wip")
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"projects": [{"name": "Example", "repo_root": str(repo), "port": 8910}]}))
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(registry))
    url = f"{home['base']}/projects/Example/branches?mainlineOnly=true"
    calls = []
    resolve = codex_project_sync.mainline

    def preview(root):
        calls.append(root)
        return resolve(root)

    monkeypatch.setattr(codex_project_sync, "mainline", preview)
    monkeypatch.setattr(harness_review, "list_project_branches", lambda *_: pytest.fail("read branch history"))
    assert home["client"].get(url).status_code == 403
    assert local_client.get(url, headers={"Authorization": "Bearer invalid"}).status_code in (401, 403)
    assert local_client.get(url.replace("Example", "Other")).json() == {}
    assert not calls

    response = local_client.get(url)
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"mainline": "main"}
    assert calls == [str(repo.resolve())]
    assert git("branch", "--show-current") == "wip"

    git("branch", "-d", "main")
    assert local_client.get(url).json() == {"mainline": "HEAD"}

    def failed(root):
        raise subprocess.CalledProcessError(128, ["git", root], stderr="private error")

    monkeypatch.setattr(codex_project_sync, "mainline", failed)
    assert local_client.get(url).json() == {}
