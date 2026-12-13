"""所有者转让（ADR-039 第 3 步第 6 节第 5 项）：``owner-handover`` 从预检到交出座位、邀请前任，整条路走一遍。

团队的东西一样不少，前任私人的东西一样不留；密钥只打在终端里，不进审计。
"""
import json

import pytest
from fastapi.testclient import TestClient

from src.runtime_entry import main
from src.utils.state_dir import state_dir
from src.workflow.members.owner_account import OwnerAccount
from src.workflow.members.registry import MemberRegistry
from tests.unit.test_member_login import ORIGIN, PASSWORD, _join, home  # noqa: F401  (夹具)

FORMER = "ding@example.com"


@pytest.fixture
def team(home, tmp_path_factory):
    account = OwnerAccount(home["root"])
    token, _ = account.claim_link()
    account.claim(token, "丁", FORMER, PASSWORD)
    _join(home)                                                     # 一位成员 ana
    state = state_dir(home["root"])
    (state / "web_sessions").mkdir(exist_ok=True)
    (state / "web_sessions" / "sid-1.json").write_text('{"messages": ["前任和主助理的私聊"]}')
    (state / "home_context.md").write_text("团队背景")
    owner, base = home["owner"], home["base"]
    channel = owner.post(f"{base}/channels", json={"name": "general", "visibility": "public"},
                         headers=ORIGIN).json()["id"]
    said = owner.post(f"{base}/channels/{channel}/messages", json={"body": "前任在频道里说的话"}, headers=ORIGIN)
    assert said.status_code == 200, said.text
    outside = tmp_path_factory.mktemp("outside")
    return {**home, "channel": channel, "said": said.json()["id"], "export": str(outside / "former-owner.tar.gz"), "backups": str(outside / "backups")}


def _run(team, *extra):
    return main(["owner-handover", "--export", team["export"], "--backup-dir", team["backups"],
                 "--url", "https://team.example", *extra])


def _author(team, browser):
    shown = browser.get(f"{team['base']}/channels/{team['channel']}/messages")
    assert shown.status_code == 200, shown.text
    rows = shown.json()
    rows = rows.get("messages", rows) if isinstance(rows, dict) else rows
    return next(row["author"] for row in rows if row["id"] == team["said"])


def _audit(root):
    return (state_dir(root) / "audit.log").read_text(encoding="utf-8")


def test_without_yes_nothing_changes(team, capsys):
    assert _run(team) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["dry_run"] is True and printed["ready"] is True and "web_sessions" in printed["export"]
    assert (state_dir(team["root"]) / "web_sessions" / "sid-1.json").exists()
    assert OwnerAccount(team["root"]).profile()["email"] == FORMER


def test_the_whole_handover(team, capsys):
    root = team["root"]
    members_before = set(MemberRegistry(root).snapshot()["members"])
    assert _run(team, "--yes") == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["ok"] is True and printed["audit_recorded"] is True
    assert printed["claim_link"].startswith("https://team.example/owner#claim=")
    assert printed["former_owner_invite"].startswith("https://team.example/invite/")
    assert len(printed["new_owner_token"]) >= 40

    state = state_dir(root)
    assert not (state / "web_sessions").exists()                    # 前任的私聊不留
    assert (state / "home_context.md").read_text() == "团队背景"     # 团队的东西不少
    assert set(MemberRegistry(root).snapshot()["members"]) == members_before
    with open(team["export"], "rb") as handle:
        assert handle.read(2) == b"\x1f\x8b"                         # 导出包在
    assert printed["backup"].startswith(team["backups"])

    written = _audit(root)
    assert "所有者转让：开始" in written and "所有者转让：完成" in written
    for secret in (printed["claim_link"].split("=", 1)[1], printed["former_owner_invite"].rsplit("/", 1)[1],
                   printed["new_owner_token"]):
        assert secret not in written

    # 频道里前任说的话不再显示成新所有者的（座位 id 不变）
    owner_id = team["owner"].get("/api/app/me").json()["user"]["id"]
    before = _author(team, team["owner"])
    assert before["type"] == "person" and before["id"] != owner_id
    assert printed["history"]["messages"] == 1

    # 新所有者凭链接认领；前任用原来的邮箱接受邀请，成为普通成员
    OwnerAccount(root).claim(printed["claim_link"].split("=", 1)[1], "新所有者", "new@example.com", PASSWORD)
    assert OwnerAccount(root).profile()["email"] == "new@example.com"
    invite = printed["former_owner_invite"].rsplit("/", 1)[1]
    browser = TestClient(team["app"], headers=ORIGIN)
    assert browser.post("/api/auth/sign-up/email", json={"name": "丁", "email": FORMER, "password": PASSWORD},
                        headers={"x-invitation-token": invite}).status_code == 200
    assert browser.post(f"/api/app/invitations/{invite}/accept", json={}).status_code == 200
    joined = [m for m in MemberRegistry(root).snapshot()["members"].values() if m.get("email") == FORMER]
    assert len(joined) == 1 and "admins" not in (joined[0].get("groups") or [])
    [(former_id, _)] = [(key, m) for key, m in MemberRegistry(root).snapshot()["members"].items()
                        if m.get("email") == FORMER]
    assert former_id == before["id"]                                # 回来后原来的发言归回他名下
    assert browser.post(f"{team['base']}/channels/{team['channel']}/join").status_code == 204
    assert _author(team, browser) == {"type": "person", "id": former_id}


def test_nothing_happens_while_something_runs_as_the_owner(team, capsys):
    from src.workflow.tasks.tasks import TaskLedger
    TaskLedger(team["root"]).create("dev", "还在跑")
    assert _run(team, "--yes") == 2
    printed = json.loads(capsys.readouterr().out)
    assert printed["ok"] is False and printed["running"]["tasks"]
    assert (state_dir(team["root"]) / "web_sessions" / "sid-1.json").exists()
    assert OwnerAccount(team["root"]).profile()["email"] == FORMER


def test_nothing_happens_while_something_is_not_classified(team, capsys):
    (state_dir(team["root"]) / "something-new.json").write_text("{}")
    assert _run(team, "--yes") == 2
    printed = json.loads(capsys.readouterr().out)
    assert printed["unsure"] == ["something-new.json"]
    assert OwnerAccount(team["root"]).profile()["email"] == FORMER


def test_the_export_and_the_backups_are_kept_apart(team, capsys):
    team = {**team, "export": team["backups"] + "/former-owner.tar.gz"}
    assert _run(team, "--yes") == 2
    assert "备份目录" in json.loads(capsys.readouterr().out)["error"]
    assert OwnerAccount(team["root"]).profile()["email"] == FORMER


def test_only_an_owner_email_invitation_can_reserve_a_member_id(team):
    from src.agents.principal import MEMBER, OWNER, Principal
    from src.utils.ids import workspace_owner_id

    root = team["root"]
    registry = MemberRegistry(root)
    owner = Principal(OWNER, workspace_owner_id(root), root)
    member_id = next(iter(registry.snapshot()["members"]))
    with pytest.raises(ValueError):
        registry.invite(owner, member_id="m_" + "1" * 12)                       # 没写邮箱
    with pytest.raises(ValueError):
        registry.invite(owner, email="x@example.com", member_id="owner")        # 不是成员标识的样子
    with pytest.raises(ValueError):
        registry.invite(owner, email="x@example.com", member_id=member_id)      # 已经有人用了
    with pytest.raises(ValueError):
        registry.invite(Principal(MEMBER, member_id, root), email="x@example.com", member_id="m_" + "2" * 12)


def test_rekeying_moves_pins_reactions_confirmations_and_the_owners_proxy(tmp_path):
    import sqlite3

    from src.workflow.members.channel_history import hand_over_authorship

    path = tmp_path / "channel-messages.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE messages (id TEXT, author TEXT);
            CREATE TABLE pins (message TEXT, author TEXT);
            CREATE TABLE message_reactions (message TEXT, reaction TEXT, person TEXT);
            CREATE TABLE channel_consensus (message TEXT, confirmed_by TEXT);
            INSERT INTO messages VALUES ('1', 'owner'), ('2', 'agent:personal-proxy:owner'), ('3', 'm_aaaaaaaaaaaa'),
                                        ('4', 'agent:staff-1');
            INSERT INTO pins VALUES ('1', 'owner'), ('3', 'm_aaaaaaaaaaaa');
            INSERT INTO message_reactions VALUES ('3', 'ok', 'owner'), ('3', 'ok', 'm_aaaaaaaaaaaa');
            INSERT INTO channel_consensus VALUES ('1', 'owner');
        """)
    new = "m_" + "b" * 12
    assert hand_over_authorship(path, new) == {"messages": 2, "pins": 1, "reactions": 1, "consensus": 1}
    with sqlite3.connect(path) as conn:
        assert dict(conn.execute("SELECT id, author FROM messages")) == {
            "1": new, "2": "agent:personal-proxy:" + new, "3": "m_aaaaaaaaaaaa", "4": "agent:staff-1"}
        assert sorted(conn.execute("SELECT author FROM pins")) == [("m_aaaaaaaaaaaa",), (new,)]
        assert sorted(conn.execute("SELECT person FROM message_reactions")) == [("m_aaaaaaaaaaaa",), (new,)]
        assert list(conn.execute("SELECT confirmed_by FROM channel_consensus")) == [(new,)]
    assert hand_over_authorship(tmp_path / "missing.sqlite3", new)["messages"] == 0
