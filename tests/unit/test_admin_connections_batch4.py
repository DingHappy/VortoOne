"""ADR-039 第 2 步第 4 批：AI 密钥、GIF 的 Key 和自定义连接器按「管凭据」「管连接」放行。

管理员能看、能加新的、能试；加和换、删要 15 分钟内凭密码登录过（P3）。这些仍只有所有者能做：
- 设默认密钥、决策的备用钥匙，以及动一把正在用的密钥：会把正在发生的对话（包括所有者私聊里的）送到另一个账号；
- 语音的 Key：决定语音消息送到哪里；
- 连接器的哪些工具给 agent、给到什么程度：「只读」的工具不经确认就会被调用，包括所有者自己的助理。
"""
import os

import pytest

from src.web import app_credentials as creds
from tests.unit.test_member_login import ORIGIN, PASSWORD, _group, _join, home  # noqa: F401  (home 是夹具)

ADMINS = "admins"
EMAILS = {"admin": "admin@example.test", "keys": "keys@example.test", "links": "links@example.test",
          "plain": "plain@example.test"}
KEY = "sk-test-secret-0123456789abcd"
OTHER = "sk-other-secret-9876543210zz"
_ENV = ("OPENAI_API_BASE", "OPENAI_API_KEY", "DEFAULT_MODEL")


@pytest.fixture
def people(home, monkeypatch, tmp_path):
    saved = {k: os.environ.get(k) for k in _ENV}
    creds._SERVER_ENV = None

    async def check_model(base_url, key, model):
        return {"model": model, "check": "ok"}

    async def verify_gif_key(key):
        return None

    async def discover(url, key):
        return [{"name": "lookup", "digest": "d1", "description": "Look something up",
                 "inputSchema": {"type": "object", "properties": {}}, "readOnly": True}], ""

    monkeypatch.setattr(creds, "check_model", check_model)
    monkeypatch.setattr("src.web.app_gifs.verify_key", verify_gif_key)
    monkeypatch.setattr("src.workflow.workbench.custom_connectors._discover", discover)
    monkeypatch.setattr("src.workflow.workbench.custom_connectors.check_url", lambda value: value)
    monkeypatch.setattr("src.agents.mcp_tools.home_state_dir", lambda: tmp_path / "user")
    monkeypatch.setattr("src.workflow.workbench.connectors.home_state_dir", lambda: tmp_path / "user")
    keys = _group(home, "管密钥", ["manage_credentials"])
    links = _group(home, "管连接", ["manage_connectors"])
    yield {
        "owner": home["owner"],
        "admin": _join(home, EMAILS["admin"], "管理员", roleIds=[ADMINS]),
        "keys": _join(home, EMAILS["keys"], "管密钥的", roleIds=[keys]),
        "links": _join(home, EMAILS["links"], "管连接的", roleIds=[links]),
        "plain": _join(home, EMAILS["plain"], "普通成员"),
    }
    for name in [k for k in os.environ if k.startswith("VORTOONE_PROVIDER_CRED_")]:
        os.environ.pop(name)
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    creds._SERVER_ENV = None
    from src.llm.providers import reset_cache
    reset_cache()


def _signed_in_again(people, who):
    answer = people[who].post("/api/auth/sign-in/email", json={"email": EMAILS[who], "password": PASSWORD})
    assert answer.status_code == 200, answer.text


def _add(client, home, key=KEY):
    return client.post(f"{home['base']}/credentials", json={
        "provider": "custom", "label": "端点", "apiKey": key,
        "endpoint": {"style": "openai", "baseURL": "https://endpoint.example/v1/", "models": [{"id": "m1"}]}},
        headers=ORIGIN)


def _team_audit(home):
    return home["owner"].get(f"{home['base']}/audit").json()["rows"]


# ── AI 密钥 ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("keys", True), ("links", False),
                                          ("plain", False)])
def test_keys_and_prices_follow_manage_credentials(home, people, who, allowed):
    for path in ("credentials", "pricing"):
        assert people[who].get(f"{home['base']}/{path}").status_code == (200 if allowed else 403), path


def test_adding_a_key_needs_a_fresh_password_sign_in(home, people):
    refused = _add(people["keys"], home)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "reauth.sign_in"
    _signed_in_again(people, "keys")
    added = _add(people["keys"], home)
    assert added.status_code == 200, added.text
    assert KEY not in added.text                                       # 密钥从不回给界面
    keys_member = people["keys"].get("/api/app/me").json()["user"]["id"]
    assert any(r["action"] == "credential.created" and r["actor"]["id"] == keys_member for r in _team_audit(home))


def test_an_admin_manages_a_key_nobody_uses_yet(home, people):
    _signed_in_again(people, "keys")
    key_id = _add(people["keys"], home).json()["id"]
    base = home["base"]
    assert people["keys"].post(f"{base}/credentials/{key_id}/rotate", json={"apiKey": OTHER}).status_code == 200
    assert people["keys"].post(f"{base}/credentials/{key_id}/check", json={}).status_code == 200
    assert people["keys"].delete(f"{base}/credentials/{key_id}").status_code == 204


@pytest.mark.parametrize("change", ["rotate", "models", "delete", "remove-copies"])
def test_a_key_in_use_stays_the_owners(home, people, change):
    owned = _add(home["owner"], home).json()["id"]
    assert home["owner"].post(f"{home['base']}/credentials/{owned}/make-default", json={},
                              headers=ORIGIN).status_code == 200
    _signed_in_again(people, "keys")
    client, at = people["keys"], f"{home['base']}/credentials/{owned}"
    answer = {"rotate": lambda: client.post(f"{at}/rotate", json={"apiKey": OTHER}),
              "models": lambda: client.put(f"{at}/models", json={"models": [{"id": "m2"}]}),
              "delete": lambda: client.delete(at),
              "remove-copies": lambda: client.post(f"{at}/remove-copies", json={})}[change]()
    assert answer.status_code == 403 and answer.json()["error"]["code"] == "credential.in_use"
    [row] = [k for k in home["owner"].get(f"{home['base']}/credentials").json()["credentials"] if k["id"] == owned]
    assert row["endpoint"]["models"][0]["id"] == "m1"
    assert os.environ["OPENAI_API_KEY"] == KEY                         # 默认的那把还是所有者放的


def test_the_default_and_the_decisions_backup_stay_the_owners(home, people):
    _signed_in_again(people, "admin")
    key_id = _add(people["admin"], home).json()["id"]
    base = home["base"]
    assert people["admin"].post(f"{base}/credentials/{key_id}/make-default", json={}).status_code == 403
    assert people["admin"].put(f"{base}/credentials/decisions-backup", json={"credentialId": key_id}).status_code == 403
    assert home["owner"].get(f"{base}/settings").json().get("defaultCredentialId") != key_id


# ── 第三方服务的 Key ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("keys", True), ("plain", False)])
def test_the_gif_key_follows_manage_credentials(home, people, who, allowed):
    assert people[who].get("/api/app/gif-key").status_code == (200 if allowed else 403)


def test_changing_the_gif_key_needs_a_fresh_sign_in_and_is_audited(home, people):
    put = lambda: people["keys"].put("/api/app/gif-key", json={"apiKey": "a" * 32})  # noqa: E731
    refused = put()
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "reauth.sign_in"
    _signed_in_again(people, "keys")
    assert put().status_code == 200, put().text
    assert any(r["action"] == "secret.updated" for r in _team_audit(home))
    assert people["keys"].delete("/api/app/gif-key").status_code == 200


@pytest.mark.parametrize("who", ["admin", "keys"])
def test_the_speech_key_stays_the_owners(home, people, who):
    """语音的 Key 决定语音消息送到哪里，包括所有者私聊里的。"""
    assert people[who].get("/api/app/speech-key").status_code == 403
    assert home["owner"].get("/api/app/speech-key").status_code == 200


# ── 自定义连接器 ─────────────────────────────────────────────────────────────

def _connect(client, home):
    return client.post(f"{home['base']}/connectors/custom", json={
        "serverUrl": "https://mcp.example.test/mcp", "apiKey": "mcp-key-0123456789", "label": "查资料"})


@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("links", True), ("keys", False),
                                          ("plain", False)])
def test_connectors_follow_manage_connections(home, people, who, allowed):
    assert people[who].get(f"{home['base']}/connectors/custom").status_code == (200 if allowed else 403)


def test_an_admin_connects_but_the_owner_opens_its_tools_to_agents(home, people):
    base = home["base"]
    assert _connect(people["links"], home).json()["error"]["code"] == "reauth.sign_in"
    _signed_in_again(people, "links")
    connected = _connect(people["links"], home)
    assert connected.status_code == 200, connected.text
    server = connected.json()["server"]["id"]
    assert people["links"].patch(f"{base}/connectors/{server}", json={"label": "查资料 2"}).status_code == 200
    assert people["links"].post(f"{base}/connectors/custom/{server}/refresh", json={}).status_code == 200

    tools = {"tools": [{"name": "lookup", "access": "read"}]}
    assert people["links"].put(f"{base}/connectors/custom/{server}/tools", json=tools).status_code == 403
    from src.workflow.workbench import custom_connectors
    assert custom_connectors.exposed(home["root"]) == []               # agent 一个工具也拿不到

    actions = [r["action"] for r in _team_audit(home)]
    assert "connector.connected" in actions and "connector.renamed" in actions
    assert people["links"].delete(f"{base}/connectors/custom/{server}").status_code == 204


# ── 其余 ─────────────────────────────────────────────────────────────────────

def test_both_items_now_show_as_partly_in_effect(home, people):
    from src.web import app_members
    for item in ("computers.manage_connections", "computers.manage_credentials"):
        assert item not in app_members.NOT_ENFORCED and item in app_members.PARTLY_ENFORCED


def test_none_of_these_reach_the_phone_bridge(home):
    from src.web.mobile_v2_bridge import _allowed_path
    org = "/api/app/organizations/o"
    for path in (f"{org}/credentials", f"{org}/pricing", f"{org}/connectors/custom", "/api/app/gif-key"):
        assert not _allowed_path(path), path


def test_every_admin_write_here_is_audited():
    from src.web.routers.app_api import chat, knowledge
    org = "/api/app/organizations/{org_id}"
    audited = {(method, route.path.replace(org, "")) for module in (chat, knowledge) for route in module.router.routes
               if getattr(route, "admin_item", None) in {"computers.manage_credentials", "computers.manage_connections"}
               for method in route.methods}
    assert audited == {
        ("PUT", "/api/app/gif-key"), ("DELETE", "/api/app/gif-key"),
        ("POST", "/pricing/catalog/sync"), ("PUT", "/pricing"), ("POST", "/credentials"),
        ("PUT", "/credentials/{credential_id}/models"), ("POST", "/credentials/{credential_id}/rotate"),
        ("POST", "/credentials/{credential_id}/remove-copies"), ("DELETE", "/credentials/{credential_id}"),
        ("POST", "/connectors/custom"), ("POST", "/connectors/custom/{server_id}/refresh"),
        ("DELETE", "/connectors/custom/{server_id}"), ("DELETE", "/connectors/{server_id}"),
        ("PATCH", "/connectors/{server_id}"),
    }
