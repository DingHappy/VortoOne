"""手机写操作交给常驻助理执行（ADR-012）：网关沙箱写不了 Codex 动作，所以网关核对完签名就转发。
随手记、撤销、推进目标与下发任务单已按 ADR-034 删除。"""

from fastapi.testclient import TestClient

from src.scheduling import codex_watch
from src.web import owner_ops
from tests.unit.test_mobile_browser import native_handoff, setup  # noqa: F401
from tests.unit.test_mobile_owner import Key, _proposed_action, bind, owner, signed  # noqa: F401


async def test_unknown_operations_are_refused(tmp_path):
    assert (await owner_ops.run(str(tmp_path), "rm_rf", {}))[0] == 404
    assert (await owner_ops.run(str(tmp_path), "dispatch", {"dispatch_id": "dsp-0123456789", "approve": True}))[0] == 404


def test_writes_go_to_the_assistant_when_the_relay_is_configured(owner, monkeypatch):  # noqa: F811
    client, headers, device_id, root = owner
    _, device, _ = bind(client, headers)
    action = _proposed_action(root)
    monkeypatch.setenv("VORTOONE_APP_RELAY_URL", "http://127.0.0.1:8081")
    monkeypatch.setenv("VORTOONE_APP_RELAY_TOKEN", "relay-token")
    sent = []

    async def relay(path, body, *, client=None):
        sent.append((path, body))
        return 200, {"id": action["id"], "status": "cancelled", "status_text": "已拒绝"}

    import src.gateway.app_relay_client as relay_client
    monkeypatch.setattr(relay_client, "relay", relay)
    response = signed(client, headers, device_id, "/api/mobile/native/decide",
                      {"action_id": action["id"], "approve": False}, device)
    assert response.status_code == 200 and response.json()["status"] == "cancelled"
    [(path, body)] = sent
    assert path == "/api/assistant/app-relay/op" and set(body) == {"envelope"}
    assert body["envelope"]["path"] == "/api/mobile/native/decide" and body["envelope"]["key_kind"] == "device"
    assert codex_watch.load_actions(root)[0]["status"] == "proposed"       # 网关自己没改


def test_relay_op_route_runs_the_operation_inside_the_assistant(tmp_path, monkeypatch):
    from tests.unit.test_relay_envelope import envelope, phone
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "admin-token")
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    monkeypatch.setenv("VORTOONE_APP_RELAY_TOKEN", "relay-token")
    device_id, device, _ = phone(tmp_path)
    action = _proposed_action(str(tmp_path))
    from src.web.server import app
    local = TestClient(app, client=("127.0.0.1", 50000))
    auth = {"Authorization": "Bearer relay-token"}
    env = envelope(device_id, device, "/api/mobile/native/decide", {"action_id": action["id"], "approve": False})
    made = local.post("/api/assistant/app-relay/op", headers=auth, json={"envelope": env})
    assert made.status_code == 200 and made.json()["id"] == action["id"]
    assert codex_watch.load_actions(str(tmp_path))[0]["status"] == made.json()["status"] != "proposed"
    again = local.post("/api/assistant/app-relay/op", headers=auth, json={"envelope": env})
    assert again.status_code == 401                                        # 同一个签名请求不能转发两次
    assert TestClient(app).post("/api/assistant/app-relay/op", headers=auth,
                                json={"envelope": env}).status_code == 404   # 非本机来源
