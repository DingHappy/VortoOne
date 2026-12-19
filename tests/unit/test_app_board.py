"""任务看板：卡片的增删改、看板列与项目、可见范围、成员权限、交给 agent 走现有派活入口。"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, local

import pytest

from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture


def _new(client, base, **body):
    answer = client.post(f"{base}/issues", json={"title": "整理发票", **body})
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_cards_get_numbers_and_move_through_columns(home):
    owner, base = home["owner"], home["base"]
    columns = owner.get(f"{base}/issue-columns").json()["columns"]
    assert [c["stage"] for c in columns] == ["todo", "in_progress", "in_review", "done", "canceled"]
    first = _new(owner, base, description="十月的", criteria=["核对金额", "归档"], priority="high",
                 labels=["财务"], dueDate="2026-12-01")
    second = _new(owner, base, title="第二张")
    assert (first["number"], second["number"]) == (1, 2)
    assert first["status"] == "todo" and first["columnId"] == "col-todo" and first["priority"] == "high"
    assert [c["text"] for c in first["criteria"]] == ["核对金额", "归档"] and not first["criteria"][0]["done"]
    moved = owner.patch(f"{base}/issues/{first['id']}", json={"columnId": "col-in_review"}).json()
    assert moved["status"] == "in_review"
    done = owner.patch(f"{base}/issues/{first['id']}", json={"status": "done"}).json()
    assert done["columnId"] == "col-done"
    checked = owner.put(f"{base}/issues/{first['id']}/criteria/{first['criteria'][0]['id']}", json={"done": True}).json()
    assert checked["criteria"][0]["done"] and checked["criteria"][0]["doneBy"]["type"] == "person"
    # 编辑验收项：带 id 的保留勾选，没带的是新的，没列的删掉
    edited = owner.patch(f"{base}/issues/{first['id']}", json={"criteria": [
        {"id": first["criteria"][0]["id"], "text": "核对金额（含税）"}, {"text": "发邮件"}]}).json()
    assert [(c["text"], c["done"]) for c in edited["criteria"]] == [("核对金额（含税）", True), ("发邮件", False)]
    assert owner.get(f"{base}/issues/by-number/1").json()["title"] == "整理发票"
    events = [a.get("event") for a in owner.get(f"{base}/issues/{first['id']}/activity").json()["activity"]]
    assert events[0] == "created" and events.count("status_changed") == 2
    comment = owner.post(f"{base}/issues/{first['id']}/comments", json={"text": "已经开始"}).json()
    assert comment["kind"] == "comment" and comment["text"] == "已经开始"
    assert [i["number"] for i in owner.get(f"{base}/issues", params={"q": "第二"}).json()["issues"]] == [2]
    assert owner.delete(f"{base}/issues/{second['id']}").status_code == 204
    assert owner.get(f"{base}/issues/by-number/2").status_code == 404


@pytest.mark.parametrize("other_edit", ["check", "rename"])
def test_parallel_criterion_edits_preserve_the_committed_checklist(home, monkeypatch, other_edit):
    from src.workflow.board.store import Board

    owner, base = home["owner"], home["base"]
    board = Board(home["root"])
    issue = _new(owner, base, criteria=["核对金额", "归档"])
    first, second = issue["criteria"]
    readers = Barrier(2)
    worker = local()
    database = Board._db

    @contextmanager
    def stop_after_unlocked_read(self, **options):
        with database(self, **options) as conn:
            yield conn
        if getattr(worker, "pause", False) and not options.get("write"):
            # Force both edits to observe the same snapshot if their reading is outside the write transaction.
            worker.pause = False
            readers.wait(timeout=5)

    def edit(action):
        worker.pause = True
        return action()

    monkeypatch.setattr(Board, "_db", stop_after_unlocked_read)
    author = {"type": "person", "id": owner.get("/api/app/me").json()["user"]["id"]}
    with ThreadPoolExecutor(max_workers=2) as requests:
        checked = requests.submit(edit, lambda: board.set_criterion(issue["id"], first["id"], True, author))
        if other_edit == "check":
            other = requests.submit(edit, lambda: board.set_criterion(issue["id"], second["id"], True, author))
        else:
            other = requests.submit(edit, lambda: board.update(issue["id"], author, {"criteria": [
                {"id": first["id"], "text": first["text"]},
                {"id": second["id"], "text": "归档并通知"},
            ]}))
        checked.result(timeout=8)
        other.result(timeout=8)
    saved = owner.get(f"{base}/issues/by-number/{issue['number']}").json()["criteria"]
    assert saved[0]["done"] and saved[0]["doneBy"] == author
    assert saved[1]["done"] is (other_edit == "check")
    assert saved[1]["text"] == ("归档" if other_edit == "check" else "归档并通知")


def test_checklist_rejects_decisions_based_on_outdated_wording(home):
    owner, base = home["owner"], home["base"]
    issue = _new(owner, base, criteria=["核对去年金额", "归档"])
    first, second = issue["criteria"]
    path = f"{base}/issues/{issue['id']}"

    def saved_criteria():
        return owner.get(f"{base}/issues/by-number/{issue['number']}").json()["criteria"]

    updated = "核对今年税额"
    assert owner.patch(path, json={"criterionChange": {
        "id": first["id"], "text": updated, "expectedText": first["text"],
    }}).status_code == 200

    stale = [
        owner.put(f"{path}/criteria/{first['id']}", json={"done": True, "expectedText": first["text"]}),
        owner.patch(path, json={"criterionChange": {"id": first["id"], "text": "旧页面修改", "expectedText": first["text"]}}),
        owner.patch(path, json={"criterionChange": {"id": first["id"], "text": None, "expectedText": first["text"]}}),
    ]
    assert all(r.status_code == 409 and r.json()["error"]["code"] == "issue.criterion_changed" for r in stale)
    assert [(c["text"], c["done"]) for c in saved_criteria()] == [(updated, False), (second["text"], False)]
    assert owner.put(f"{path}/criteria/{first['id']}", json={"done": True, "expectedText": updated}).status_code == 200
    assert saved_criteria()[0]["done"] is True


def test_independent_criterion_changes_keep_current_checklist(home):
    owner, base = home["owner"], home["base"]
    issue = _new(owner, base, criteria=["核对金额", "归档"])
    first, second = issue["criteria"]
    path = f"{base}/issues/{issue['id']}"
    assert owner.put(f"{path}/criteria/{first['id']}", json={"done": True}).status_code == 200
    assert owner.patch(path, json={"criterionChange": {"id": first["id"], "text": "核对税额"}}).status_code == 200
    assert owner.patch(path, json={"criterionChange": {"id": second["id"], "text": "归档并通知"}}).status_code == 200
    added = owner.patch(path, json={"criterionChange": {"text": "补发凭证"}})
    assert added.status_code == 200
    assert [(row["text"], row["done"]) for row in added.json()["criteria"]] == [
        ("核对税额", True), ("归档并通知", False), ("补发凭证", False),
    ]
    removed = owner.patch(path, json={"criterionChange": {"id": second["id"], "text": None}})
    assert removed.status_code == 200
    assert [row["text"] for row in removed.json()["criteria"]] == ["核对税额", "补发凭证"]
    assert owner.patch(path, json={"criterionChange": {"id": second["id"], "text": "旧草稿"}}).status_code == 404


@pytest.mark.parametrize("legacy", (False, True))
def test_deleted_issue_numbers_never_point_to_a_new_card(home, legacy):
    from src.workflow.board.store import Board

    owner, base = home["owner"], home["base"]
    first = _new(owner, base)
    removed = _new(owner, base)
    if legacy:
        with sqlite3.connect(Board(home["root"]).path) as conn:
            conn.execute("DROP TABLE issue_number_counter")
    assert owner.delete(f"{base}/issues/{removed['id']}").status_code == 204
    created = _new(owner, base)
    assert created["number"] == removed["number"] + 1
    assert owner.get(f"{base}/issues/by-number/{removed['number']}").status_code == 404
    assert owner.get(f"{base}/issues/by-number/{first['number']}").json()["id"] == first["id"]


def test_columns_and_projects(home):
    owner, base = home["owner"], home["base"]
    columns = owner.post(f"{base}/issue-columns", json={"stage": "in_progress", "name": "测试中"}).json()["columns"]
    extra = next(c for c in columns if c["name"] == "测试中")
    card = _new(owner, base)
    owner.patch(f"{base}/issues/{card['id']}", json={"columnId": extra["id"]})
    renamed = owner.patch(f"{base}/issue-columns/{extra['id']}", json={"name": "联调", "position": 0}).json()["columns"]
    assert renamed[0]["id"] == extra["id"] and renamed[0]["name"] == "联调"
    left = owner.delete(f"{base}/issue-columns/{extra['id']}").json()["columns"]
    assert extra["id"] not in {c["id"] for c in left}
    assert owner.get(f"{base}/issues/by-number/1").json()["columnId"] == "col-in_progress"
    assert owner.delete(f"{base}/issue-columns/col-todo").status_code == 400            # 每个阶段至少一列

    project = owner.post(f"{base}/issue-projects", json={"name": "年终", "color": "amber"}).json()
    owner.patch(f"{base}/issues/{card['id']}", json={"projectId": project["id"]})
    listed = owner.get(f"{base}/issue-projects").json()
    assert listed["projects"][0]["open"] == 1 and listed["unfiled"] == 0
    assert owner.get(f"{base}/issues", params={"projectId": project["id"]}).json()["issues"][0]["project"]["name"] == "年终"
    assert owner.patch(f"{base}/issue-projects/{project['id']}", json={"archived": True}).json()["archived"] is True
    assert owner.delete(f"{base}/issue-projects/{project['id']}").status_code == 204
    assert owner.get(f"{base}/issues/by-number/1").json()["project"] is None


@pytest.mark.parametrize("body", [
    {"title": ""}, {"title": "x" * 201}, {"title": "a", "priority": "invalid"}, {"title": "a", "dueDate": "明天"},
    {"title": "a", "assignee": {"type": "agent", "id": "nobody"}}, {"title": "a", "githubUrl": "https://evil.example"},
    {"title": "a", "criteria": ["x"] * 31}, {"title": "a", "projectId": "proj-none"}, {"title": "a", "secret": 1},
    {"title": "a", "attachmentIds": ["f1"]},
])
def test_bad_cards_are_refused(home, body):
    answer = home["owner"].post(f"{home['base']}/issues", json=body)
    assert answer.status_code in (400, 404), answer.text
    assert home["owner"].get(f"{home['base']}/issues").json() == {"issues": []}


def test_four_tier_priorities_and_aliases(home):
    owner, base = home["owner"], home["base"]
    p0 = _new(owner, base, title="核心阻断", priority="urgent")
    assert p0["priority"] == "urgent"
    p0_alias = _new(owner, base, title="别名 P0", priority="p0")
    assert p0_alias["priority"] == "urgent"
    idea = _new(owner, base, title="远期想法", priority="idea")
    assert idea["priority"] == "low"
    updated = owner.patch(f"{base}/issues/{idea['id']}", json={"priority": "p1"}).json()
    assert updated["priority"] == "high"


def test_home_dashboard_layout_roundtrip(home):
    owner, base = home["owner"], home["base"]
    initial = owner.get(f"{base}/dashboards/home")
    assert initial.status_code == 200
    board = initial.json()
    assert board["canEdit"] is True
    assert [t["key"] for t in board["tiles"]] == ["waiting", "working", "proposals"]

    reordered = [
        {"key": "working", "position": 0, "w": 2, "h": 1},
        {"key": "waiting", "position": 1, "w": 2, "h": 1},
        {"key": "proposals", "position": 2, "w": 2, "h": 1},
    ]
    saved = owner.put(f"{base}/dashboards/{board['id']}/layout", json={"widgets": [], "tiles": reordered})
    assert saved.status_code == 200
    assert [t["key"] for t in saved.json()["tiles"]] == ["working", "waiting", "proposals"]

    fetched = owner.get(f"{base}/dashboards/home").json()
    assert [t["key"] for t in fetched["tiles"]] == ["working", "waiting", "proposals"]


def test_members_see_only_their_audience_and_need_edit_rights(home):
    owner, base = home["owner"], home["base"]
    member = _join(home)
    member_id = member.member_id
    public = _new(owner, base, title="大家都看")
    private = _new(owner, base, title="只给我", audience={"mode": "people", "userIds": [home["owner"].get("/api/app/me").json()["user"]["id"]]})
    for_member = _new(owner, base, title="给小王", audience={"mode": "people", "userIds": [member_id]})
    seen = {i["title"] for i in member.get(f"{base}/issues").json()["issues"]}
    assert seen == {"大家都看", "给小王"}
    assert member.get(f"{base}/issues/by-number/{private['number']}").status_code == 404
    assert member.patch(f"{base}/issues/{private['id']}", json={"title": "改"}).status_code == 404
    # 成员默认有「编辑资料」：能建、能改看得到的
    mine = _new(member, base, title="我建的")
    assert member.patch(f"{base}/issues/{public['id']}", json={"title": "大家都看（改）"}).status_code == 200
    # 只能删自己建的
    assert member.delete(f"{base}/issues/{public['id']}").status_code == 403
    assert member.delete(f"{base}/issues/{mine['id']}").status_code == 204
    assert for_member["audience"]["userIds"]


def test_parent_detail_includes_only_children_the_caller_can_read(home):
    owner, base = home["owner"], home["base"]
    selected = _join(home)
    other = _join(home, email="other@example.com", name="另一位成员")
    parent = _new(owner, base, title="父任务", criteria=["确认"])
    public = _new(owner, base, title="公开子任务", parentIssueId=parent["id"])
    private = _new(owner, base, title="指定成员子任务", parentIssueId=parent["id"],
                   audience={"mode": "people", "userIds": [selected.member_id]})

    def child_ids(response):
        assert response.status_code == 200, response.text
        return [child["id"] for child in response.json()["subIssues"]]

    url = f"{base}/issues/by-number/{parent['number']}"
    assert child_ids(owner.get(url)) == [public["id"], private["id"]]
    assert child_ids(selected.get(url)) == [public["id"], private["id"]]
    assert child_ids(other.get(url)) == [public["id"]]
    assert other.get(f"{base}/issues/by-number/{private['number']}").status_code == 404
    issue_url = f"{base}/issues/{parent['id']}"
    assert child_ids(other.patch(issue_url, json={"title": "新的任务名"})) == [public["id"]]
    assert child_ids(other.put(f"{issue_url}/audience", json={"mode": "everyone"})) == [public["id"]]
    criterion = parent["criteria"][0]["id"]
    assert child_ids(other.put(f"{issue_url}/criteria/{criterion}", json={"done": True})) == [public["id"]]


def test_public_child_hides_a_parent_after_its_audience_is_restricted(home):
    owner, base = home["owner"], home["base"]
    selected = _join(home)
    other = _join(home, email="other@example.com", name="另一位成员")
    parent = _new(owner, base, title="父任务")
    child = _new(owner, base, title="公开子任务", parentIssueId=parent["id"])
    url = f"{base}/issues/by-number/{child['number']}"
    assert other.get(url).json()["parentIssueId"] == parent["id"]
    restricted = owner.put(f"{base}/issues/{parent['id']}/audience",
                           json={"mode": "people", "userIds": [selected.member_id]})
    assert restricted.status_code == 200, restricted.text
    assert other.get(f"{base}/issues/by-number/{parent['number']}").status_code == 404

    assert owner.get(url).json()["parentIssueId"] == parent["id"]
    assert selected.get(url).json()["parentIssueId"] == parent["id"]
    assert other.get(url).json()["parentIssueId"] is None
    [listed] = other.get(f"{base}/issues").json()["issues"]
    assert listed["id"] == child["id"] and listed["parentIssueId"] is None
    updated = other.patch(f"{base}/issues/{child['id']}", json={"title": "公开子任务更新"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["parentIssueId"] is None


def _drop_from_everyone(home, key):
    owner, base = home["owner"], home["base"]
    everyone = next(r for r in owner.get(f"{base}/roles").json()["roles"] if r["id"] == "everyone")
    assert key in everyone["permissions"]
    kept = [item for item in everyone["permissions"] if item != key]
    assert owner.patch(f"{base}/roles/everyone", json={"permissions": kept}).status_code == 204


def test_a_member_without_edit_rights_only_reads(home):
    owner, base = home["owner"], home["base"]
    member = _join(home)
    card = _new(owner, base)
    _drop_from_everyone(home, "edit_wiki")
    assert [i["id"] for i in member.get(f"{base}/issues").json()["issues"]] == [card["id"]]
    assert member.post(f"{base}/issues", json={"title": "x"}).status_code == 403
    assert member.patch(f"{base}/issues/{card['id']}", json={"title": "x"}).status_code == 403
    assert member.post(f"{base}/issues/{card['id']}/comments", json={"text": "x"}).status_code == 403


def test_asking_an_agent_dispatches_through_the_existing_entry(home):
    owner, base = home["owner"], home["base"]
    card = _new(owner, base, description="把十月发票整理成表", criteria=["按日期排序"])
    asked = owner.post(f"{base}/issues/{card['id']}/ask-agent", json={"agentId": home["agent"]["id"]})
    assert asked.status_code == 200, asked.text
    issue = asked.json()
    assert issue["assignee"] == {"type": "agent", "id": home["agent"]["id"]} and issue["status"] == "in_progress"
    [job] = home["pool"].jobs
    events = owner.get(f"{base}/issues/{card['id']}/activity").json()["activity"]
    asked_event = next(e for e in events if e.get("event") == "agent_asked")
    assert asked_event["textParams"]["agentId"] == home["agent"]["id"]
    from src.workflow.tasks.tasks import TaskLedger
    task = TaskLedger(home["root"]).load(asked_event["textParams"]["taskId"])
    assert task is not None and "看板任务 #1：整理发票" in task.prompt and "按日期排序" in task.prompt
    assert job


def test_the_main_assistant_is_not_a_board_worker(home):
    owner, base = home["owner"], home["base"]
    card = _new(owner, base)
    answer = owner.post(f"{base}/issues/{card['id']}/ask-agent", json={"agentId": home["main"]["id"]})
    assert answer.status_code == 400 and not home["pool"].jobs


def test_a_member_without_dispatch_rights_cannot_ask_an_agent(home):
    owner, base = home["owner"], home["base"]
    member = _join(home)
    card = _new(owner, base)
    _drop_from_everyone(home, "assign_work")
    answer = member.post(f"{base}/issues/{card['id']}/ask-agent", json={"agentId": home["agent"]["id"]})
    assert answer.status_code == 403 and not home["pool"].jobs
    assert owner.get(f"{base}/issues/by-number/1").json()["assignee"] is None


def test_each_person_keeps_their_board_view(home):
    owner, base = home["owner"], home["base"]
    member = _join(home)
    view = owner.get(f"{base}/me/issues-view").json()["view"]
    assert view["layout"] == "board" and view["fields"]["priority"] is True
    saved = owner.put(f"{base}/me/issues-view", json={"view": {**view, "layout": "list",
                                                               "fields": {**view["fields"], "label": False}}})
    assert saved.json()["view"]["layout"] == "list" and saved.json()["view"]["fields"]["label"] is False
    assert member.get(f"{base}/me/issues-view").json()["view"]["layout"] == "board"
    assert owner.put(f"{base}/me/issues-view", json={"view": {"layout": "timeline"}}).status_code == 400
