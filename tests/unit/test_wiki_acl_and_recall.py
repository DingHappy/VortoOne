"""Role-based Wiki folder/page ACLs, read-only/editor separation, Agent Wiki Recall, and /wiki/reads."""

from __future__ import annotations

from src.workflow import wiki
from src.workflow.members.registry import MemberRegistry
from src.workflow.wiki_recall import format_wiki_recall_block, recall_wiki_for_agent
from tests.unit.test_app_wiki import _page
from tests.unit.test_member_agents import ORIGIN, OWNER_P, _join, home  # noqa: F401 - pytest fixture


def _create_role(root: str, name: str, member_ids: list[str]) -> str:
    reg = MemberRegistry(root)
    role_id = reg.create_group(OWNER_P, name, items=[])
    for mid in member_ids:
        reg.set_member_groups(OWNER_P, mid, [role_id])
    return role_id


def test_role_based_folder_and_page_visibility_tracks_membership(home):
    owner = home["owner"]
    alice = _join(home, "alice@example.com", "Alice")
    bob = _join(home, "bob@example.com", "Bob")
    base = home["base"]
    wiki_url = f"{base}/wiki"

    eng_role = _create_role(home["root"], "研发组", [alice.member_id])
    page = _page(owner, base, title="架构设计", folder="Engineering/Core", body="核心服务架构文档")
    page_url = f"{wiki_url}/pages/{page['slug']}"

    # Restrict folder to 研发组
    resp = owner.put(
        f"{wiki_url}/folder-audience",
        json={"folder": "Engineering", "audience": {"roleIds": [eng_role], "userIds": []}},
        headers=ORIGIN,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"folder": "Engineering", "pages": 1}

    # Alice (in 研发组) sees it; Bob (not in 研发组) gets 404 everywhere
    assert alice.get(page_url).status_code == 200
    assert bob.get(page_url).status_code == 404
    assert bob.get(f"{wiki_url}/search", params={"q": "架构"}).json() == {"pages": []}
    assert [p["id"] for p in alice.get(f"{wiki_url}/search", params={"q": "架构"}).json()["pages"]] == [page["id"]]

    # Folder audience view preserves roleIds
    view = owner.get(f"{wiki_url}/folder-audience", params={"folder": "Engineering"}).json()
    assert view["own"]["audience"] == {"roleIds": [eng_role], "userIds": []}

    # Adding Bob to 研发组 dynamically grants visibility; removing Alice revokes it
    reg = MemberRegistry(home["root"])
    reg.set_member_groups(OWNER_P, bob.member_id, [eng_role])
    assert bob.get(page_url).status_code == 200
    reg.set_member_groups(OWNER_P, alice.member_id, [])
    assert alice.get(page_url).status_code == 404


def test_folder_and_page_editors_enforce_read_only_vs_editor_separation(home):
    owner = home["owner"]
    alice = _join(home, "alice@example.com", "Alice")
    bob = _join(home, "bob@example.com", "Bob")
    base = home["base"]
    wiki_url = f"{base}/wiki"

    eng_role = _create_role(home["root"], "研发组", [alice.member_id])
    page = _page(owner, base, title="上线规范", folder="Handbook", body="v1")
    page_url = f"{wiki_url}/pages/{page['slug']}"

    # Everyone can read Handbook, but only 研发组 (Alice) + Owner can edit
    resp = owner.put(
        f"{wiki_url}/folder-audience",
        json={
            "folder": "Handbook",
            "audience": None,
            "editors": {"roleIds": [eng_role], "userIds": []},
        },
        headers=ORIGIN,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"folder": "Handbook", "pages": 1}

    # Both Alice and Bob can read
    alice_detail = alice.get(page_url).json()
    bob_detail = bob.get(page_url).json()
    assert alice_detail["canEdit"] is True
    assert bob_detail["canEdit"] is False

    # Bob is blocked from editing, renaming, or deleting
    assert bob.put(page_url, json={"baseVersion": 1, "body": "bob edit"}).status_code == 403
    assert bob.post(f"{page_url}/rename", json={"title": "Bob改名"}).status_code == 403
    assert bob.delete(page_url).status_code == 403

    # Alice can edit
    edited = alice.put(page_url, json={"baseVersion": 1, "body": "alice edit"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["body"] == "alice edit"

    # Page-level read-only (editors = empty): even Alice becomes read-only, Owner still edits
    ro = owner.put(
        f"{page_url}/audience",
        json={"audience": None, "editors": {"roleIds": [], "userIds": []}},
        headers=ORIGIN,
    )
    assert ro.status_code == 200, ro.text
    assert alice.get(page_url).json()["canEdit"] is False
    assert alice.put(page_url, json={"baseVersion": ro.json()["version"], "body": "blocked"}).status_code == 403
    assert owner.put(page_url, json={"baseVersion": ro.json()["version"], "body": "owner edit"}).status_code == 200


def test_agent_wiki_recall_double_permission_and_real_reads_ranking(home):
    owner = home["owner"]
    alice = _join(home, "alice@example.com", "Alice")
    bob = _join(home, "bob@example.com", "Bob")
    base = home["base"]
    wiki_url = f"{base}/wiki"
    agent_id = home["agent"]["id"]
    owner_id = owner.get("/api/app/me").json()["user"]["id"]

    eng_role = _create_role(home["root"], "研发组", [alice.member_id])
    public_page = _page(owner, base, title="部署指南", folder="Ops", body="使用 blue-green 零停机发布流程")
    secret_page = _page(owner, base, title="核心密钥轮换", folder="Security", body="核心密钥轮换与部署流程")

    # Open both to agent first (before restricting secret_page)
    opened = owner.put(
        f"{wiki_url}/bulk/agents",
        json={"ids": [public_page["id"], secret_page["id"]], "agentIds": [agent_id]},
        headers=ORIGIN,
    )
    assert opened.status_code == 200 and opened.json()["changed"] == 2

    # Restrict secret_page to 研发组 (Alice only)
    restricted = owner.put(
        f"{wiki_url}/pages/{secret_page['slug']}/audience",
        json={"audience": {"roleIds": [eng_role], "userIds": []}},
        headers=ORIGIN,
    )
    assert restricted.status_code == 200, restricted.text

    # 1. Public channel (channel_member_ids=None, actor_user_id=None): ONLY public_page is recalled
    recalled_public = recall_wiki_for_agent(
        home["root"], agent_id, "部署流程", owner_id=owner_id, record_read=True,
    )
    assert [p["id"] for p in recalled_public] == [public_page["id"]]
    block = format_wiki_recall_block(recalled_public)
    assert "[[部署指南]]" in block and "核心密钥轮换" not in block

    # 2. Private channel containing Alice AND Bob: secret_page MUST NOT leak because Bob is unauthorized
    recalled_mixed_channel = recall_wiki_for_agent(
        home["root"],
        agent_id,
        "密钥轮换",
        owner_id=owner_id,
        channel_member_ids=[owner_id, alice.member_id, bob.member_id],
        record_read=False,
    )
    assert recalled_mixed_channel == []

    # 3. Private channel containing ONLY Owner & Alice: double-permission intersection allows secret_page
    recalled_eng_channel = recall_wiki_for_agent(
        home["root"],
        agent_id,
        "密钥轮换",
        owner_id=owner_id,
        channel_member_ids=[owner_id, alice.member_id],
        record_read=True,
    )
    assert [p["id"] for p in recalled_eng_channel] == [secret_page["id"]]

    # 4. Unauthorized agent gets nothing
    assert recall_wiki_for_agent(home["root"], "other-agent", "部署流程", owner_id=owner_id) == []

    # 5. Direct wiki.agent_page also records a real read
    assert wiki.agent_page(home["root"], agent_id, public_page["slug"]) is not None

    # 6. GET /wiki/reads returns real rankings filtered by caller's visibility!
    owner_reads = owner.get(f"{wiki_url}/reads").json()
    assert len(owner_reads) == 2
    assert owner_reads[0]["slug"] == public_page["slug"] and owner_reads[0]["total"] == 2
    assert owner_reads[0]["agents"] == [{"agentId": agent_id, "count": 2}]
    assert owner_reads[1]["slug"] == secret_page["slug"] and owner_reads[1]["total"] == 1

    # Bob cannot see secret_page in /wiki/reads (no metadata leak!)
    bob_reads = bob.get(f"{wiki_url}/reads").json()
    assert [row["slug"] for row in bob_reads] == [public_page["slug"]]

    # Page detail includes real reads telemetry
    detail = owner.get(f"{wiki_url}/pages/{public_page['slug']}").json()
    assert detail["reads"]["total"] == 2
    assert detail["reads"]["agents"] == [{"agentId": agent_id, "count": 2}]
