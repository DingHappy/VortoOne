"""任务小组（ADR-014 S3）：主人在手机上（经本机转发）点的验收 / 回话 / 停止走领域规则并记审计。

旧 Desktop 的 /api/teams 接口已删（ADR-015 W2）；手机转发用的是同一组 ``app_teams.apply_*``。"""
import pytest
from fastapi import HTTPException

from src.scheduling import team_runner
from src.web import app_teams as teams
from src.workflow.tasks.team import TeamService

MEMBERS = [{"name": "研究员", "role": "web-researcher"}, {"name": "审查员", "role": "reviewer"}]


class FakeRunner:
    def __init__(self, root):
        self.service = TeamService(root)
        self.woken, self.stopped = [], []

    def wake(self, root_id, event):
        self.woken.append((root_id, event))

    def stop(self, root_id, reason):
        self.stopped.append(root_id)
        root, _pending = self.service.stop(root_id, reason)
        return root


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    audits = []
    monkeypatch.setattr("src.gateway.audit.record_decision_audit", lambda *a, **k: audits.append(k))
    runner = FakeRunner(str(tmp_path))
    team_runner.set_team_runner(runner)
    yield runner, audits
    team_runner.set_team_runner(None)


async def test_list_and_detail_show_results_delivery_and_taint(setup):
    runner, _ = setup
    service = runner.service
    root = service.create("sid-main", objective="比较方案", acceptance=["给推荐"], members=MEMBERS)
    child = service.assign(root.id, "研究员", "查价格", "价格表")
    work = service.collaboration(service.get(root.id))
    work.start(child.id, 1)
    work.finish(child.id, 1, "A 10 元，来源 https://a.example", tainted=True)
    listed = (await teams.list_teams())["teams"]
    assert [item["id"] for item in listed] == [root.id] and listed[0]["status"] == "active"
    assert listed[0]["tainted"] is True
    with pytest.raises(HTTPException) as missing:
        await teams.team_transcript("task-0000000000")
    assert missing.value.status_code == 404


async def test_owner_decisions_from_desktop_follow_the_domain_rules(setup):
    runner, audits = setup
    service = runner.service
    root = service.create("sid-main", objective="比较方案", acceptance=["给推荐"], members=MEMBERS)
    with pytest.raises(HTTPException) as early:
        teams.apply_decision(root.id, True, "")
    assert early.value.status_code == 409                    # 还没交验收
    service.submit(root.id, "推荐 A", [{"criterion": 0, "evidence": "A 最便宜"}])
    with pytest.raises(HTTPException) as no_reason:
        teams.apply_decision(root.id, False, "")
    assert no_reason.value.status_code == 422
    back = teams.apply_decision(root.id, False, "再比较一家")
    assert back.status == "active" and runner.woken[-1] == (root.id, "主人退回了交付，按意见继续")
    service.ask_owner(root.id, "预算多少？")
    replied = teams.apply_message(root.id, "500 以内", verb="回复")
    assert replied.status == "active" and runner.woken[-1] == (root.id, "主人在群里说话了")
    teams.apply_stop(root.id)
    assert service.get(root.id).status == "cancelled" and runner.stopped == [root.id]
    assert [audit["operation"][:4] for audit in audits] == ["退回任务", "回复任务", "停止任务"]


async def test_without_a_team_runner_writes_are_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    team_runner.set_team_runner(None)
    root = TeamService(str(tmp_path)).create("o", objective="x", acceptance=["y"], members=MEMBERS)
    with pytest.raises(HTTPException) as refused:
        teams.apply_stop(root.id)
    assert refused.value.status_code == 409
    assert (await teams.list_teams())["teams"][0]["id"] == root.id   # 读照样可以


async def test_the_transcript_reads_like_a_group_chat_and_lists_the_members(setup):
    runner, _ = setup
    service = runner.service
    root = service.create("sid-main", objective="比较方案", acceptance=["给推荐"],
                          members=[{"name": "研究员", "role": "web-researcher", "engine": "opencode"},
                                   {"name": "审查员", "role": "reviewer"}])
    child = service.assign(root.id, "研究员", "查三家的价格", "价格表")
    work = service.collaboration(service.get(root.id))
    work.start(child.id, 1)
    work.finish(child.id, 1, "A 10 元，来源 https://a.example", tainted=True)
    service.review(root.id, child.id, "rework", "缺 C")
    service.note_said(root.id, "研究员交回了，缺 C，已退回返工", tainted=True)
    other = service.assign(root.id, "审查员", "审一下", "问题清单")
    service.collaboration(service.get(root.id)).start(other.id, 1)
    service.ask_owner(root.id, "要不要算自建成本？")
    data = await teams.team_transcript(root.id)
    rows = [(row["speaker"], row["kind"], row.get("member") or row.get("mention") or "") for row in data["messages"]]
    assert rows[:4] == [("system", "created", ""), ("coordinator", "assigned", "研究员"),
                        ("member", "result", "研究员"), ("coordinator", "rework", "研究员")]
    assert ("coordinator", "said", "") in rows and ("coordinator", "ask_owner", "owner") in rows
    result = next(row for row in data["messages"] if row["kind"] == "result")
    assert result["tainted"] is True and result["engine"] == "opencode" and result["text"].startswith("A 10 元")
    members = {item["name"]: item for item in data["members"]}
    assert members["研究员"]["engine"] == "opencode" and members["研究员"]["state"] == "queued"   # 返工排队中
    assert members["研究员"]["delivered"] == 1 and members["审查员"]["state"] == "working"
    assert data["team"]["status"] == "waiting" and data["team"]["acceptance"] == ["给推荐"]


async def test_the_owner_can_talk_in_the_group_but_not_after_delivery(setup):
    runner, audits = setup
    service = runner.service
    root = service.create("sid-main", objective="比较方案", acceptance=["给推荐"], members=MEMBERS)
    teams.apply_message(root.id, "也看看 D 家")
    data = await teams.team_transcript(root.id)
    assert runner.woken[-1] == (root.id, "主人在群里说话了")
    assert data["messages"][-1]["speaker"] == "owner" and data["messages"][-1]["text"] == "也看看 D 家"
    snapshot = service.checkout_inbox(root.id)
    assert snapshot and all(item.get("id") for item in snapshot)
    assert snapshot == service.checkout_inbox(root.id)
    assert service.get(root.id).team["inbox"][-1]["text"] == "也看看 D 家"     # 协调人下回合会读到
    service.submit(root.id, "推荐 A", [{"criterion": 0, "evidence": "A 最便宜"}])
    with pytest.raises(HTTPException) as delivered:
        teams.apply_message(root.id, "再改改")
    assert delivered.value.status_code == 409 and "验收" in delivered.value.detail
