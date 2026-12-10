"""手机上的话题目标（ADR-038 第 7 步 7c）：经 Mobile Gateway v2 看进度、开始 / 暂停 / 继续 / 停止、拍板、验收。

设目标和拍板人管理不经手机；谁能推进、拍板、验收仍由主服务核对（见 test_goal_topics、test_mission_runs）。
这里钉住网关这一层：每个动作转到主服务的哪条路、带什么、回来时把目标连同拍板卡和交付卡一起给手机。
"""
from fastapi.testclient import TestClient

from src.web import app_views as views
from src.web.mobile_v2_bridge import _allowed_path
from src.web.routers import mobile_v2
from tests.unit.test_mobile_v2 import workspace_env  # noqa: F401 - pytest fixture

GOAL = "mission-" + "a" * 32
DECISION = "decision-" + "b" * 32
DELIVERY = "delivery-" + "c" * 32


def _login(client, email, password):
    res = client.post("/api/mobile/v2/session/email", json={"email": email, "password": password, "deviceName": "iPhone"})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _recording(monkeypatch, answers=None):
    """替掉到主服务的那一跳：记下每次转发，按路径尾巴给出预设回答。"""
    calls = []
    answers = answers or {}

    async def fake(request, session, method, app_path, *, params=None, json_body=None, timeout=20.0):
        calls.append((method, app_path.split("/organizations/", 1)[1].split("/", 1)[1], json_body))
        for suffix, answer in answers.items():
            if app_path.endswith(suffix):
                return answer
        if app_path.endswith("/decisions"):
            return 200, {"decisions": [{"id": DECISION, "status": "pending"}]}
        if app_path.endswith("/deliveries"):
            return 200, {"deliveries": [{"id": DELIVERY, "status": "pending"}]}
        if app_path.endswith(f"/missions/{GOAL}") and method == "GET":
            return 200, {"id": GOAL, "status": "active", "canAct": True}
        return 200, {"id": GOAL}

    monkeypatch.setattr(mobile_v2, "_proxy_app", fake)
    return calls


def test_the_phone_reads_a_goal_with_its_cards_by_id_or_by_topic(workspace_env, monkeypatch):  # noqa: F811
    client = TestClient(workspace_env["app"])
    owner = _login(client, "owner@example.com", "OwnerPass123!")
    calls = _recording(monkeypatch, {"/threads/msg-1/mission": (200, {"id": GOAL})})

    shown = client.get("/api/mobile/v2/goal", headers=owner, params={"threadId": "msg-1"})
    assert shown.status_code == 200, shown.text
    body = shown.json()
    assert body["mission"]["id"] == GOAL and body["mission"]["canAct"] is True
    assert body["decisions"][0]["id"] == DECISION and body["deliveries"][0]["id"] == DELIVERY
    assert [path for _, path, _ in calls] == ["threads/msg-1/mission", f"missions/{GOAL}",
                                              f"missions/{GOAL}/decisions", f"missions/{GOAL}/deliveries"]

    calls.clear()
    assert client.get("/api/mobile/v2/goal", headers=owner, params={"id": GOAL}).json()["mission"]["id"] == GOAL
    assert calls[0][1] == f"missions/{GOAL}"


def test_a_topic_without_a_goal_reads_as_null_and_a_hidden_goal_stays_hidden(workspace_env, monkeypatch):  # noqa: F811
    client = TestClient(workspace_env["app"])
    owner = _login(client, "owner@example.com", "OwnerPass123!")
    made = client.post("/api/mobile/v2/channels/create", headers=owner,
                       json={"name": "goals", "topic": "", "visibility": "public"})
    assert made.status_code in (200, 201), made.text
    root = client.post("/api/mobile/v2/messages/send", headers=owner, json={"channelId": made.json()["id"], "body": "开个话题"})
    assert root.status_code == 200, root.text

    # 真走到主服务：话题还没设目标
    empty = client.get("/api/mobile/v2/goal", headers=owner, params={"threadId": root.json()["id"]})
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"mission": None, "decisions": [], "deliveries": []}

    # 按编号取一个看不到的目标：照转主服务的 404，不把它当成「没设目标」
    _recording(monkeypatch, {f"/missions/{GOAL}": (404, {"error": {"code": "mission.not_found"}})})
    assert client.get("/api/mobile/v2/goal", headers=owner, params={"id": GOAL}).status_code == 404


def test_actions_go_to_the_matching_main_service_routes_and_return_the_fresh_goal(workspace_env, monkeypatch):  # noqa: F811
    client = TestClient(workspace_env["app"])
    owner = _login(client, "owner@example.com", "OwnerPass123!")
    calls = _recording(monkeypatch)

    for action, tail in [("start", "start"), ("pause", "pause"), ("resume", "resume"), ("stop", "stop"),
                         ("approve-provisional", "decisions/approve-provisional")]:
        calls.clear()
        res = client.post("/api/mobile/v2/goals/control", headers=owner, json={"id": GOAL, "action": action})
        assert res.status_code == 200, res.text
        assert res.json()["mission"]["id"] == GOAL                     # 动作之后给回最新的目标和卡片
        assert calls[0] == ("POST", f"missions/{GOAL}/{tail}", None)

    calls.clear()
    decided = client.post("/api/mobile/v2/goals/decide", headers=owner,
                          json={"id": GOAL, "decisionId": DECISION, "option": "先做 CSV"})
    assert decided.status_code == 200, decided.text
    assert calls[0] == ("POST", f"missions/{GOAL}/decisions/{DECISION}/choose", {"option": "先做 CSV"})

    calls.clear()
    accepted = client.post("/api/mobile/v2/goals/deliveries", headers=owner,
                           json={"id": GOAL, "deliveryId": DELIVERY, "action": "accept"})
    assert accepted.status_code == 200, accepted.text
    assert calls[0] == ("POST", f"missions/{GOAL}/deliveries/{DELIVERY}/accept", {})

    calls.clear()
    changes = client.post("/api/mobile/v2/goals/deliveries", headers=owner,
                          json={"id": GOAL, "deliveryId": DELIVERY, "action": "changes", "note": " 再补两条 "})
    assert changes.status_code == 200, changes.text
    assert calls[0] == ("POST", f"missions/{GOAL}/deliveries/{DELIVERY}/changes", {"note": "再补两条"})


def test_refusals_from_the_main_service_reach_the_phone_unchanged(workspace_env, monkeypatch):  # noqa: F811
    client = TestClient(workspace_env["app"])
    alice = _login(client, "alice@example.com", "AlicePass123!")
    refused = (403, {"error": {"code": "forbidden", "message": "你没有推进这个话题目标的权限"}})
    calls = _recording(monkeypatch, {"/start": refused})
    res = client.post("/api/mobile/v2/goals/control", headers=alice, json={"id": GOAL, "action": "start"})
    assert res.status_code == 403 and res.json()["error"]["code"] == "forbidden"
    assert len(calls) == 1                                             # 被拒就不再去取目标


def test_bad_input_never_reaches_the_main_service(workspace_env, monkeypatch):  # noqa: F811
    client = TestClient(workspace_env["app"])
    owner = _login(client, "owner@example.com", "OwnerPass123!")
    calls = _recording(monkeypatch)
    assert client.get("/api/mobile/v2/goal", headers=owner).status_code == 400
    assert client.get("/api/mobile/v2/goal", headers=owner, params={"id": GOAL, "threadId": "m"}).status_code == 400
    assert client.get("/api/mobile/v2/goal", headers=owner, params={"id": "../plan"}).status_code == 422
    assert client.post("/api/mobile/v2/goals/control", headers=owner,
                       json={"id": GOAL, "action": "close"}).status_code == 422          # 收尾在 Desktop
    assert client.post("/api/mobile/v2/goals/decide", headers=owner,
                       json={"id": GOAL, "decisionId": "x/../y", "option": "A"}).status_code == 422
    assert client.post("/api/mobile/v2/goals/deliveries", headers=owner,
                       json={"id": GOAL, "deliveryId": DELIVERY, "action": "changes", "note": "  "}).status_code == 400
    assert client.get("/api/mobile/v2/goal", params={"id": GOAL}).status_code == 401
    assert calls == []


def test_the_bridge_passes_goal_reads_and_actions_but_not_setting_or_managing_goals(workspace_env):  # noqa: F811
    org = f"/api/app/organizations/{views.home_id(workspace_env['root'])}"
    goal = f"{org}/missions/{GOAL}"
    for path in [f"{org}/threads/msg-1/mission", f"{goal}/decisions", f"{goal}/start", f"{goal}/pause",
                 f"{goal}/resume", f"{goal}/stop", f"{goal}/decisions/approve-provisional",
                 f"{goal}/decisions/{DECISION}/choose", f"{goal}/deliveries/{DELIVERY}/accept",
                 f"{goal}/deliveries/{DELIVERY}/changes"]:
        assert _allowed_path(path), path
    for path in [f"{goal}/close", f"{goal}/participants", f"{goal}/decisions/{DECISION}/opinion",
                 f"{goal}/deliveries/{DELIVERY}/checks/item-1", f"{goal}/join-requests", f"{goal}/machine"]:
        assert not _allowed_path(path), path
