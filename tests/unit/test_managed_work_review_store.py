"""The public Codex review revision can recover a partially committed projection."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.agents.principal import OWNER, Principal
from src.utils.ids import workspace_owner_id
from src.workflow.board.channel_tasks import (
    ManagedDeliveryConflict,
    dispatch_view,
    managed_delivery_preview,
    peer_id,
    review_message_task,
    submit_managed_delivery,
    sync_message_task,
)
from src.workflow.board.store import Board, BoardError, WorkChanged
from src.workflow.members.team_context import read_context
from src.workflow.tasks.collaboration import CollaborationService
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_channel_message_tasks import _message
from tests.unit.test_member_agents import home  # noqa: F401
from tests.unit.test_team_channels import _create


def _work(home, assignee):
    root = home["root"]
    actor = Principal(OWNER, workspace_owner_id(root), root)
    path = _create(home, "managed-review-store")
    channel = path.rsplit("/", 1)[-1]
    message = _message(home["owner"], path, "Source for a verified refund edit")
    issue, _ = Board(root).create_from_message(
        {"type": "person", "id": actor.id}, {"title": "Refund", "assignee": assignee or {"type": "person", "id": actor.id}},
        {"type": "message", "channelId": channel, "messageId": message, "threadId": None},
        client_id=str(uuid4()), fingerprint=str(uuid4()),
    )
    return root, actor, {"issueId": issue["id"], "id": channel, "thread": message, "message": message}


def _publish_params(root, actor, where):
    work_version = read_context(root, actor, where)["version"]
    artifact = {"project": "payments", "head": "a" * 40, "base": "b" * 40, "digest": "c" * 64,
                "files": ["src/refund.py"], "verified": None}
    return {"work_version": work_version, "command_id": str(uuid4()), "delivery_id": "d" * 64,
            "summary": "Owner-selected public summary",
            "validate": lambda state, *, repairing=False: (read_context(root, actor, where, state=state), artifact)}


def test_interrupted_board_attach_replays_exactly_one_public_revision(home, monkeypatch):
    root, actor, where = _work(home, None)
    member, role = {"id": "codex"}, {"id": "developer"}
    board = Board(root)
    args = _publish_params(root, actor, where)
    args.update(expected_task_id=None, expected_revision=None)
    attach = Board.attach_managed_review

    def interrupted(*_args):
        raise OSError("attachment failed after saving the public review")

    monkeypatch.setattr(Board, "attach_managed_review", interrupted)
    with pytest.raises(OSError, match="attachment failed"):
        submit_managed_delivery(root, actor, member, role, where, **args)
    assert board.read_message_task(where["issueId"])["task_id"] is None

    monkeypatch.setattr(Board, "attach_managed_review", attach)
    result = submit_managed_delivery(root, actor, member, role, where, **args)
    task = TaskLedger(root).load(result["taskId"], strict_io=True)
    assert task.collaboration["round"] == 1
    assert len(task.collaboration["managed_work_reviews"]) == 1
    assert len([m for m in task.collaboration["messages"] if m["kind"] == "submitted"]) == 1
    assert board.issue(where["issueId"])["status"] == "in_review"

    def unavailable(*_args):
        pytest.fail("a retry of a committed submission must not reopen private delivery state")

    args["validate"] = unavailable
    assert submit_managed_delivery(root, actor, member, role, where, **args) == result
    with pytest.raises(ManagedDeliveryConflict, match="内容已变化"):
        submit_managed_delivery(root, actor, member, role, where, **{**args, "summary": "Changed"})


def test_scope_currently_reserved_by_a_regular_task_cannot_be_reassigned(home):
    root, actor, where = _work(home, {"type": "agent", "id": home["agent"]["id"]})
    member, role = {"id": "codex"}, {"id": "developer"}
    preview = managed_delivery_preview(root, actor, member, where)
    assert preview["taskId"] and not preview["canSubmit"]
    args = _publish_params(root, actor, where)
    args.update(expected_task_id=preview["taskId"], expected_revision=preview["revision"])
    with pytest.raises(ManagedDeliveryConflict, match="其他派发"):
        submit_managed_delivery(root, actor, member, role, where, **args)
    assert Board(root).read_message_task(where["issueId"])["task_id"] == preview["taskId"]


def test_revised_submission_stays_hidden_until_its_board_revision_is_attached(home, monkeypatch):
    root, actor, where = _work(home, None)
    member, role = {"id": "codex"}, {"id": "developer"}
    board = Board(root)
    args = _publish_params(root, actor, where)
    issue_id = where["issueId"]
    first = submit_managed_delivery(root, actor, member, role, where,
                                    expected_task_id=None, expected_revision=None, **args)
    with pytest.raises(BoardError, match="只有确认交付的所有者"):
        board.update(issue_id, {"type": "person", "id": "other"}, {"status": "in_progress"})
    board.update(issue_id, {"type": "person", "id": "other"}, {"status": "in_review"})
    assert board.read_message_task(issue_id)["follow_dispatch"]

    review_message_task(board, actor, issue_id, where["id"], {},
                        SimpleNamespace(taskId=first["taskId"], revision=1, action="rework", note="Check the total"),
                        None, lambda _task: True)
    new = _publish_params(root, actor, where)
    new.update(delivery_id="e" * 64, summary="Revised and selected public summary")
    new.update(expected_task_id=first["taskId"], expected_revision=1)
    attach = Board.attach_managed_review

    def interrupted(*_args):
        raise OSError("attachment failed")

    monkeypatch.setattr(Board, "attach_managed_review", interrupted)
    with pytest.raises(OSError, match="attachment failed"):
        submit_managed_delivery(root, actor, member, role, where, **new)
    carrier = TaskLedger(root).load(first["taskId"], strict_io=True)
    assert carrier.collaboration["round"] == 2
    sync_message_task(root, carrier)
    current = dispatch_view(board, board.issue(issue_id), include_result=True)
    assert current["revision"] == 1 and current["result"] == args["summary"]
    assert current["reviewState"] == "rework_requested" and current["requestedChanges"] == "Check the total"
    assert read_context(root, actor, where)["facts"]["work"]["submission"]["managedCodex"] is True

    monkeypatch.setattr(Board, "attach_managed_review", attach)
    second = submit_managed_delivery(root, actor, member, role, where, **new)
    assert second["revision"] == 2
    current = dispatch_view(board, board.issue(issue_id), include_result=True, include_history=True)
    assert current["revision"] == 2 and current["result"] == new["summary"]
    assert current["history"][0]["requestedChanges"] == "Check the total"


def test_changed_criteria_and_spec_require_a_fresh_explicit_revision(home):
    from src.workflow.members.channels import TeamChannels
    from src.workflow.members.spec_cards import SpecCards

    root, actor, where = _work(home, None)
    member, role = {"id": "codex"}, {"id": "developer"}
    board = Board(root)
    channels = TeamChannels(root, actor.id)
    cards = SpecCards(channels.registry.directory)

    def publish_spec(version, criterion):
        card = cards.submit(channel=where["id"], thread=where["thread"], staff="pm", agent=home["agent"]["id"],
                            page="refund-spec", slug="refund-spec", title="Refund specification", version=version,
                            acceptance=[criterion], body=criterion)
        cards.decide(card["id"], state="approved", person=actor.id, target=where["id"])
        channels.post(actor, where["id"], criterion, thread=where["thread"], card="spec:handoff:" + card["id"])
        cards.handed_off(card["id"], where["thread"])
        return card["id"]

    old_spec = publish_spec(1, "Refund on the original card")
    first = submit_managed_delivery(root, actor, member, role, where, expected_task_id=None, expected_revision=None,
                                    **_publish_params(root, actor, where))
    task_id = first["taskId"]
    old_origin = TaskLedger(root).load(task_id).collaboration["dispatch"]["channel"]
    reviewer_id = peer_id(task_id, 1)
    review = CollaborationService(root, f"private-channel-draft:{reviewer_id}")
    review.create("Refund", "reviewer", task_id=reviewer_id, dispatch={"member": "reviewer", "channel": old_origin})
    review.start(reviewer_id, 1)
    review.finish(reviewer_id, 1, "Missing the replacement-card case")

    changed_spec = publish_spec(2, "Also cover refunds after a card replacement")
    issue = board.update(where["issueId"], {"type": "person", "id": actor.id},
                         {"criteria": ["Check the replacement-card amounts"]})
    board.set_criterion(issue["id"], issue["criteria"][0]["id"], True, {"type": "person", "id": actor.id})
    accept = SimpleNamespace(taskId=task_id, revision=1, action="accept")
    with pytest.raises(WorkChanged, match="依据"):
        review_message_task(board, actor, issue["id"], where["id"], {}, accept, home["service"], lambda _task: True)
    assert read_context(root, actor, where)["facts"]["approvedHandoff"]["id"] == changed_spec
    returned = SimpleNamespace(taskId=task_id, revision=1, action="rework", note="Use the newly approved specification")
    review_message_task(board, actor, issue["id"], where["id"], {}, returned, home["service"], lambda _task: True)
    second = _publish_params(root, actor, where)
    second.update(delivery_id="e" * 64, summary="Revised public result under approved spec two")
    assert submit_managed_delivery(root, actor, member, role, where,
                                   expected_task_id=task_id, expected_revision=1, **second)["revision"] == 2
    current = board.issue(issue["id"])
    assert not current["criteria"][0]["done"]
    result = dispatch_view(board, current, include_result=True, include_history=True)
    assert result["history"][0]["peer"]["result"] == "Missing the replacement-card case"
    task = TaskLedger(root).load(task_id, strict_io=True)
    assert [row["origin"]["specId"] for row in task.collaboration["managed_work_reviews"]] == [old_spec, changed_spec]
    assert not home["pool"].jobs
