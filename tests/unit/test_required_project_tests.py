"""The owner's verification requirement applies to reviews and to the Work acceptance path."""
from types import SimpleNamespace

import pytest

from src.web import app_board, app_channel_tasks, app_work_inbox
from src.workflow.board.channel_tasks import dispatch_view, review_message_task, submit_managed_delivery
from src.workflow.board.store import Board, WorkChanged
from src.workflow.members.channels import TeamChannels
from src.workflow.members.delivery_cards import DeliveryCards
from src.workflow.members.spec_cards import SpecCards
from src.workflow.specs import requires_project_tests
from tests.unit.test_channel_agents_answer import _client, _until, home, team  # noqa: F401
from tests.unit.test_channel_delivery_work import _deliver, alex, project  # noqa: F401
from tests.unit.test_managed_work_review_store import _publish_params, _work


@pytest.mark.parametrize("criterion,required", [
    ("仅修改说明", False), ("无需通过项目测试", False), ("Project tests are optional", False),
    ("说明如何运行项目测试", False), ("项目测试为可选项目", False), ("项目测试必须跑通", True),
    ("必须通过项目测试才能验收", True), ("项目测试须全部通过", True),
    ("Project tests must pass before acceptance", True), ("[project-tests] Verify refund handling", True),
])
def test_requirements_are_explicit(criterion, required):
    assert requires_project_tests(["操作说明", criterion]) is required


@pytest.mark.parametrize("verified, allowed", [(True, True), (False, False), (None, False)])
def test_verdict_rechecks_stored_result_and_legacy_pending_verdict(tmp_path, verified, allowed):
    store = DeliveryCards(tmp_path)
    card = store.record(task="work", round_number=1, channel="c", thread="t", staff="dev", agent="a",
                        project="demo", delivery={"branch": "test", "head": "a" * 40, "verified": verified})
    store.attach(card["id"], "message")
    verdict = store.report(delivery={**card, "verified": True}, spec="spec", staff="qa", agent="q",
                           items=[{"index": 1, "criterion": "必须通过项目测试", "pass": True}], summary="测试通过")
    key = verdict["id"]
    assert verdict["passed"] is allowed
    assert store.attach_verdict(key, "reply")
    if allowed:
        assert store.decide_verdict(key, state="accepted", person="owner")["state"] == "accepted"
        return
    # A pending recommendation from a previous release may still have passed=1.
    with store.database(write=True) as db:
        db.execute("UPDATE verdicts SET passed = 1 WHERE id = ?", (key,))
    with pytest.raises(ValueError, match="项目测试"):
        store.decide_verdict(key, state="accepted", person="owner")
    assert store.verdict(key)["state"] == "pending"
    assert store.decide_verdict(key, state="sent_back", person="owner")["state"] == "sent_back"


def test_truthy_text_is_not_test_evidence(tmp_path):
    with pytest.raises(ValueError, match="项目测试"):
        DeliveryCards(tmp_path).record(task="work", round_number=1, channel="c", thread="t", staff="dev",
                                       agent="a", project="demo", delivery={"branch": "test", "verified": "false"})


def _approve(root, actor, channel, thread, criterion):
    channels = TeamChannels(root, actor.id)
    cards = SpecCards(channels.registry.directory)
    card = cards.submit(channel=channel, thread=thread or "", staff="pm", agent="pm", page="scope", slug="scope",
                        title="Scope", version=1, acceptance=[criterion], body=criterion)
    cards.decide(card["id"], state="approved", person=actor.id, target=channel)
    message = channels.post(actor, channel, criterion, thread=thread, card="spec:handoff:" + card["id"])
    cards.handed_off(card["id"], thread or message["id"])
    return thread or message["id"]


@pytest.mark.parametrize("criterion,verified,blocker", [
    ("必须通过项目测试才能验收", None, "not_run"),
    ("[project-tests] Check refunds", False, "failed"),
    ("只修改标题", None, None), ("必须通过项目测试才能验收", True, None),
    (None, None, "not_run"),
])
def test_managed_work_verification(home, criterion, verified, blocker):
    root, actor, where = _work(home, None)
    board = Board(root)
    if criterion is not None:
        _approve(root, actor, where["id"], where["thread"], criterion)
    else:
        author = {"type": "person", "id": actor.id}
        board.update(where["issueId"], author, {"criteria": ["[project-tests] Check refunds"]})
    args = _publish_params(root, actor, where)
    validate = args["validate"]

    def with_verification(*a, **kw):
        context, artifact = validate(*a, **kw)
        return context, {**artifact, "verified": verified}

    args["validate"] = with_verification
    result = submit_managed_delivery(root, actor, {"id": "codex"}, {"id": "developer"}, where,
                                     expected_task_id=None, expected_revision=None, **args)
    issue = board.issue(where["issueId"])
    if criterion is None:
        # Publishing a new revision clears prior ticks. Check the current revision explicitly.
        issue = board.set_criterion(issue["id"], issue["criteria"][0]["id"], True, author)
        assert issue["criteria"][0]["done"]
    options = app_board.review_options(board, issue, actor, board.message_task(issue["id"]), dispatch_view(board, issue))
    assert options["canAccept"] is (not blocker) and options.get("verificationBlocker") == blocker
    [actions] = [actions for row, _, _, actions in app_channel_tasks.waiting_reviews(root, actor)
                 if row["id"] == issue["id"]]
    assert ("accept" in actions) is (not blocker) and "rework" in actions
    decision = SimpleNamespace(taskId=result["taskId"], revision=1, action="accept")

    def accept():
        review_message_task(board, actor, issue["id"], where["id"], {}, decision, home["service"], lambda _: True)

    if blocker:
        with pytest.raises(WorkChanged, match="项目测试"):
            accept()
        assert board.issue(issue["id"])["status"] == "in_review"
    else:
        accept()
        assert board.issue(issue["id"])["status"] == "done"


async def test_channel_delivery_checks_the_exact_card_before_owner_acceptance(team, alex):
    thread = _approve(team.root, alex.actor, team.channel_id, None, "项目测试必须通过")
    async with _client(team) as owner:
        _, _, card = await _deliver(owner, team, "请修改 app.txt 里的说明", thread=thread)
        work = await _until(lambda: app_channel_tasks.delivery_work(team.root, card))
        detail = f"{team.base}/issues/by-number/{work['issueNumber']}"
        dispatch = (await owner.get(detail)).json()["channelDispatch"]
        assert dispatch["verificationBlocker"] == "not_run" and not dispatch["canAccept"]
        [notice] = app_work_inbox.items(team.root, alex.actor)
        assert notice["kind"] == "work_blocked" and not notice["allowedActions"]
        assert notice["source"]["threadId"] == thread and "项目测试" in notice["latest"]["text"]
        decision = {"action": "accept", "taskId": dispatch["taskId"], "revision": dispatch["revision"]}
        response = await owner.post(f"{team.base}/issues/{work['issueId']}/review", json=decision)
        assert response.status_code == 409, response.text
        assert Board(team.root).issue(work["issueId"])["status"] == "in_review"
