"""UI 2.0 第一批：待审的改进建议并进「等你处理」，概览给出真实的待批数量。

改进建议（团队背景的提议）只有所有者能决定，所以只出现在所有者的「等你处理」里；和审批一样每次现算、
记成已读，只能在改进建议页里决定，不能在收件箱里标完成。团队背景已经变了的建议不再等谁。
"""
from src.workflow.members.context_proposals import ContextProposals
from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401  (home 是夹具)


def _team_context(home, text="开发工具"):
    owner = home["owner"]
    owner.headers.update(ORIGIN)
    answer = owner.patch(f"{home['base']}/settings", json={"mode": "team", "context": text,
                                                          "shareChannelContext": True})
    assert answer.status_code == 200, answer.text


def _propose(home, title="补一条背景", after="开发工具\n先服务小团队"):
    # 内容一样的提议会合成一条，要两条就给不同的正文
    return ContextProposals(home["root"]).propose(by="", initiator=None, task="msg-1", title=title,
                                                  why="主人想写清楚", after=after, tainted=False)


def _waiting(browser, home):
    answer = browser.get(f"{home['base']}/notifications?filter=waiting")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["items"] if item["kind"] == "proposal_waiting"]


def test_a_pending_proposal_waits_on_the_owner_and_counts(home):
    _team_context(home)
    proposal = _propose(home)
    owner = home["owner"]
    [row] = _waiting(owner, home)
    assert row["source"] == {"proposalId": proposal["id"]} and row["waiting"] is True
    assert row["latest"]["title"] == "补一条背景" and row["readAt"] is not None
    counts = owner.get(f"{home['base']}/notifications/count").json()
    assert counts["waiting"] >= 1 and counts["unread"] == 0
    assert owner.get(f"{home['base']}/overview").json()["proposalsWaitingForMe"] == 1


def test_it_is_decided_only_where_it_lives(home):
    _team_context(home)
    _propose(home)
    owner = home["owner"]
    [row] = _waiting(owner, home)
    done = owner.post(f"{home['base']}/notifications/{row['id']}/done", json={"done": True})
    assert done.status_code >= 400
    assert len(_waiting(owner, home)) == 1


def test_a_decided_or_stale_proposal_stops_waiting(home):
    _team_context(home)
    first, second = _propose(home, "第一条"), _propose(home, "第二条", "开发工具\n先服务十人以内的团队")
    owner = home["owner"]
    assert owner.post(f"{home['base']}/proposals/{first['id']}/refuse", json={}).status_code == 200
    assert [row["source"]["proposalId"] for row in _waiting(owner, home)] == [second["id"]]
    _team_context(home, "团队背景已经改过了")
    assert _waiting(owner, home) == []
    assert owner.get(f"{home['base']}/overview").json()["proposalsWaitingForMe"] == 0


def test_a_member_never_sees_the_owners_proposals_waiting(home):
    _team_context(home)
    _propose(home)
    member = _join(home)
    assert _waiting(member, home) == []
    overview = member.get(f"{home['base']}/overview").json()
    assert overview["proposalsWaitingForMe"] == 0 and overview["approvalsWaitingForMe"] == 0
