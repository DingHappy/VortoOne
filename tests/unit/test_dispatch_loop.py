"""任务单下发之后的闭环：任务能问你、你在手机上答；做完带验证结论，按钮开 draft PR。全部离线。"""
from __future__ import annotations


import json
from datetime import datetime

import pytest

from src.im.bridge import IMBridge
from src.im.channel import ChannelEvent
from src.scheduling import assistant_watch as watch
from src.workflow.tasks import assistant_dispatch as dispatch
from tests.unit.test_im_bridge import OWNER, FakeAdapter, _drive_no_turn

NOW = datetime(2026, 10, 20, 9, 0)
QUESTION = {"id": "question-abc", "round": 1, "status": "open", "question": "超时改成 30 秒还是 60 秒？",
            "options": ["30 秒", "60 秒"], "context": "在 src/login.py 找到了超时配置", "expires_at": "2026-10-21T09:00:00"}


@pytest.fixture(autouse=True)
def registry(tmp_path, monkeypatch):
    path = tmp_path / "resident_projects.json"
    path.write_text(json.dumps({"projects": [{"name": "VortoCode", "repo_root": "/srv/VortoCode", "port": 8082}]}))
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(path))


class Remote:
    """假的项目运行时：记下请求，按状态回任务视图。"""

    def __init__(self, task):
        self.task, self.calls = task, []

    async def __call__(self, method, url, payload=None):
        self.calls.append((method, url, payload))
        if method == "GET" and url.endswith("/api/tasks"):
            return {"submission_idempotency": 1, "submission_scope": {"repo_root": "/srv/VortoCode"}}
        if method == "POST" and url.endswith("/api/tasks"):
            return {"id": self.task["id"], "status": "queued"}
        if url.endswith("/review"):
            return {}
        if url.endswith("/answer"):
            return {"status": "queued"}
        if url.endswith("/open_pr"):
            return {"ok": True, "url": "https://github.com/x/y/pull/9"}
        return {**self.task, "execution_scope": {"repo_root": "/srv/VortoCode"}}


async def _sent(root, remote_status="running", **task):
    entry = dispatch.propose(root, project="VortoCode", title="改登录超时", goal="把超时改短")
    remote = Remote({"id": dispatch.submission_task_id(entry["request_id"]), "status": remote_status, **task})
    await dispatch.approve(root, entry["id"], http=remote)
    return entry, remote


async def test_done_notice_offers_a_draft_pr_button(tmp_path):
    root = str(tmp_path)
    items = [{"id": "dsp-0123456789", "project": "VortoCode", "title": "改登录超时", "status": "running"}]

    async def refresh(_root):
        return items

    sent = []

    async def notify(text, confirm_id=""):
        sent.append((text, confirm_id))
        return True
    notify.accepts_confirm = True
    await watch.watch_once(root, NOW, notify=notify, refresh=refresh, times=[])
    items[0] = {**items[0], "status": "done", "branch": "vorto/auto-1", "result": "改好了",
                "delivery_evidence": {"verification": "passed"}}
    await watch.watch_once(root, NOW, notify=notify, refresh=refresh, times=[])
    text, confirm_id = sent[-1]
    assert confirm_id == "dpr-0123456789" and "自动验证通过" in text and "draft PR" in text


async def test_bridge_pr_button(tmp_path, monkeypatch):
    seen = []
    import src.gateway.audit as audit
    monkeypatch.setattr(audit, "record_decision_audit", lambda root, **kw: seen.append(kw))

    async def fake_open(root, dispatch_id):
        seen.append(dispatch_id)
        return {"title": "改登录超时", "pr_url": "https://github.com/x/y/pull/9"}
    monkeypatch.setattr(dispatch, "open_pr", fake_open)
    adapter = FakeAdapter()
    bridge = IMBridge(str(tmp_path), adapter, OWNER, channel="test")
    click = lambda cid, ok, sender=OWNER: ChannelEvent(kind="callback", sender_id=sender, callback_id=cid,  # noqa: E731
                                                       approved=ok, ack="q")
    await _drive_no_turn(bridge, adapter, click("dpr-0123456789", True, "stranger"), click("dpr-0123456789", False),
                         click("dpr-0123456789", True))
    assert seen[0] == "dsp-0123456789" and len(seen) == 2                       # 陌生人点无效；拒绝不开
    assert any("pull/9" in text for text in adapter.texts()) and bridge._turn_task is None


async def test_forgotten_dispatches_get_one_nudge(tmp_path):
    from datetime import timedelta, timezone
    root = str(tmp_path)
    now = datetime(2026, 10, 20, 9, 0, tzinfo=timezone.utc)
    stale = dispatch.propose(root, project="VortoCode", title="写好没确认", goal="g")
    old = dispatch.propose(root, project="VortoCode", title="一周前的", goal="g")
    dispatch._update(root, stale["id"], lambda item: item.update(created_at=(now - timedelta(hours=30)).isoformat()))
    dispatch._update(root, old["id"], lambda item: item.update(created_at=(now - timedelta(days=8)).isoformat()))
    long_run = {"id": "dsp-run", "project": "VortoCode", "title": "跑很久", "status": "running",
                "sent_at": (now - timedelta(hours=4)).isoformat()}

    async def refresh(_root):
        return [*dispatch.list_dispatches(root), long_run]

    sent = []

    async def notify(text, confirm_id=""):
        sent.append((text, confirm_id))
        return True
    notify.accepts_confirm = True
    await watch.watch_once(root, now, notify=notify, refresh=refresh, times=[])        # 首轮只记现状
    for minutes in (1, 2):
        await watch.watch_once(root, now + timedelta(minutes=minutes), notify=notify, refresh=refresh, times=[])
    texts = [text for text, _ in sent]
    assert sum("写好一天了" in text for text in texts) == 1
    assert [cid for text, cid in sent if "写好一天了" in text] == [stale["id"]]
    assert sum("已自动撤回" in text for text in texts) == 1
    assert {item["id"]: item["status"] for item in dispatch.list_dispatches(root)}[old["id"]] == "cancelled"
    assert sum("做了 4 小时还没结束" in text for text in texts) == 1


async def test_pr_button_runs_in_the_background_and_double_clicks_open_once(tmp_path, monkeypatch):
    import asyncio
    monkeypatch.setattr("src.gateway.audit.record_decision_audit", lambda root, **kw: None)
    gate, calls = asyncio.Event(), []

    async def slow_open(root, dispatch_id):
        calls.append(dispatch_id)
        await gate.wait()
        return {"title": "改登录超时", "pr_url": "https://github.com/x/y/pull/9"}
    monkeypatch.setattr(dispatch, "open_pr", slow_open)
    adapter = FakeAdapter()
    bridge = IMBridge(str(tmp_path), adapter, OWNER, channel="test")
    click = ChannelEvent(kind="callback", sender_id=OWNER, callback_id="dpr-0123456789", approved=True, ack="q")
    await bridge._on_event(click)
    await bridge._on_event(click)                       # 推分支期间桥没被卡住，连点只开一次
    assert any("正在开" in text for text in adapter.texts())
    gate.set()
    await asyncio.gather(*bridge._pr_jobs.values())
    assert calls == ["dsp-0123456789"] and any("pull/9" in text for text in adapter.texts())
    assert not bridge._pr_jobs


def test_long_running_nudge_says_where_it_is(tmp_path):
    item = {"progress": {"total": 4, "landed": 2, "failed": 1, "stage": "running", "latest": "",
                         "steps": [{"title": "补单测", "status": "running"}]}}
    assert dispatch.progress_line(item) == "2/4 步已落地，1 步失败，正在做：补单测"
    assert dispatch.progress_line({**item, "progress": {**item["progress"], "stage": "integration_failed", "steps": []}}) \
        == "2/4 步已落地，1 步失败，集成测试没过"
    assert dispatch.progress_line({}) == ""
