"""手机上的结构化研讨（ADR-038 第 6 步 6c）：经 Mobile Gateway v2 读研讨、拍板、退回、停止。

拍板人仍由主服务核对（所有者、发起研讨的成员）；内部桥只放读和这三个动作，发起和人选推荐不经手机。
"""
from fastapi.testclient import TestClient

from src.web import app_views as views
from src.web.mobile_v2_bridge import _allowed_path
from src.workflow.members.discussions import Discussions
from src.workflow.members.registry import MemberRegistry
from tests.unit.test_mobile_v2 import workspace_env  # noqa: F401 - pytest fixture

MEMO = {"options": [{"title": "只做 CSV", "summary": "先做 CSV", "sources": [1]},
                    {"title": "直接做 Excel", "summary": "上 xlsx", "sources": [2]}],
        "questions": ["要不要限制 5 万行？"], "recommend": 1, "recommend_reason": "先快速上线"}


def _login(client, email, password):
    res = client.post("/api/mobile/v2/session/email", json={"email": email, "password": password, "deviceName": "iPhone"})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _setup(env):
    client = TestClient(env["app"])
    owner = _login(client, "owner@example.com", "OwnerPass123!")
    alice = _login(client, "alice@example.com", "AlicePass123!")
    made = client.post("/api/mobile/v2/channels/create", headers=owner,
                       json={"name": "product", "topic": "研讨", "visibility": "public"})
    assert made.status_code in (200, 201), made.text
    channel = made.json()["id"]
    assert client.post("/api/mobile/v2/channels/join", headers=alice, json={"channelId": channel}).status_code == 200
    return client, owner, alice, channel


def _deciding(client, owner, root, channel, initiator, kind="member"):
    """研讨卡已经发在话题里、备忘在等拍板（流程本身由 test_discussions 覆盖）。"""
    store = Discussions(MemberRegistry(root).directory)
    row = store.create(channel=channel, thread="", question="导出要不要支持 Excel？", initiator=initiator,
                       initiator_kind=kind, authors=["pm", "gem"], critic="critic", summarizer="pm", rounds=1)
    card = client.post("/api/mobile/v2/messages/send", headers=owner, json={"channelId": channel, "body": "【研讨】"})
    assert card.status_code == 200, card.text
    store.attach(row["id"], message=card.json()["id"], thread=card.json()["id"])
    assert store.move(row["id"], expect="drafting", state="deciding", memo=MEMO)
    return row["id"]


def test_the_owner_and_the_member_who_started_it_see_and_decide_on_the_phone(workspace_env):  # noqa: F811
    client, owner, alice, channel = _setup(workspace_env)
    discussion = _deciding(client, owner, workspace_env["root"], channel, workspace_env["alice_id"])

    shown = client.get("/api/mobile/v2/discussion", headers=alice, params={"channelId": channel, "id": discussion})
    assert shown.status_code == 200, shown.text
    assert shown.json()["state"] == "deciding" and shown.json()["canDecide"] is True
    assert shown.json()["memo"]["options"][1]["title"] == "直接做 Excel"
    as_owner = client.get("/api/mobile/v2/discussion", headers=owner, params={"channelId": channel, "id": discussion})
    assert as_owner.status_code == 200 and as_owner.json()["canDecide"] is True

    out_of_range = client.post("/api/mobile/v2/discussions/decide", headers=alice,
                               json={"channelId": channel, "id": discussion, "option": 3})
    assert out_of_range.status_code == 409, out_of_range.text
    decided = client.post("/api/mobile/v2/discussions/decide", headers=alice,
                          json={"channelId": channel, "id": discussion, "option": 2, "note": "先试试"})
    assert decided.status_code == 200, decided.text
    assert decided.json()["state"] == "decided" and decided.json()["choice"] == 2
    assert decided.json()["decidedBy"] == workspace_env["alice_id"]
    again = client.post("/api/mobile/v2/discussions/decide", headers=owner,
                        json={"channelId": channel, "id": discussion, "option": 1})
    assert again.status_code == 409
    stop = client.post("/api/mobile/v2/discussions/stop", headers=owner, json={"channelId": channel, "id": discussion})
    assert stop.status_code == 409


def test_a_member_who_did_not_start_it_only_reads(workspace_env):  # noqa: F811
    client, owner, alice, channel = _setup(workspace_env)
    discussion = _deciding(client, owner, workspace_env["root"], channel, "owner", kind="owner")

    shown = client.get("/api/mobile/v2/discussion", headers=alice, params={"channelId": channel, "id": discussion})
    assert shown.status_code == 200 and shown.json()["canDecide"] is False and shown.json()["canStop"] is False
    refused = client.post("/api/mobile/v2/discussions/decide", headers=alice,
                          json={"channelId": channel, "id": discussion, "option": 1})
    assert refused.status_code in (403, 409), refused.text
    assert client.post("/api/mobile/v2/discussions/send-back", headers=alice,
                       json={"channelId": channel, "id": discussion, "note": "再想想"}).status_code in (403, 409)
    assert client.post("/api/mobile/v2/discussions/stop", headers=alice,
                       json={"channelId": channel, "id": discussion}).status_code in (403, 409)
    assert client.get("/api/mobile/v2/discussion", headers=owner,
                      params={"channelId": channel, "id": discussion}).json()["state"] == "deciding"

    stopped = client.post("/api/mobile/v2/discussions/stop", headers=owner, json={"channelId": channel, "id": discussion})
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["state"] == "stopped"


def test_bad_ids_never_reach_the_main_service_and_the_bridge_only_passes_reads_and_decisions(workspace_env):  # noqa: F811
    client, owner, _alice, channel = _setup(workspace_env)
    assert client.get("/api/mobile/v2/discussion", headers=owner,
                      params={"channelId": channel, "id": "dsc_../plan"}).status_code == 422
    assert client.post("/api/mobile/v2/discussions/decide", headers=owner,
                       json={"channelId": "../x", "id": "dsc_" + "a" * 32, "option": 1}).status_code == 422
    assert client.get("/api/mobile/v2/discussion",
                      params={"channelId": channel, "id": "dsc_" + "a" * 32}).status_code == 401

    org = f"/api/app/organizations/{views.home_id(workspace_env['root'])}/channels/{channel}"
    discussion = f"{org}/discussions/dsc_{'a' * 32}"
    assert _allowed_path(discussion) and _allowed_path(f"{discussion}/decide")
    assert _allowed_path(f"{discussion}/send-back") and _allowed_path(f"{discussion}/stop")
    assert not _allowed_path(f"{org}/discussions")          # 发起不经手机
    assert not _allowed_path(f"{org}/discussion-plan")
