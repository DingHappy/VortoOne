"""ADR-039 第 2 步 6b：看板验收与推送交付按「批准」（roles.approve）放行。

看板上频道工作的验收：所有者，或持有「批准」的成员；本机 Codex 的话题交付仍只由原所有者验收。
推送交付分支：谁批准和谁执行分开——所有者或持有「批准」的成员点头，推送总由所有者的电脑用它的 Git 凭据执行；
成员要先核对去向（带指纹），只能推送并开 PR，仓库没有远端时的本地合入改的是所有者正在用的分支，仍归所有者。
经手机桥来的成员不认（P4）。
"""
import pytest

from src.web import app_channel_agents, app_deliveries
from tests.unit.test_channel_message_tasks import _message, _submission
from tests.unit.test_delivery_cards import _bare_origin, git, project  # noqa: F401  (project 是夹具)
from tests.unit.test_member_agents import ORIGIN, _finish, _join, home  # noqa: F401  (home 是夹具)
from tests.unit.test_team_channels import _create


@pytest.fixture
def people(home):
    owner = home["owner"]
    owner.headers.update(ORIGIN)
    role = owner.post(f"{home['base']}/roles", json={"name": "拍板", "permissions": ["approve_actions"]}).json()["id"]
    found = {"owner": owner}
    for who, email, roles in (("initiator", "ini@example.test", None), ("approver", "app@example.test", [role]),
                              ("admin", "adm@example.test", ["admins"]), ("plain", "pla@example.test", None)):
        found[who] = _join(home, email, who)
        found[who].headers.update(ORIGIN)
        if roles:
            assert owner.put(f"{home['base']}/members/{found[who].member_id}/roles",
                             json={"roleIds": roles}).status_code == 200
    home["channel_url"] = _create(home, "review", people=[found[w].member_id for w in found if w != "owner"])
    return found


def _audited(home, action, person):
    rows = home["owner"].get(f"{home['base']}/audit").json()["rows"]
    return any(r["action"] == action and r["actor"]["id"] == person.member_id for r in rows)


# ── 看板验收 ─────────────────────────────────────────────────────────────────

async def _work_in_review(home, people, monkeypatch):
    """成员 initiator 在频道里交给 agent 一件事，做完了等验收。"""
    channel, agent = home["channel_url"], home["agent"]["id"]
    assert home["owner"].post(f"{channel}/members", json={"agentId": agent}).status_code == 204
    message = _message(people["initiator"], channel, "核对退款记录")

    async def execute(_task, _work, _role, _staff, check):
        check()
        return "退款记录已核对"

    monkeypatch.setattr(home["service"], "execute", execute)
    work = _submission(people["initiator"], f"{channel}/messages/{message}/task",
                       assignee={"type": "agent", "id": agent})
    task_id = work["dispatch"]["taskId"]
    await _finish(home["pool"], task_id)
    app_channel_agents.sweep(home["root"])
    return work["issue"], task_id


def _waiting(home, browser):
    result = browser.get(f"{home['base']}/notifications?filter=waiting")
    assert result.status_code == 200, result.text
    return [item for item in result.json()["items"] if item["kind"] == "work_review"]


def _can_accept(home, browser, issue):
    card = browser.get(f"{home['base']}/issues/by-number/{issue['number']}")
    assert card.status_code == 200, card.text
    return bool((card.json().get("channelDispatch") or {}).get("canAccept"))


@pytest.mark.parametrize("who, accepts", [("owner", True), ("approver", True), ("admin", True),
                                          ("plain", False), ("initiator", False)])
async def test_whoever_may_approve_sees_and_accepts_someone_elses_work(home, people, monkeypatch, who, accepts):
    issue, task_id = await _work_in_review(home, people, monkeypatch)
    browser = people[who]
    assert _can_accept(home, browser, issue) is accepts
    shown = _waiting(home, browser)
    assert ("accept" in (shown[0]["allowedActions"] if shown else [])) is accepts
    answer = browser.post(f"{home['base']}/issues/{issue['id']}/review",
                          json={"action": "accept", "taskId": task_id, "revision": 1})
    assert answer.status_code == (200 if accepts else 403), answer.text
    assert (_waiting(home, home["owner"]) == []) is accepts


async def test_the_acceptance_record_names_the_approver(home, people, monkeypatch):
    from src.workflow.tasks.tasks import TaskLedger
    issue, task_id = await _work_in_review(home, people, monkeypatch)
    answer = people["approver"].post(f"{home['base']}/issues/{issue['id']}/review",
                                     json={"action": "accept", "taskId": task_id, "revision": 1})
    assert answer.status_code == 200, answer.text
    task = TaskLedger(home["root"]).load(task_id)
    assert task.collaboration["review"] == "accepted"
    assert "approver（有批准权限）验收通过" in str(task.collaboration)


async def test_an_approver_through_the_phone_bridge_cannot_accept(home, people, monkeypatch):
    issue, task_id = await _work_in_review(home, people, monkeypatch)
    monkeypatch.setattr("src.web.routers.app_api.missions._via_bridge", lambda request: True)
    monkeypatch.setattr("src.web.routers.app_api.resources._via_bridge", lambda request: True)
    approver = people["approver"]
    assert _can_accept(home, approver, issue) is False
    assert _waiting(home, approver) == []
    answer = approver.post(f"{home['base']}/issues/{issue['id']}/review",
                           json={"action": "accept", "taskId": task_id, "revision": 1})
    assert answer.status_code == 403
    assert _waiting(home, home["owner"]) != []


# ── 推送交付 ─────────────────────────────────────────────────────────────────

def _delivery(home, repo):
    """一张等推送的交付卡：开发 agent 在项目里交回的分支（不经本机 Codex 的话题交付）。"""
    channel = home["channel_url"]
    message = _message(home["owner"], channel, "交付登录页")
    git(repo, "checkout", "-q", "-b", "vorto/team-login")
    (repo / "app.txt").write_text("original\nlogin\n")
    git(repo, "-c", "user.name=f", "-c", "user.email=f@example.invalid", "commit", "-qam", "login")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    card = app_deliveries._store(home["root"]).record(
        task="task-login", round_number=1, channel=channel.rsplit("/", 1)[1], thread=message, staff="helper",
        agent=home["agent"]["id"], project="Example",
        delivery={"branch": "vorto/team-login", "head": head, "files": ["app.txt"], "verified": True})
    app_deliveries.attach(home["root"], card["id"], message)
    return f"{channel}/delivery-cards/{card['id']}", head, message


@pytest.mark.parametrize("who, pushes", [("owner", True), ("approver", True), ("admin", True), ("plain", False)])
def test_whoever_may_approve_pushes_a_delivery_from_the_owners_computer(home, people, project, tmp_path,
                                                                        monkeypatch, who, pushes):
    monkeypatch.setattr("src.agents.harness_review._open_pull_request",
                        lambda repo_root, branch, base: ("https://example.invalid/pr/1", "已开 PR"))
    origin = _bare_origin(tmp_path, project)
    url, head, thread = _delivery(home, project)
    browser = people[who]
    assert browser.get(url).json()["canPublish"] is pushes
    plan = browser.get(f"{url}/plan")
    assert plan.status_code == (200 if pushes else 403), plan.text
    if not pushes:
        assert browser.post(f"{url}/publish", json={"confirmation": "0" * 64}).status_code == 403
        assert home["owner"].get(url).json()["state"] == "open"
        return
    assert plan.json()["mode"] == "pull_request" and plan.json()["head"] == head
    assert str(origin) not in plan.text
    pushed = browser.post(f"{url}/publish", json={"confirmation": plan.json()["confirmation"]})
    assert pushed.status_code == 200, pushed.text
    assert pushed.json()["state"] == "published"
    if who != "owner":
        assert pushed.json()["publishedBy"] == browser.member_id
    assert git(origin, "rev-parse", "vorto/team-login") == head
    said = [row["body"] for row in home["owner"].get(f"{home['channel_url']}/messages",
                                                    params={"threadId": thread}).json()["messages"]]
    note = any("批准推送，由所有者的电脑执行" in body for body in said)
    assert note is (who != "owner")
    if who != "owner":
        assert _audited(home, "delivery.pushed", browser)
    assert git(project, "branch", "--show-current") == "main"


def test_an_approver_must_check_the_target_before_pushing(home, people, project, tmp_path, monkeypatch):
    monkeypatch.setattr("src.agents.harness_review._open_pull_request",
                        lambda repo_root, branch, base: ("https://example.invalid/pr/1", "已开 PR"))
    _bare_origin(tmp_path, project)
    url, _, _ = _delivery(home, project)
    assert people["approver"].post(f"{url}/publish").status_code == 403
    assert people["approver"].post(f"{url}/publish", json={"confirmation": "0" * 64}).status_code == 409
    assert home["owner"].get(url).json()["state"] == "open"


def test_a_local_merge_on_the_owners_computer_stays_the_owners(home, people, project):
    """仓库没有远端：交付要在所有者的电脑上合进他正在用的分支，成员批准不了。"""
    git(project, "checkout", "-q", "-b", "work")
    url, _, _ = _delivery(home, project)
    git(project, "checkout", "-q", "work")
    approver = people["approver"]
    refused = approver.get(f"{url}/plan")
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "delivery.owner_local_merge"
    owner_plan = home["owner"].get(f"{url}/plan")
    assert owner_plan.status_code == 200 and owner_plan.json()["mode"] == "local_merge", owner_plan.text
    stolen = approver.post(f"{url}/publish", json={"confirmation": owner_plan.json()["confirmation"]})
    assert stolen.status_code == 403 and stolen.json()["error"]["code"] == "delivery.owner_local_merge"
    assert home["owner"].get(url).json()["state"] == "open"
    merged = home["owner"].post(f"{url}/publish", json={"confirmation": owner_plan.json()["confirmation"]})
    assert merged.status_code == 200 and merged.json()["state"] == "published", merged.text


def test_an_approver_through_the_phone_bridge_cannot_push(home, people, project, tmp_path, monkeypatch):
    _bare_origin(tmp_path, project)
    url, _, _ = _delivery(home, project)
    monkeypatch.setattr("src.web.routers.app_api._common._via_bridge", lambda request: True)
    approver = people["approver"]
    assert approver.get(url).json()["canPublish"] is False
    assert approver.get(f"{url}/plan").status_code == 403
    assert approver.post(f"{url}/publish", json={"confirmation": "0" * 64}).status_code == 403
