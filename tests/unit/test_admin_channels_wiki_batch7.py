"""ADR-039 第 2 步第 7 批：频道与 Wiki 管理按权限项放行。

开放：
- 管理频道（chat.manage_channels）：开关频道自动接力（接力每一步仍按发起人自己的权限核对）、删别人建的看板卡；
- 修改空间设置（space.edit_settings）：收紧 Wiki 页面和文件夹的可见范围、把页面移进更窄的文件夹——只能动自己看得到的，
  也不能借此把自己加进看不到的范围。
仍归所有者：永久删除频道、永久清空 Wiki 回收站（都找不回来）、建频道时直接拉 agent 进来（2026-11-22 定）。
经手机桥来的成员不认（P4）。管理动作记团队审计。
"""
import pytest

from tests.unit.test_app_wiki import _page
from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401  (home 是夹具)
from tests.unit.test_team_channels import _create


@pytest.fixture
def people(home):
    owner = home["owner"]
    owner.headers.update(ORIGIN)
    base = home["base"]
    channels = owner.post(f"{base}/roles", json={"name": "频道维护", "permissions": ["manage_channels"]}).json()["id"]
    settings = owner.post(f"{base}/roles", json={"name": "设置维护", "permissions": ["configure"]}).json()["id"]
    found = {"owner": owner}
    for who, email, roles in (("channels", "ch@example.test", [channels]), ("settings", "se@example.test", [settings]),
                              ("admin", "adm@example.test", ["admins"]), ("plain", "pla@example.test", None)):
        found[who] = _join(home, email, who)
        found[who].headers.update(ORIGIN)
        if roles:
            assert owner.put(f"{base}/members/{found[who].member_id}/roles", json={"roleIds": roles}).status_code == 200
    return found


def _audited(home, action, person):
    rows = home["owner"].get(f"{home['base']}/audit").json()["rows"]
    return any(r["action"] == action and r["actor"]["id"] == person.member_id for r in rows)


def _bridged(monkeypatch):
    for where in ("_common", "missions", "knowledge"):
        monkeypatch.setattr(f"src.web.routers.app_api.{where}._via_bridge", lambda request: True)


# ── 频道自动接力 ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("who, changes", [("channels", True), ("admin", True), ("settings", False), ("plain", False)])
def test_who_manages_the_channel_switches_auto_relay(home, people, who, changes):
    url = _create(home, "relay", people=[people[w].member_id for w in people if w != "owner"])
    answer = people[who].patch(url, json={"autoContinue": True})
    assert answer.status_code == (200 if changes else 403), answer.text
    assert home["owner"].get(f"{url}/card").json()["autoContinue"] is changes
    assert _audited(home, "channel.changed", people[who]) is changes


def test_a_channel_manager_through_the_phone_bridge_cannot_switch_auto_relay(home, people, monkeypatch):
    url = _create(home, "relay", people=[people["channels"].member_id])
    _bridged(monkeypatch)
    assert people["channels"].patch(url, json={"autoContinue": True}).status_code == 403
    assert home["owner"].get(f"{url}/card").json()["autoContinue"] is False


# ── 看板卡 ───────────────────────────────────────────────────────────────────

def _card(home, browser):
    made = browser.post(f"{home['base']}/issues", json={"title": "整理发票"})
    assert made.status_code in {200, 201}, made.text
    return f"{home['base']}/issues/{made.json()['id']}", f"{home['base']}/issues/by-number/{made.json()['number']}"


@pytest.mark.parametrize("who, deletes", [("owner", True), ("channels", True), ("admin", True),
                                          ("settings", False), ("plain", False)])
def test_who_manages_channels_deletes_someone_elses_card(home, people, who, deletes):
    card, seen = _card(home, people["plain"])
    answer = people[who].delete(card)
    if who == "plain":                       # 自己建的卡照旧能删，不算管理动作
        assert answer.status_code == 204 and not _audited(home, "issue.deleted", people[who])
        return
    assert answer.status_code == (204 if deletes else 403), answer.text
    assert (home["owner"].get(seen).status_code == 404) is deletes
    if who != "owner":
        assert _audited(home, "issue.deleted", people[who]) is deletes


def test_a_plain_member_cannot_delete_someone_elses_card(home, people):
    card, seen = _card(home, people["channels"])
    assert people["plain"].delete(card).status_code == 403
    assert home["owner"].get(seen).status_code == 200


def test_a_channel_manager_through_the_phone_bridge_cannot_delete_others_cards(home, people, monkeypatch):
    card, seen = _card(home, people["plain"])
    _bridged(monkeypatch)
    assert people["channels"].delete(card).status_code == 403
    assert home["owner"].get(seen).status_code == 200


# ── Wiki 可见范围 ────────────────────────────────────────────────────────────

def _everyone(home, people):
    return [people[w].member_id for w in people if w != "owner"]


def _audience(*ids):
    return {"audience": {"roleIds": [], "userIds": list(ids)}, "editors": None}


@pytest.mark.parametrize("who, narrows", [("owner", True), ("settings", True), ("admin", True),
                                          ("channels", False), ("plain", False)])
def test_who_changes_settings_narrows_a_page(home, people, who, narrows):
    page = _page(home["owner"], home["base"], title="排期")
    url = f"{home['base']}/wiki/pages/{page['slug']}"
    me = people[who].member_id if who != "owner" else None
    keep = [m for m in (me, people["plain"].member_id) if m]
    answer = people[who].put(f"{url}/audience", json=_audience(*keep))
    assert answer.status_code == (200 if narrows else 403), answer.text
    hidden = people["channels"].get(url).status_code == 404
    assert hidden is (narrows and who != "channels")
    if who not in ("owner", "channels", "plain"):
        assert _audited(home, "wiki.changed", people[who])


def test_a_settings_manager_cannot_widen_or_touch_what_they_cannot_see(home, people):
    base, settings = home["base"], people["settings"]
    page = _page(home["owner"], base, title="薪资")
    url = f"{base}/wiki/pages/{page['slug']}"
    assert home["owner"].put(f"{url}/audience", json=_audience(people["plain"].member_id)).status_code == 200
    # 看不到的页面：动不了，更不能把自己加进去
    assert settings.put(f"{url}/audience", json=_audience(people["plain"].member_id, settings.member_id)).status_code == 404
    assert settings.get(url).status_code == 404
    # 看得到的页面只能收紧
    open_page = _page(home["owner"], base, title="手册")
    open_url = f"{base}/wiki/pages/{open_page['slug']}"
    assert settings.put(f"{open_url}/audience", json=_audience(settings.member_id)).status_code == 200
    widened = settings.put(f"{open_url}/audience", json=_audience(settings.member_id, people["plain"].member_id))
    assert widened.status_code == 409


def test_a_settings_manager_narrows_only_folders_they_can_see(home, people):
    base, settings, owner = home["base"], people["settings"], home["owner"]
    endpoint = f"{base}/wiki/folder-audience"
    _page(owner, base, title="值班表", folder="Ops")
    _page(owner, base, title="薪资表", folder="HR")
    body = {"folder": "Ops", "audience": {"roleIds": [], "userIds": [settings.member_id]},
            "agentIds": None, "editors": None, "agentEditorIds": None}
    assert settings.get(endpoint, params={"folder": "Ops"}).status_code == 200
    assert settings.put(endpoint, json=body).json() == {"folder": "Ops", "pages": 1}
    assert _audited(home, "wiki.changed", settings)
    # 所有者把 HR 收成只有 plain；他看不到，读不了规则，也不能借收紧把自己加进去
    hr = body | {"folder": "HR", "audience": {"roleIds": [], "userIds": [people["plain"].member_id]}}
    assert owner.put(endpoint, json=hr).status_code == 200
    assert settings.get(endpoint, params={"folder": "HR"}).status_code == 404
    sneak = hr | {"audience": {"roleIds": [], "userIds": [people["plain"].member_id, settings.member_id]}}
    assert settings.put(endpoint, json=sneak).status_code == 404
    assert people["channels"].put(endpoint, json=body).status_code == 403


def test_a_settings_manager_through_the_phone_bridge_cannot_narrow(home, people, monkeypatch):
    page = _page(home["owner"], home["base"], title="排期")
    url = f"{home['base']}/wiki/pages/{page['slug']}"
    _bridged(monkeypatch)
    assert people["settings"].put(f"{url}/audience", json=_audience(people["settings"].member_id)).status_code == 403


# ── 仍归所有者 ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("who", ["channels", "settings", "admin"])
def test_irreversible_deletes_and_pulling_agents_in_stay_the_owners(home, people, who):
    base, browser = home["base"], people[who]
    url = _create(home, "keep", people=[browser.member_id])
    assert browser.post(f"{url}/delete", json={"name": "keep"}).status_code == 403
    assert home["owner"].get(f"{url}/card").status_code == 200
    page = _page(home["owner"], base, title="旧页")
    assert home["owner"].delete(f"{base}/wiki/pages/{page['slug']}").status_code == 204
    assert browser.post(f"{base}/wiki/trash/purge", json={"ids": [page["id"]]}).status_code == 403
    made = browser.post(f"{base}/channels", json={"name": "with-agent", "visibility": "public",
                                                  "agentIds": [home["agent"]["id"]]})
    assert made.status_code == 403
