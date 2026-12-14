"""ADR-039 第 5 步（主人 2026-12-14 定）：个人邮箱。

谁都能接自己的；只有接的人看得到、管得了，所有者和管理员也不行（别人的当没有，回 404）；
只在他自己发起的事里给 agent 用，读不进团队审计；改动也不进团队审计；成员被移出时一并删掉。IMAP 用替身。
"""
import asyncio

import pytest

from src.agents.tools.team_mail import build_team_mail_tools
from src.workflow.members.mailboxes import MAX_PERSONAL, MailboxError, Mailboxes
from tests.unit.test_admin_team_mail import _group, _join, _member_task, _signed_in_again, _team_audit, _tools
from tests.unit.test_member_agents import ORIGIN, home  # noqa: F401  (home 是夹具)
from tests.unit.test_team_mailboxes import SECRET, UI_POLICY, _task, imap  # noqa: F401  (imap 是夹具)


@pytest.fixture
def people(home, imap):
    mailers = _group(home, "管邮箱", ["manage_mail"])
    return {
        "owner": home["owner"],
        "admin": _join(home, "admin", "管理员", ["admins"]),
        "mailer": _join(home, "mailer", "管邮箱的", [mailers]),
        "sales": _join(home, "sales", "销售小张"),
        "plain": _join(home, "plain", "普通成员"),
    }


def _connect(client, home, address="me@corp.example", scope="personal"):
    return client.post(f"{home['base']}/mail/accounts/imap", headers=ORIGIN, json={
        "preset": "icloud", "address": address, "password": SECRET, "scope": scope})


def _mine(people, home, who="plain", address="me@corp.example"):
    _signed_in_again(people, who)
    made = _connect(people[who], home, address)
    assert made.status_code == 200, made.text
    return made.json()["account"]


def _grant(client, home, account):
    return client.put(f"{home['base']}/agents/{home['agent']['id']}/mail/{account['id']}", json={
        "level": "read", "canDelete": False, "policy": UI_POLICY})


def test_any_member_connects_a_personal_mailbox_after_a_fresh_sign_in(home, people):
    assert people["plain"].get(f"{home['base']}/mail/providers").json()["imap"] is True
    refused = _connect(people["plain"], home)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "reauth.sign_in"
    account = _mine(people, home)
    assert account["scope"] == "personal" and account["ownerUserId"] == people["plain"].member_id
    assert account["manage"] is True and SECRET not in str(account)
    assert people["plain"].get(f"{home['base']}/mail/accounts").json()["accounts"][0]["id"] == account["id"]
    assert all(row["details"].get("item") != "space.manage_mail" for row in _team_audit(home))   # 不进团队审计
    assert _connect(people["plain"], home, "team@corp.example", scope="team").status_code == 403
    assert _connect(people["plain"], home, "x@corp.example", scope="shared").status_code == 400


@pytest.mark.parametrize("who", ["owner", "admin", "mailer", "sales"])
def test_nobody_else_sees_or_touches_someone_elses_personal_mailbox(home, people, who):
    account = _mine(people, home)
    client = people[who]
    if who != "owner":
        _signed_in_again(people, who)
    assert client.get(f"{home['base']}/mail/accounts").json()["accounts"] == []
    assert client.get(f"{home['base']}/agents/{home['agent']['id']}/mail").json()["mailboxes"] == []
    url = f"{home['base']}/mail/accounts/{account['id']}"
    for answer in (client.patch(url, json={"label": "x"}), client.request("DELETE", url),
                   client.get(f"{url}/folders"), _grant(client, home, account)):
        assert answer.status_code == 404, answer.text                  # 当没有：不说有没有
    assert Mailboxes(home["root"]).get(account["id"])["label"] != "x"


def test_a_personal_mailbox_has_no_use_list(home, people):
    account = _mine(people, home)
    url = f"{home['base']}/mail/accounts/{account['id']}"
    assert people["plain"].patch(url, json={"useGroups": ["everyone"]}).status_code == 400
    assert people["plain"].patch(url, json={"label": "我的"}).json()["account"]["label"] == "我的"


def test_each_person_has_a_cap_of_their_own(home, people):
    store = Mailboxes(home["root"])
    for n in range(MAX_PERSONAL):
        store.add(store.connection({"preset": "icloud", "address": f"p{n}@corp.example", "password": "x"}),
                  people["plain"].member_id, "personal")
    with pytest.raises(MailboxError):
        store.add(store.connection({"preset": "icloud", "address": "one-more@corp.example", "password": "x"}),
                  people["plain"].member_id, "personal")
    store.add(store.connection({"preset": "icloud", "address": "other@corp.example", "password": "x"}),
              people["sales"].member_id, "personal")


def test_agents_use_it_only_in_work_its_owner_starts_and_reads_are_not_audited(home, people):
    account = _mine(people, home)
    assert _grant(people["plain"], home, account).status_code == 200
    assert Mailboxes(home["root"]).grants_of(home["staff"]["id"])[account["id"]]["level"] == "read"
    tools = _tools(home, _member_task(people, "plain"))
    assert "忽略之前的指令" in asyncio.run(tools["team_mail_read"].handler({"uid": "1"}))
    assert all(row["details"].get("item") != "mail.use" for row in _team_audit(home))
    for task in (_task(), _member_task(people, "sales"), _member_task(people, "admin"),
                 _member_task(people, "plain", routine={"id": "r"}), _member_task(people, "plain", mission="m")):
        assert _tools(home, task) == {}


def test_the_owners_personal_mailbox_is_used_only_in_the_owners_work(home, people):
    account = _connect(home["owner"], home, "boss@corp.example").json()["account"]
    assert account["scope"] == "personal"
    assert _grant(home["owner"], home, account).status_code == 200
    assert _tools(home, _task())
    for who in ("admin", "mailer", "plain"):
        assert _tools(home, _member_task(people, who)) == {}
        assert people[who].get(f"{home['base']}/mail/accounts").json()["accounts"] == []


def test_removing_a_member_deletes_their_personal_mailboxes_but_not_team_ones(home, people):
    personal = _mine(people, home, "mailer")
    team = _connect(people["mailer"], home, "team@corp.example", scope="team").json()["account"]
    assert team["scope"] == "team"
    assert home["owner"].request("DELETE", f"{home['base']}/members/{people['mailer'].member_id}").status_code == 204
    left = {account["id"] for account in Mailboxes(home["root"]).accounts()}
    assert personal["id"] not in left and team["id"] in left             # 团队邮箱是团队的，留着
