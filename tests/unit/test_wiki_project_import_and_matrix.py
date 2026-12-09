"""Tests for local project doc import into Wiki and unified Team Permissions Matrix."""

from __future__ import annotations

from src.workflow.members.registry import MemberRegistry
from tests.unit.test_app_wiki import _page
from tests.unit.test_member_agents import ORIGIN, OWNER_P, _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_team_channels import _create


def test_import_local_project_docs_into_wiki_and_audit(home, tmp_path, monkeypatch):
    owner, member, base = home["owner"], _join(home), home["base"]
    repo = tmp_path / "demo-repo"
    (repo / "docs" / "guides").mkdir(parents=True)
    (repo / "README.md").write_text("# Demo Repo\n\nOverview of demo project.\n", encoding="utf-8")
    (repo / "docs" / "guides" / "deploy.md").write_text("# Deploy Guide\n\nRun deploy.\n", encoding="utf-8")
    # Symlink outside repo must be skipped safely
    outside = tmp_path / "secret.md"
    outside.write_text("# Secret\n\nDo not read.\n", encoding="utf-8")
    (repo / "docs" / "escape.md").symlink_to(outside)

    monkeypatch.setattr(
        "src.workflow.wiki_project_import.load_resident_projects",
        lambda: [{"name": "demo-repo", "repo_root": str(repo), "port": 8080}],
    )

    url = f"{base}/wiki/import-project"
    # Member cannot import local project docs
    assert member.post(url, json={"projectName": "demo-repo"}, headers=ORIGIN).status_code == 403
    # Unknown project returns 404
    assert owner.post(url, json={"projectName": "missing"}, headers=ORIGIN).status_code == 404

    resp = owner.post(url, json={"projectName": "demo-repo"}, headers=ORIGIN)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["projectName"] == "demo-repo"
    assert payload["folder"] == "Projects/demo-repo"
    titles = {page["title"] for page in payload["created"]}
    assert titles == {"Demo Repo", "Deploy Guide"}
    assert "Secret" not in titles

    # Re-importing with default onConflict="skip" skips duplicates cleanly
    second = owner.post(url, json={"projectName": "demo-repo"}, headers=ORIGIN)
    assert second.status_code == 200
    assert second.json()["created"] == []
    assert set(second.json()["skipped"]) == {"Demo Repo", "Deploy Guide"}


def test_team_permissions_matrix_aggregates_roles_channels_agents_wiki_and_audits(home):
    owner = home["owner"]
    alice = _join(home, "alice@example.com", "Alice")
    base = home["base"]

    reg = MemberRegistry(home["root"])
    eng_role = reg.create_group(OWNER_P, "研发组", items=[])
    reg.set_member_groups(OWNER_P, alice.member_id, [eng_role])

    _create(home, "研发频道")
    page = _page(owner, base, title="发布规范", folder="Ops", body="发布检查清单")
    owner.put(
        f"{base}/wiki/folder-audience",
        json={"folder": "Ops", "audience": {"roleIds": [], "userIds": [alice.member_id]}},
        headers=ORIGIN,
    )
    owner.put(
        f"{base}/wiki/bulk/agents",
        json={"ids": [page["id"]], "agentIds": [home["agent"]["id"]]},
        headers=ORIGIN,
    )

    matrix_url = f"{base}/team/permissions-matrix"
    # Member cannot view Owner permissions matrix
    assert alice.get(matrix_url).status_code == 403

    resp = owner.get(matrix_url)
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    data = resp.json()

    assert any(r["id"] == eng_role and r["memberCount"] == 1 for r in data["roles"])
    assert any(m["id"] == alice.member_id and eng_role in m["roleIds"] for m in data["members"])
    assert any(c["name"] == "研发频道" for c in data["channels"])
    assert any(a["id"] == home["agent"]["id"] for a in data["agents"])
    assert any(f["folder"] == "Ops" and f["restricted"] is True and f["pageCount"] == 1 for f in data["wikiFolders"])
    assert data["wikiSummary"]["totalPages"] == 1
    assert data["wikiSummary"]["restrictedPages"] == 1
    assert len(data["recentAudits"]) >= 1
    assert any("Wiki 文件夹权限" in a["operation"] for a in data["recentAudits"])
