"""Tests for Wiki v2 section chunking, SQLite FTS5, optional Embedding RRF hybrid search, and Owner allowExpand."""

from __future__ import annotations

from src.workflow.wiki_index import chunk_markdown
from src.workflow.wiki_recall import format_wiki_recall_block, recall_wiki_for_agent
from tests.unit.test_app_wiki import _page
from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401 - pytest fixture


def test_chunk_markdown_splits_headings_and_preserves_fenced_code():
    md = (
        "# Overview\n\nIntro paragraph.\n\n"
        "## 部署流程\n\n执行 blue-green 发布。\n\n"
        "```bash\n# not a heading\necho ok\n```\n\n"
        "### 回滚步骤\n\n切换流量到上一版本。"
    )
    chunks = chunk_markdown(md)
    sections = [c["section"] for c in chunks]
    assert sections == ["Overview", "部署流程", "回滚步骤"]
    assert "# not a heading" in chunks[1]["body"]
    assert all(c["chunk_hash"] for c in chunks)


def test_fulltext_fts5_and_hybrid_embedding_rrf_respect_pre_filtering_acl(home, monkeypatch):
    owner = home["owner"]
    alice = _join(home, "alice@example.com", "Alice")
    bob = _join(home, "bob@example.com", "Bob")
    base = home["base"]
    wiki_url = f"{base}/wiki"
    agent_id = home["agent"]["id"]
    owner_id = owner.get("/api/app/me").json()["user"]["id"]

    public_page = _page(
        owner,
        base,
        title="Release Handbook",
        folder="Ops",
        body="## Canary Rollout\n\nDeploy to 10% traffic first.\n\n## Rate Limit Recovery\n\nWait for quota reset.",
    )
    secret_page = _page(
        owner,
        base,
        title="Secret Incident Notes",
        folder="Security",
        body="## Private Key Rotation\n\nWait for quota reset and rotate secret token.",
    )
    # Open both to agent first, then restrict secret_page to Alice only
    assert owner.put(
        f"{wiki_url}/bulk/agents",
        json={"ids": [public_page["id"], secret_page["id"]], "agentIds": [agent_id]},
        headers=ORIGIN,
    ).status_code == 200
    assert owner.put(
        f"{wiki_url}/pages/{secret_page['slug']}/audience",
        json={"audience": {"roleIds": [], "userIds": [alice.member_id]}},
        headers=ORIGIN,
    ).status_code == 200

    # 1. Pure FTS5 fulltext search matches section & enforces ACL pre-filtering
    res_owner = owner.get(f"{wiki_url}/search", params={"q": "rotate secret", "fulltext": "true"})
    assert res_owner.status_code == 200, res_owner.text
    assert [c["slug"] for c in res_owner.json()["chunks"]] == [secret_page["slug"]]
    assert res_owner.json()["chunks"][0]["section"] == "Private Key Rotation"

    # Bob cannot see secret_page via fulltext search
    res_bob = bob.get(f"{wiki_url}/search", params={"q": "rotate secret", "fulltext": "true"})
    assert res_bob.status_code == 200
    assert res_bob.json()["chunks"] == []

    # 2. Enable Embedding settings and mock semantic vectors (zero keyword overlap between query & doc!)
    saved = owner.put(
        f"{wiki_url}/embedding-settings",
        json={"enabled": True, "provider": "ollama", "baseUrl": "http://127.0.0.1:11434/v1", "model": "bge-m3"},
        headers=ORIGIN,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["enabled"] is True
    assert alice.get(f"{wiki_url}/embedding-settings").status_code == 403

    def fake_embed(_base, _key, _model, texts, **_kwargs):
        vecs = []
        for text in texts:
            if "Rate Limit Recovery" in text or "限流" in text:
                vecs.append([1.0, 0.0, 0.0, 0.0])
            elif "Private Key Rotation" in text or "密钥" in text:
                vecs.append([0.0, 1.0, 0.0, 0.0])
            else:
                vecs.append([0.0, 0.0, 1.0, 0.0])
        return vecs

    monkeypatch.setattr("src.workflow.wiki_embeddings.embed_texts", fake_embed)
    monkeypatch.setattr("src.workflow.wiki_recall.embed_texts", fake_embed)

    rebuilt = owner.post(f"{wiki_url}/index/rebuild", headers=ORIGIN)
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["indexed"] >= 3
    assert rebuilt.json()["model"] == "bge-m3"

    # Semantic-only query ("限流") matches English section "Rate Limit Recovery" via vector cosine!
    sem_res = bob.get(f"{wiki_url}/search", params={"q": "限流", "fulltext": "true"})
    assert sem_res.status_code == 200
    assert sem_res.json()["chunks"][0]["section"] == "Rate Limit Recovery"
    assert sem_res.json()["chunks"][0]["matchedBy"] == "vector"

    # Pre-filtering security invariant: Bob searching "密钥" MUST NOT see secret_page even with cosine=1.0!
    blocked_sem = bob.get(f"{wiki_url}/search", params={"q": "密钥", "fulltext": "true"})
    assert blocked_sem.json()["chunks"] == []

    # Agent Wiki Recall emits [[Title#Section]] citation via semantic match
    recalled = recall_wiki_for_agent(home["root"], agent_id, "限流", owner_id=owner_id, record_read=False)
    assert len(recalled) == 1
    assert recalled[0]["section"] == "Rate Limit Recovery"
    block = format_wiki_recall_block(recalled)
    assert "[[Release Handbook#Rate Limit Recovery]]" in block

    # Graceful fallback to FTS5 when embedding endpoint is unreachable
    def broken_embed(*_args, **_kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr("src.workflow.wiki_embeddings.embed_texts", broken_embed)
    monkeypatch.setattr("src.workflow.wiki_recall.embed_texts", broken_embed)
    fallback = bob.get(f"{wiki_url}/search", params={"q": "Canary Rollout", "fulltext": "true"})
    assert fallback.status_code == 200
    assert fallback.json()["chunks"][0]["section"] == "Canary Rollout"
    assert fallback.json()["chunks"][0]["matchedBy"] == "fts"


def test_owner_allow_expand_unlocks_folder_and_page_audience_with_audit(home):
    owner = home["owner"]
    alice = _join(home, "alice@example.com", "Alice")
    bob = _join(home, "bob@example.com", "Bob")
    base = home["base"]
    wiki_url = f"{base}/wiki"

    page = _page(owner, base, title="发布清单", folder="Release", body="检查项")
    page_url = f"{wiki_url}/pages/{page['slug']}"

    # Narrow folder to Alice only
    assert owner.put(
        f"{wiki_url}/folder-audience",
        json={"folder": "Release", "audience": {"roleIds": [], "userIds": [alice.member_id]}},
        headers=ORIGIN,
    ).status_code == 200
    assert bob.get(page_url).status_code == 404

    # Default (allowExpand omitted) refuses expansion
    refused = owner.put(
        f"{wiki_url}/folder-audience",
        json={"folder": "Release", "audience": {"roleIds": [], "userIds": [alice.member_id, bob.member_id]}},
        headers=ORIGIN,
    )
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "wiki_audience_expansion"

    # Explicit Owner allowExpand=True succeeds and grants Bob access
    expanded = owner.put(
        f"{wiki_url}/folder-audience",
        json={
            "folder": "Release",
            "audience": {"roleIds": [], "userIds": [alice.member_id, bob.member_id]},
            "allowExpand": True,
        },
        headers=ORIGIN,
    )
    assert expanded.status_code == 200, expanded.text
    assert bob.get(page_url).status_code == 200
