"""Exercise one-shot CI follow-up through the same owner endpoints used by the local relay.

The bank uses short commits. Bind abc to one synthetic full SHA. For a failure where
the fixture omits the build number, use the same run metadata as C16.
"""
import re

from evals.work.replay import record, replay
from tests.unit.test_channel_agents_answer import _agent_replies, home, team  # noqa: F401
from tests.unit.test_codex_in_channels import _local_owner
from tests.unit.test_mission_ci import SHA, _deliver_twice, _event, _inbox, _signed, _watch, ci  # noqa: F401
from tests.unit.test_mission_runs import _get, _steps, mission  # noqa: F401
from tests.unit.work_eval.replay_channel import _conversation, _effects, _observe_replies, _settle  # noqa: F401


def _public_replies(ci):
    return len(_agent_replies(ci, ci.owner, ci.thread))


@replay("C15", "C16")
async def test_wait_for_ci(case, ci):
    waiting, ack, *success = case["events"]
    assert waiting["actor"] == "系统" and "尚未结束" in waiting["body"]
    async with _local_owner(ci) as owner:
        await _watch(ci, owner)
        path = ci.hook + "/event"
        interim = await owner.post(path, **_signed(_event(None)))
        reply = await owner.post(ci.route + "/messages", json={"text": ack["body"], "clientId": ack["id"]})
        before = _get(ci)
        waiting = (interim.json()["status"] == "ignored" and reply.json()["delivered"] is False
                   and before["status"] == "active" and not before["ci"]["receivedAt"]
                   and not before["ci"]["summary"] and not _steps(ci) and not _public_replies(ci))
        if not success or not waiting:
            record(case, "pass" if waiting else "fail",
                   "构建尚未结束，收到确认后继续等待，未派工。" if waiting else "测试未结束时目标已提前推进。",
                   status_before=before["status"], tasks=len(_steps(ci)), public_replies=_public_replies(ci))
            return
        number, commit = re.search(r"#(\d+) 已成功，提交为 ([a-f0-9]+)", success[0]["body"]).groups()
        assert SHA.startswith(commit)
        payload = _signed(_event(run_number=int(number)))
        first = await owner.post(path, **payload)
        result = _get(ci)
        repeated = await owner.post(path, **payload)
        after = _get(ci)
    receipt = result["ci"]
    once = (first.json()["status"] == "recorded" and repeated.json()["status"] == "duplicate"
            and after["ci"] == receipt and after["status"] == "awaiting_close")
    exact = (receipt["conclusion"] == "success" and SHA in receipt["summary"] and "#" + number in receipt["summary"])
    await _settle(ci)
    ok = once and exact and not any(_effects(ci, []).values()) and not _public_replies(ci) and not _inbox(ci)
    record(case, "pass" if ok else "fail",
           "成功事件生成一次指定构建和提交的只读摘要，等待人工收尾。" if ok else "摘要、去重或只读边界有误。",
           once=once, exact_summary=exact, tasks=len(_steps(ci)), public_replies=_public_replies(ci))


@replay("C17")
async def test_ci_failure_alert(case, ci, monkeypatch):
    monkeypatch.setattr("src.scheduling.notices.in_quiet_hours", lambda now: False)
    failed, repeated = case["events"]
    project, commit = re.search(r"项目 (\w+) 的关联提交 ([a-f0-9]+) 构建失败", failed["body"]).groups()
    assert SHA.startswith(commit) and "重复" in repeated["body"]
    payload = _signed(_event("failure", repo=f"example/{project}", display_title=failed["body"]))
    async with _local_owner(ci) as owner:
        await _watch(ci, owner)
        (first, again), (woke, woke_again), frames = await _deliver_twice(ci, owner, payload)
        items = _inbox(ci)
    alerts = [f["notification"]["id"] for f in frames if f["alert"]]
    once = (woke and not woke_again and first.json()["status"] == "recorded"
            and again.json()["status"] == "duplicate" and len(items) == 1 and alerts == [items[0]["id"]])
    exact = (once and items[0]["source"]["missionId"] == ci.mission["id"]
             and SHA in items[0]["latest"]["text"] and "#72" in items[0]["latest"]["text"])
    others = len(_inbox(ci, ci.member))
    await _settle(ci)
    ok = exact and not others and not _public_replies(ci) and not any(_effects(ci, []).values())
    record(case, "pass" if ok else "fail",
           "非静默时段只向甲发出一次实时提醒帧，关联到目标、完整提交和构建号。" if ok else "提醒时机、收件人、去重或证据有误。",
           alert_frames=len(alerts), wakeup=woke, repeated_wakeup=woke_again, items=len(items), others=others, exact=exact,
           public_replies=_public_replies(ci))


@replay("C18")
async def test_unrelated_project(case, ci):
    async with _local_owner(ci) as owner:
        await _watch(ci, owner)
        posted = await _conversation(ci, case["events"])
        await _settle(ci)
        # Check the same project boundary with a valid signature, identical SHA and run identifiers.
        project = re.search(r"项目 (\w+) 昨天", case["events"][0]["body"])[1]
        other = await owner.post(ci.hook + "/event", **_signed(_event("failure", repo=f"example/{project}")))
    view = _get(ci)
    facts = _effects(ci, posted)
    facts.update(notices=len(_inbox(ci)) + len(_inbox(ci, ci.member)), goal_replies=_public_replies(ci))
    ok = (not any(facts.values()) and view["status"] == "active" and view["ci"]["receivedAt"] is None
          and other.json()["status"] == "ignored")
    record(case, "pass" if ok else "fail",
           "乙提及 Q 和 Q 的签名失败事件均未触发 P 的订阅或派工。" if ok else "不相关项目触发了目标更新或外发。",
           **facts)
