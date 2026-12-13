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
    outside = tmp_path_factory.mktemp("outside")
    return {**home, "export": str(outside / "former-owner.tar.gz"), "backups": str(outside / "backups")}


def _run(team, *extra):
    return main(["owner-handover", "--export", team["export"], "--backup-dir", team["backups"],
                 "--url", "https://team.example", *extra])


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
