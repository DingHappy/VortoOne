"""Desktop 里的凭据加密（docs/CREDENTIAL_ENCRYPTION.md）：只给所有者看状态；主密钥找不回来时，所有者把读不出来的
凭据挪开（不删）重新填，记一笔团队审计。"""
from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient

from src.utils import secret_box
from src.utils.state_dir import state_dir
from src.web import provider_keys
from tests.unit.test_admin_audit_batch3 import people  # noqa: F401  (夹具)
from tests.unit.test_member_login import TOKEN, home  # noqa: F401  (夹具)

GIPHY_KEY = "giphy-route-key-that-must-not-leak"


@pytest.fixture
def sealed(home, tmp_path_factory, monkeypatch):
    """装好的样子：启动时在家外面生成了钥匙，之后存的 GIF 的 key 是密文。"""
    key = tmp_path_factory.mktemp("install") / "master.key"
    monkeypatch.setenv("VORTOONE_MASTER_KEY_FILE", str(key))
    assert secret_box.prepare(home["root"])["state"] == "on"
    provider_keys.update(home["root"], lambda data: data.__setitem__("giphy", GIPHY_KEY))
    return {**home, "key": key}


def _status(client, home):
    return client.get(f"{home['base']}/secrets")


def _set_aside(client, home):
    return client.post(f"{home['base']}/secrets/set-aside")


def _audit(home):
    path = state_dir(home["root"]) / "audit.log"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    return [row for row in rows if (row.get("data") or {}).get("action") == "credentials.set_aside"]


def test_off_without_a_master_key(home):
    answer = _status(home["owner"], home)
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["state"] == "off" and body["unreadable"] == [] and body["keyFile"] is None


def test_on_says_where_the_key_file_is_but_not_the_key(sealed):
    body = _status(sealed["owner"], sealed).json()
    assert body["state"] == "on" and body["keyFile"] == str(sealed["key"]) and body["unreadable"] == []
    assert body["files"]["provider_keys.json"] == "sealed"
    text = json.dumps(body)
    assert sealed["key"].read_text().strip() not in text and GIPHY_KEY not in text


def test_a_host_that_hands_over_the_key_has_no_key_file_to_show(sealed, monkeypatch):
    monkeypatch.setenv("VORTOONE_MASTER_KEY", sealed["key"].read_text().strip())
    monkeypatch.setenv("VORTOONE_MASTER_KEY_FILE", "")
    body = _status(sealed["owner"], sealed).json()
    assert body["state"] == "on" and body["keyFile"] is None


def test_a_lost_key_is_shown_set_aside_once_and_audited(sealed):
    sealed["key"].unlink()
    body = _status(sealed["owner"], sealed).json()
    assert body["state"] == "key_missing" and body["unreadable"] == ["provider_keys.json"]
    assert _audit(sealed) == []                                                  # 看一眼不挪、不记

    moved = _set_aside(sealed["owner"], sealed)
    assert moved.status_code == 200, moved.text
    body = moved.json()
    assert body["state"] == "on" and body["unreadable"] == [] and body["setAside"] == ["provider_keys.json"]
    assert moved.headers["cache-control"] == "no-store"
    kept = list((state_dir(sealed["root"]) / secret_box.ASIDE_DIR).glob("*/provider_keys.json"))
    assert len(kept) == 1 and kept[0].read_bytes().startswith(secret_box.MAGIC)
    rows = _audit(sealed)
    assert len(rows) == 1 and rows[0]["data"]["files"] == ["provider_keys.json"]
    assert rows[0]["data"]["byMember"] is False and GIPHY_KEY not in json.dumps(rows)

    again = _set_aside(sealed["owner"], sealed)
    assert again.status_code == 409 and again.json()["error"]["code"] == "nothing_to_set_aside"
    assert len(_audit(sealed)) == 1
    # 重新填的存得进去
    provider_keys.update(sealed["root"], lambda data: data.__setitem__("giphy", "fresh"))
    assert provider_keys.read(sealed["root"])[0]["giphy"] == "fresh"


def test_a_broken_key_file_is_not_worked_around(sealed):
    before = (state_dir(sealed["root"]) / "provider_keys.json").read_bytes()
    sealed["key"].write_text(base64.b64encode(b"short").decode() + "\n")
    assert _status(sealed["owner"], sealed).json()["state"] == "bad_key"
    answer = _set_aside(sealed["owner"], sealed)
    assert answer.status_code == 409 and answer.json()["error"]["code"] == "key_file_broken"
    assert (state_dir(sealed["root"]) / "provider_keys.json").read_bytes() == before and _audit(sealed) == []


@pytest.mark.parametrize("who", ["admin", "viewer", "plain"])
def test_only_the_owner(sealed, people, who):
    sealed["key"].unlink()
    for answer in (_status(people[who], sealed), _set_aside(people[who], sealed)):
        assert answer.status_code == 403 and answer.json()["error"]["code"] == "forbidden"
    assert secret_box.unreadable(sealed["root"]) == ["provider_keys.json"]           # 没被挪


def test_the_owner_needs_proof(sealed):
    from src.web.auth import SESSION_COOKIE
    sealed["key"].unlink()
    stranger = TestClient(sealed["app"], headers={"Origin": "https://elsewhere.example"})
    stranger.cookies.set(SESSION_COOKIE, TOKEN)
    for answer in (_status(stranger, sealed), _set_aside(stranger, sealed)):
        assert answer.status_code == 403 and answer.json()["error"]["code"] == "owner_proof_required"
    assert secret_box.unreadable(sealed["root"]) == ["provider_keys.json"]


def test_not_through_the_phone(sealed, monkeypatch):
    from src.web.routers.app_api import workspace
    sealed["key"].unlink()
    monkeypatch.setattr(workspace, "_via_bridge", lambda request: True)
    assert _status(sealed["owner"], sealed).status_code == 403
    assert _set_aside(sealed["owner"], sealed).status_code == 403
    assert secret_box.unreadable(sealed["root"]) == ["provider_keys.json"]
