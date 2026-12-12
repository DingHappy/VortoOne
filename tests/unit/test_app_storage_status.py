from fastapi.testclient import TestClient

from tests.unit.test_member_login import ORIGIN, TOKEN, _group, _join, home  # noqa: F401 - pytest fixture

def test_storage_status_describes_the_disk_without_paths_or_capacity(home):
    owner = home["owner"]
    response = owner.get(f"{home['base']}/storage")
    assert response.status_code == 200
    assert response.json() == {
        "kind": "agentes",
        "platform": {"kind": "disk", "folder": None},
        "s3": None,
        "migration": None,
    }
    assert response.headers["cache-control"] == "no-store"
    assert owner.get("/api/app/organizations/another-home/storage").status_code == 404


def test_storage_follows_edit_settings_and_owner_proof_on_every_route(home, monkeypatch):
    storage = f"{home['base']}/storage"
    routes = (("GET", ""),)
    configure = _group(home, "配置", ["configure"])
    member = _join(home, roleIds=[configure])
    assert "configure" in member.get("/api/app/me").json()["organizations"][0]["permissions"]
    guest = TestClient(home["app"])
    browser = TestClient(home["app"])
    assert browser.post("/api/auth/login", json={"token": TOKEN}).status_code == 200

    plain = _join(home, "plain@example.com")
    for method, tail in routes:
        assert member.request(method, storage + tail).status_code == 200     # ADR-039：持有「修改空间设置」即可
        assert plain.request(method, storage + tail).status_code == 403
        assert guest.request(method, storage + tail).status_code == 401
        assert browser.request(method, storage + tail, headers={"Origin": "https://other.test"}).status_code == 403
    assert browser.get(storage).status_code == 200

    monkeypatch.setenv("VORTOONE_API_TOKEN", "")
    assert guest.get(storage).status_code == 403
