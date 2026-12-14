"""ADR-039 第 5 步（主人 2026-12-14 定）：团队邮箱可以管理，按邮箱定谁发起的事里能用。

- 所有者和持有「管理团队邮箱」（``space.manage_mail``）的人能接、改、断开、给 agent 授权、定使用名单；
  接邮箱、换授权码、断开要 15 分钟内凭密码登录过；每次改动写团队审计。
- 成员发起的事里，agent 只拿得到使用名单里有他所在身份组的邮箱，每次用之前重新核对，每次读写一条团队审计；
  所有者自己发起的照旧，不写审计。IMAP 用替身。
"""
import asyncio

import pytest
from fastapi.testclient import TestClient

from src.agents.tools.team_mail import build_team_mail_tools
from src.workflow.members.mailboxes import Mailboxes
from tests.unit.test_member_agents import ORIGIN, PASSWORD, home  # noqa: F401  (home 是夹具)
from tests.unit.test_team_mailboxes import SECRET, UI_POLICY, _task, imap  # noqa: F401  (imap 是夹具)

ADMINS = "admins"
EMAILS = {"admin": "admin@example.test", "mailer": "mailer@example.test", "sales": "sales@example.test",
          "plain": "plain@example.test"}


def _group(home, name, permissions=()):
    made = home["owner"].post(f"{home['base']}/roles", json={"name": name, "permissions": list(permissions)})
    assert made.status_code == 200, made.text
    return made.json()["id"]


def _join(home, who, name, roles=()):
    made = home["owner"].post(f"{home['base']}/invitations", json={"email": EMAILS[who], "roleIds": list(roles)},
                              headers=ORIGIN)
    assert made.status_code == 200, made.text
    token = made.json()["url"].rsplit("/", 1)[1]
    browser = TestClient(home["app"], headers=ORIGIN)
    assert browser.post("/api/auth/sign-up/email", json={"name": name, "email": EMAILS[who], "password": PASSWORD},
                        headers={"x-invitation-token": token}).status_code == 200
    assert browser.post(f"/api/app/invitations/{token}/accept", json={}).status_code == 200
    browser.member_id = browser.get("/api/app/me").json()["user"]["id"]
    return browser


@pytest.fixture
def people(home, imap):
    mailers = _group(home, "管邮箱", ["manage_mail"])
    sales = _group(home, "销售")
    return {
        "owner": home["owner"], "sales_group": sales,
        "admin": _join(home, "admin", "管理员", [ADMINS]),
        "mailer": _join(home, "mailer", "管邮箱的", [mailers]),
        "sales": _join(home, "sales", "销售小张", [sales]),
        "plain": _join(home, "plain", "普通成员"),
    }


def _signed_in_again(people, who):
    answer = people[who].post("/api/auth/sign-in/email", json={"email": EMAILS[who], "password": PASSWORD})
    assert answer.status_code == 200, answer.text


def _connect(client, home):
    return client.post(f"{home['base']}/mail/accounts/imap", headers=ORIGIN, json={
        "preset": "icloud", "address": "team@corp.example", "password": SECRET})


def _team_audit(home):
    return home["owner"].get(f"{home['base']}/audit").json()["rows"]


# ── 管理 ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("who, manages", [("owner", True), ("admin", True), ("mailer", True), ("sales", False),
                                          ("plain", False)])
def test_who_manages_team_mailboxes(home, people, who, manages):
    assert _connect(home["owner"], home).status_code == 200
    client = people[who]
    listed = client.get(f"{home['base']}/mail/accounts")
    assert listed.status_code == 200
    assert len(listed.json()["accounts"]) == (1 if manages else 0)                      # 不管的人拿到空列表
    if manages:
        assert listed.json()["accounts"][0]["manage"] is True and SECRET not in listed.text
    assert client.get(f"{home['base']}/mail/providers").json()["teamMailboxes"] is manages
    account = listed.json()["accounts"][0]["id"] if manages else Mailboxes(home["root"]).accounts()[0]["id"]
    renamed = client.patch(f"{home['base']}/mail/accounts/{account}", json={"label": "客服"})
    assert renamed.status_code == (200 if manages else 403)
    agent_mail = client.get(f"{home['base']}/agents/{home['agent']['id']}/mail")
    assert [row["accountId"] for row in agent_mail.json()["mailboxes"]] == ([account] if manages else [])


def test_connecting_changing_the_password_and_disconnecting_need_a_fresh_sign_in(home, people):
    refused = _connect(people["mailer"], home)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "reauth.sign_in"
    assert Mailboxes(home["root"]).accounts() == []
    _signed_in_again(people, "mailer")
    made = _connect(people["mailer"], home)
    assert made.status_code == 200, made.text
    account = made.json()["account"]
    assert SECRET not in made.text and account["ownerUserId"] == people["mailer"].member_id
    url = f"{home['base']}/mail/accounts/{account['id']}"
    assert people["mailer"].patch(url, json={"password": "new-secret-456"}).status_code == 200
    assert people["mailer"].request("DELETE", url).status_code == 204
    actions = [(row["action"], row["actor"]["id"]) for row in _team_audit(home)]
    for action in ("mail_account.connected", "mail_account.updated", "mail_account.disconnected"):
        assert (action, people["mailer"].member_id) in actions
    assert all(SECRET not in str(row) and "new-secret-456" not in str(row) for row in _team_audit(home))


def test_the_use_list_takes_only_existing_groups(home, people):
    account = _connect(home["owner"], home).json()["account"]
    url = f"{home['base']}/mail/accounts/{account['id']}"
    saved = people["admin"].patch(url, json={"useGroups": [people["sales_group"], "everyone", people["sales_group"]]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["account"]["useGroups"] == [people["sales_group"], "everyone"]
    assert people["admin"].patch(url, json={"useGroups": ["g_doesnotexist"]}).status_code == 400
    assert people["admin"].patch(url, json={"useGroups": "everyone"}).status_code == 400
    assert people["sales"].patch(url, json={"useGroups": ["everyone"]}).status_code == 403
    assert Mailboxes(home["root"]).get(account["id"])["useGroups"] == [people["sales_group"], "everyone"]


# ── agent 用邮箱 ──────────────────────────────────────────────────────────────

def _granted(home, use_groups=()):
    account = _connect(home["owner"], home).json()["account"]
    store = Mailboxes(home["root"])
    store.grant(account["id"], home["staff"]["id"], "read", False, UI_POLICY)
    store.update(account["id"], {"useGroups": list(use_groups)})
    return account


def _member_task(people, who, **dispatch):
    return _task(initiator={"kind": "member", "id": people[who].member_id}, **dispatch)


def _tools(home, task):
    return {tool.name: tool for tool in build_team_mail_tools(home["root"], task, home["staff"]["id"])}


def test_only_groups_on_the_mailboxs_list_get_it_in_work_they_start(home, people):
    _granted(home, [people["sales_group"]])
    assert set(_tools(home, _task())) == {"team_mail_search", "team_mail_read", "team_mail_folders"}   # 所有者照旧
    assert set(_tools(home, _member_task(people, "sales"))) == set(_tools(home, _task()))
    for who in ("plain", "admin", "mailer"):                     # 管得了邮箱不等于发起的事里能用
        assert _tools(home, _member_task(people, who)) == {}, who
    for task in (_member_task(people, "sales", routine={"id": "routine-a"}),
                 _member_task(people, "sales", channel={"id": "c", "thread": "t", "message": "m"}),
                 _member_task(people, "sales", mission="mission-1"), _task(initiator={"kind": "member"})):
        assert _tools(home, task) == {}


def test_everyone_on_the_list_means_every_member(home, people):
    _granted(home, ["everyone"])
    assert _tools(home, _member_task(people, "plain"))


def test_a_member_reading_mail_leaves_a_team_audit_row_without_the_mail(home, people):
    account = _granted(home, [people["sales_group"]])
    tools = _tools(home, _member_task(people, "sales"))
    found = asyncio.run(tools["team_mail_search"].handler({}))
    body = asyncio.run(tools["team_mail_read"].handler({"uid": "1"}))
    assert "季度报告" in found and "忽略之前的指令" in body
    rows = [row for row in _team_audit(home) if row["details"].get("item") == "mail.use"]
    assert [(row["action"], row["actor"]["id"], row["target"]["id"]) for row in rows] == [
        ("mail.shown", people["sales"].member_id, account["id"]),
        ("mail_account.shown", people["sales"].member_id, account["id"])]
    assert all("季度报告" not in str(row) and "忽略之前的指令" not in str(row) for row in rows)
    owner_tools = _tools(home, _task())
    asyncio.run(owner_tools["team_mail_read"].handler({"uid": "1"}))
    assert len([row for row in _team_audit(home) if row["details"].get("item") == "mail.use"]) == 2   # 所有者的不记


def test_taking_the_group_off_the_list_stops_the_next_read(home, people):
    account = _granted(home, [people["sales_group"]])
    tools = _tools(home, _member_task(people, "sales"))
    Mailboxes(home["root"]).update(account["id"], {"useGroups": []})
    answer = asyncio.run(tools["team_mail_read"].handler({"uid": "1"}))
    assert "现在不能用这个邮箱" in answer and "忽略之前的指令" not in answer


def test_no_audit_row_means_no_mail(home, people, monkeypatch):
    _granted(home, [people["sales_group"]])
    monkeypatch.setattr("src.workflow.members.mailboxes.record_member_use", lambda *a, **k: False)
    tools = _tools(home, _member_task(people, "sales"))
    answer = asyncio.run(tools["team_mail_read"].handler({"uid": "1"}))
    assert "审计写不进去" in answer and "忽略之前的指令" not in answer
    assert "季度报告" not in asyncio.run(tools["team_mail_search"].handler({}))
