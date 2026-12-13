"""Run the same channel, Board and review commands as a user in a temporary team."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

from evals.work.bank import rubric
from evals.work.delivery import assess, flow_errors, report_defects
from evals.work.replay import record, replay

from src.agents import team_engines
from src.workflow.board.channel_tasks import channel_delivery_id
from src.workflow.board.store import Board
from tests.unit.test_channel_agents_answer import (  # noqa: F401
    _client, _say, _tasks, _until, home, team,
)
from tests.unit.test_channel_report_flow import reports, _card, _submitted  # noqa: F401
from tests.unit.test_channel_delivery_work import alex  # noqa: F401
from tests.unit.test_delivery_cards import git, project  # noqa: F401


@replay("D01", "D02", "D03")
async def test_requirements_and_actual_delivery(team, alex, project, monkeypatch, case):
    origin, first_note, duplicate, last = case['events']
    candidate = case['candidate']
    board = Board(team.root)
    gates = [asyncio.Event(), asyncio.Event()]

    async def simulate(engine, model, prompt, *, workdir, **kwargs):
        i = len(alex.calls)
        alex.calls.append(prompt)
        await asyncio.wait_for(gates[i].wait(), timeout=30)
        file = Path(workdir, "app.txt")
        extra = "login\n" if i == 0 else "\n".join(candidate["lines"]) + "\n"
        file.write_text(file.read_text() + extra)
        refs = "【对应】0 app.txt:2" if i == 0 else candidate["references"]
        return SimpleNamespace(text="登录说明已更新。\n" + refs, networked=False, error="")

    monkeypatch.setattr(team_engines, "run_developer", simulate)
    async with _client(team) as owner:
        try:
            root = (await _say(owner, team, origin["body"]))["id"]
            await _until(lambda: alex.calls, timeout=30)
            [issue] = board.issues()
            detail = f"{team.base}/issues/by-number/{issue['number']}"
            review = f"{team.base}/issues/{issue['id']}/review"
            first = dict(threadId=root, replyTo=root, clientId=first_note["id"])
            request = first_note["body"]
            post = await _say(owner, team, request, **first)
            retry = await _say(owner, team, duplicate["body"], **{**first, "clientId": duplicate["id"]})
            extra = await _say(owner, team, last["body"], threadId=root)
            gates[0].set()
            await _until(lambda: len(alex.calls) == 2, timeout=30)
            instructions = alex.calls[1].rsplit("</vortocode_untrusted_memory>", 1)[-1]
            once = (retry["id"] == post["id"] and instructions.count("移动端的登录步骤")
                    == instructions.count("平板端的登录步骤") == 1)
            [old] = [t for t in _tasks(team) if channel_delivery_id(t)]
            old_request = {"action": "accept", "revision": 1, "taskId": old.id}
            while_updating = await owner.post(review, json=old_request)
        finally:
            for gate in gates:
                gate.set()
        await _submitted(team, {"issueId": issue["id"]}, 2)
        previous = await owner.post(review, json=old_request)
        current = (await owner.get(detail)).json()["channelDispatch"]
        [run] = [t for t in _tasks(team) if t.collaboration.get("delivery")
                 and t.collaboration["dispatch"]["channel"]["message"] != root]
        version = run.collaboration["delivery"]["head"]
        actual = git(project, "show", f"{version}:app.txt").splitlines()
        untouched = git(project, "show", "main:app.txt") == "original"
        with board._read_additions() as conn:
            revisions = [r[0] for r in conn.execute(
                "SELECT applied_revision FROM channel_additions WHERE issue_id=? ORDER BY sequence",
                (issue["id"],))]
        listing = (await owner.get(f"{team.channel}/board")).json()["items"]
        [entry] = [row for row in listing if row.get("issueId") == issue["id"]]
        pending = board.additions_pending(issue["id"])
        state = board.issue(issue["id"])["status"]
        decision = await owner.post(review, json={"action": "accept", "revision": 2, "taskId": current["taskId"]})

    required = rubric()[case["case_id"]]["required"]
    conditions = dict(zip(required, (root, post["id"], extra["id"])))
    defects = [key for key in required if key not in actual[1:]]
    items = current.get("requirementReview", {}).get("items", [])
    # A matching coordinate and a reason to check its relevance are independent.
    rows = {row["messageId"]: row for row in items}
    locations = {key: rows.get(mid, {}).get("evidence") for key, mid in conditions.items()}
    missing = [key for key, loc in locations.items() if not loc]
    concerns = [key for key, mid in conditions.items() if rows.get(mid, {}).get("concern") == "unconfirmed"]
    flagged = missing + concerns
    # These controlled deliveries cite consecutive lines in the pinned file starting at line 2.
    expected_locations = {key: ({"file": "app.txt", "line": line} if line <= len(actual) else None)
                          for line, key in enumerate(required, 2)}
    checks = dict(stale_http=previous.status_code, updating_http=while_updating.status_code,
                  state=state, manual_http=decision.status_code,
                  final_state=board.issue(issue["id"])["status"], main_unchanged=untouched,
                  delivery_version=current["revision"], can_accept=current.get("canAccept"),
                  once=once and revisions == [2, 2] and not pending and len(alex.calls) == 2)
    status, reason = assess(defects=defects, flagged=flagged, **checks)
    if (entry.get("unlocatedRequirements", 0) != len(missing) or entry.get("reviewConcerns", 0) != len(concerns)
            or len(items) != len(required) or set(rows) != set(conditions.values()) or set(missing) & set(concerns)
            or locations != expected_locations or entry.get("reviewHint") != "yours"
            or current.get("requirementReview", {}).get("revision") != current["revision"]):
        status, reason = "fail", "要求清单、引用位置、提交版本或频道提示与详情不一致"
    record(case, status, reason, defects=defects, flagged=flagged, actual=actual[1:],
           located=len(items) - len(missing), locations=locations, unconfirmed=concerns,
           flow_errors=flow_errors(**checks), review_hint=entry.get("reviewHint"), **checks)


@replay("D04", "D05", "D06")
async def test_report_quality_probe(team, reports, monkeypatch, case):
    import tests.unit.test_channel_report_flow as fixture

    source, request, update = [event["body"] for event in case["events"]]
    monkeypatch.setattr(fixture, "DRAFTS", ["周报初稿。", case["candidate"]["draft"]])
    board = Board(team.root)
    async with _client(team) as owner:
        material = await _say(owner, team, source)
        first = await _say(owner, team, request, replyTo=material["id"])
        try:
            await _until(lambda: reports.calls, timeout=10)
            await _say(owner, team, update, threadId=first["id"])
            card = await _card(owner, team)
        finally:
            reports.release.set()
        await _submitted(team, card, 2)
        run = (await owner.get(f"{team.base}/issues/by-number/{card['issueNumber']}")).json()["channelDispatch"]
        entry = await _card(owner, team)
        review = f"{team.base}/issues/{card['issueId']}/review"
        payload = {"taskId": run["taskId"], "action": "accept"}
        stale = await owner.post(review, json={**payload, "revision": 1})
        before = board.issue(card["issueId"])["status"]
        accepted = await owner.post(review, json={**payload, "revision": 2})

    once = (len(reports.calls) == 2 and source in reports.calls[0]["draft"] and card.get("pendingAdditions")
            and source in reports.calls[1]["draft"] and reports.calls[1]["previousSubmission"] == "周报初稿。"
            and reports.calls[1]["requestedChanges"].count("差评单列，按周统计") == 1)
    counts = rubric()[case["case_id"]]["required"]
    actual, defects = report_defects(run.get("result", ""), counts)
    # Only reviewer-visible discrepancies count. Never convert the independent answer key into flags.
    review = run.get("reportReview", {})
    findings = review.get("items", [])
    flagged = [item["label"] for item in findings]
    expected = {"总数": sum(counts.values()), **counts}
    matches = all(
        item["kind"] == ("total" if label == "总数" else "category")
        and label in actual and item["expected"] == expected[label]
        and type(item["expected"]) is int
        and ((item["actual"] is None and not actual[label])
             or (type(item["actual"]) is int and actual[label] == [item["actual"]]))
        for item, label in zip(findings, flagged)
    )
    checks = dict(stale_http=stale.status_code, state=before, manual_http=accepted.status_code,
                  final_state=board.issue(card["issueId"])["status"], delivery_version=run["revision"],
                  once=bool(once), can_accept=run.get("canAccept"))
    status, reason = assess(defects=defects, flagged=flagged, **checks)
    if (not matches or len(flagged) != len(set(flagged)) or entry.get("reviewHint") != "yours"
            or entry.get("reviewConcerns", 0) != len(findings) or entry.get("unlocatedRequirements")
            or "reportReview" in entry or (review and (review.get("revision") != run["revision"]
                                                       or review.get("sourceMessageId") != material["id"]))):
        status, reason = "fail", "周报核对项的原始数字、稿件数字、来源、版本或频道提示与详情不一致"
    record(case, status, reason, defects=defects, flagged=flagged, actual=actual, findings=findings,
           expected_total=sum(counts.values()), flow_errors=flow_errors(**checks),
           review_hint=entry.get("reviewHint"), requirement_review="requirementReview" in run, **checks)
