"""ADR-039 第 2 步第 2 批（用量）：持有「看用量」的成员和所有者一样看全部用量，含金额。

改上限、答复加额度申请仍只有所有者能做（钱的决定，ADR 第 2 批只开放「看」）。某个 agent 排着等额度的事
逐条列出私聊里的运行、还能停掉，属于「所有者看得到全部」，也不随「看用量」开放。
"""
import pytest

from tests.unit.test_member_login import _group, _join, home  # noqa: F401  (home 是夹具)

ADMINS = "admins"
READS = ("usage/report", "usage/weekly", "usage/plans", "usage/people", "usage/limits")


@pytest.fixture
def people(home):
    viewer = _group(home, "财务", ["view_usage"])
    return {
        "owner": home["owner"],
        "admin": _join(home, "admin@example.test", "管理员", roleIds=[ADMINS]),
        "viewer": _join(home, "viewer@example.test", "看用量的", roleIds=[viewer]),
        "plain": _join(home, "plain@example.test", "普通成员"),
    }


def _id(client):
    return client.get("/api/app/me").json()["user"]["id"]


@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("viewer", True), ("plain", False)])
def test_the_usage_pages_follow_view_usage(home, people, who, allowed):
    client, base = people[who], home["base"]
    for path in READS:
        answer = client.get(f"{base}/{path}")
        assert answer.status_code == (200 if allowed else 403), (path, answer.text)
        if allowed:
            assert answer.headers["Cache-Control"] == "no-store"
    # 过了关卡才轮到「没有这个 agent」
    assert client.get(f"{base}/agents/nobody/usage").status_code == (404 if allowed else 403)


@pytest.mark.parametrize("who", ["admin", "viewer"])
def test_who_may_view_usage_sees_anyones_month_in_money(home, people, who):
    plain = _id(people["plain"])
    answer = people[who].get(f"{home['base']}/usage/people/{plain}")
    assert answer.status_code == 200, answer.text
    assert answer.json()["money"] is True


def test_everyone_else_still_sees_only_their_own_share(home, people):
    plain, viewer = people["plain"], _id(people["viewer"])
    mine = plain.get(f"{home['base']}/usage/people/{_id(plain)}")
    assert mine.status_code == 200 and mine.json()["money"] is False
    assert plain.get(f"{home['base']}/usage/people/{viewer}").status_code == 403


@pytest.mark.parametrize("who", ["admin", "viewer"])
def test_limits_and_answers_stay_the_owners(home, people, who):
    client, base = people[who], home["base"]
    plain = _id(people["plain"])
    before = home["owner"].get(f"{base}/usage/limits").json()
    assert client.put(f"{base}/usage/limits", json={"defaultUsd": 1}).status_code == 403
    assert client.post(f"{base}/usage/people/{plain}/raise", json={"limitUsd": 100}).status_code == 403
    assert client.post(f"{base}/usage/people/{plain}/refuse", json={}).status_code == 403
    assert home["owner"].get(f"{base}/usage/limits").json() == before
    # 拿得到上限，只是看
    assert client.get(f"{base}/usage/limits").json() == before


def test_the_owner_still_sets_limits(home, people):
    base, plain = home["base"], _id(people["plain"])
    assert home["owner"].put(f"{base}/usage/limits", json={"people": {plain: 3}}).json()["people"] == {plain: 3.0}
    assert home["owner"].post(f"{base}/usage/people/{plain}/raise", json={"limitUsd": 5}).status_code == 204


@pytest.mark.parametrize("who", ["admin", "viewer"])
def test_an_agents_waiting_runs_stay_the_owners(home, people, who):
    """排队的事逐条列出私聊里的运行，还能一键停掉：不随「看用量」开放。"""
    client, base = people[who], home["base"]
    assert client.get(f"{base}/agents/nobody/usage-queue").status_code == 403
    assert client.post(f"{base}/agents/nobody/usage-queue/cancel", json={}).status_code == 403
    assert home["owner"].get(f"{base}/agents/nobody/usage-queue").status_code == 404


def test_view_usage_no_longer_shows_as_not_in_effect(home, people):
    from src.web import app_members
    assert "space.view_usage" not in app_members.NOT_ENFORCED
    assert "space.view_usage" not in app_members.PARTLY_ENFORCED


def test_usage_is_not_on_the_phone_bridge_yet(home):
    """ADR-039 第 4 步再按权限项把只读的用量放上手机；现在手机上的管理员看不到。"""
    from src.web.mobile_v2_bridge import _allowed_path
    org = "/api/app/organizations/o"
    for path in READS + ("usage/people/u", "agents/a/usage"):
        assert not _allowed_path(f"{org}/{path}"), path
