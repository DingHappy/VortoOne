from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from src.agents.principal import OWNER, Principal
from src.web import app_channels, app_personal_muse_channel as muse
from src.workflow.board.store import Board


def _workspace(tmp_path):
    root = str(tmp_path)
    channels = app_channels.channels(root)
    owner = Principal(OWNER, channels.owner_id, root)
    return root, channels, owner, Board(root)


def _issue_for(channels, owner, board, name, *, visibility="private"):
    channel = channels.create(owner, name, "", visibility, [], [])["id"]
    parent = channels.post(owner, channel, "频道里的私有正文")
    message = channels.post(owner, channel, "另一个需要保留私密的回帖", thread=parent["id"])
    author = {"type": "person", "id": owner.id}
    issue, _ = board.create_from_message(
        author, {"title": "不应发给 Muse 的标题", "description": "只留在本地的说明", "assignee": author},
        {"type": "message", "channelId": channel, "threadId": parent["id"], "messageId": message["id"]},
        client_id=channel, fingerprint=channel,
    )
    return channel, parent, message, issue


def test_muse_reply_keeps_original_thread_and_review_card(tmp_path):
    root, channels, owner, board = _workspace(tmp_path)
    channel, parent, source, issue = _issue_for(channels, owner, board, "试验频道")
    assert muse.status(root, owner, channel) == {"connected": False}
    token = muse.connect(root, owner, channel)["token"]
    assert muse.status(root, owner, channel)["connected"] is True
    dispatched = muse.dispatch(root, owner, channel, issue["id"], "本次允许发送的核对请求")
    assert muse.dispatch(root, owner, channel, issue["id"], "本次允许发送的核对请求") == dispatched
    assert muse.pending(root, token) == [
        {"taskId": dispatched["taskId"], "title": "VortoOne 频道任务", "prompt": "本次允许发送的核对请求"},
    ]
    assert muse.delivery(root, owner, channel, issue["id"])["status"] == "read"
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: muse.reply(root, token, dispatched["taskId"], "已经核对。"), range(2)))
    assert outcomes[0] == outcomes[1]
    assert outcomes[0]["issueId"] == issue["id"] and outcomes[0]["status"] == "replied"
    replies = [item for item in channels.messages(owner, channel, thread=parent["id"])
               if item["author"]["id"] == muse.EXTERNAL_MUSE_ID]
    [reply] = replies
    assert reply["id"] == outcomes[0]["replyId"] and reply["meta"]["replyTo"] == source["id"]
    assert board.issue(issue["id"])["status"] == "in_review"
    assert board.issue(issue["id"])["assignee"] == issue["assignee"]
    assert len(board.issues()) == 1
    assert muse.pending(root, token) == []
    with pytest.raises(muse.MuseChannelError, match="不能改成另一份回复") as conflict:
        muse.reply(root, token, dispatched["taskId"], "换一份回答")
    assert conflict.value.status == 409


def test_grants_are_private_channel_scoped_and_revocable(tmp_path):
    root, channels, owner, board = _workspace(tmp_path)
    first, _, _, a = _issue_for(channels, owner, board, "私有一")
    second, _, _, b = _issue_for(channels, owner, board, "私有二")
    public, _, _, _ = _issue_for(channels, owner, board, "公开频道", visibility="public")
    with pytest.raises(muse.MuseChannelError) as public_grant:
        muse.connect(root, owner, public)
    assert public_grant.value.status == 403
    token_a = muse.connect(root, owner, first)["token"]
    token_b = muse.connect(root, owner, second)["token"]
    task_a = muse.dispatch(root, owner, first, a["id"], "第一间频道任务")
    task_b = muse.dispatch(root, owner, second, b["id"], "第二间频道任务")
    assert [row["taskId"] for row in muse.pending(root, token_a)] == [task_a["taskId"]]
    with pytest.raises(muse.MuseChannelError) as wrong_room:
        muse.reply(root, token_b, task_a["taskId"], "不得跨频道")
    assert wrong_room.value.status == 404
    with pytest.raises(muse.MuseChannelError) as duplicate_grant:
        muse.connect(root, owner, first)
    assert duplicate_grant.value.status == 409
    assert [row["taskId"] for row in muse.pending(root, token_a)] == [task_a["taskId"]]
    muse.revoke(root, owner, first)
    replacement = muse.connect(root, owner, first)["token"]
    with pytest.raises(muse.MuseChannelError) as rotated:
        muse.pending(root, token_a)
    assert rotated.value.status == 401
    assert muse.pending(root, replacement) == []
    assert muse.delivery(root, owner, first, a["id"]) == {**task_a, "status": "disconnected", "wasRead": True}
    muse.revoke(root, owner, second)
    with pytest.raises(muse.MuseChannelError) as revoked:
        muse.reply(root, token_b, task_b["taskId"], "不能在撤销后回帖")
    assert revoked.value.status == 401


def test_redelivery_after_expiration_requires_live_source_and_reviewer(tmp_path):
    root, channels, owner, board = _workspace(tmp_path)
    channel, parent, _, issue = _issue_for(channels, owner, board, "授权到期频道")
    first = muse.connect(root, owner, channel)
    initial = muse.dispatch(root, owner, channel, issue["id"], "审核第一次说明")
    channels.change_thread(owner, parent["id"], "close")
    assert muse.delivery(root, owner, channel, issue["id"]) == {
        **initial, "status": "blocked", "reason": "source_unavailable",
    }
    channels.change_thread(owner, parent["id"], "reopen")
    assert muse.delivery(root, owner, channel, issue["id"]) == initial
    board.update(issue["id"], issue["createdBy"], {"assignee": None})
    assert muse.delivery(root, owner, channel, issue["id"]) == {
        **initial, "status": "blocked", "reason": "task_not_open",
    }

    with board._db(write=True) as conn:
        conn.execute("UPDATE personal_muse_channel_grants SET expires_at = 0 WHERE channel_id = ?", (channel,))
    assert muse.status(root, owner, channel) == {"connected": False}
    assert muse.delivery(root, owner, channel, issue["id"]) == {
        **initial, "status": "disconnected", "wasRead": False,
    }
    fresh = muse.connect(root, owner, channel)
    with pytest.raises(muse.MuseChannelError) as expired:
        muse.pending(root, first["token"])
    assert expired.value.status == 401
    with pytest.raises(muse.MuseChannelError) as unassigned:
        muse.dispatch(root, owner, channel, issue["id"], "审核新的说明", retry=True, grant_id=fresh["grantId"])
    assert unassigned.value.code == "task_not_open"
    assert len(board.issues()) == 1 and muse.pending(root, fresh["token"]) == []
    board.update(issue["id"], issue["createdBy"], {"assignee": issue["assignee"]})
    resent = muse.dispatch(root, owner, channel, issue["id"], "审核新的说明", retry=True, grant_id=fresh["grantId"])
    delivered = muse.reply(root, fresh["token"], resent["taskId"], "已审核。")
    assert delivered["issueId"] == issue["id"] and resent["taskId"] != initial["taskId"]
    assert board.issue(issue["id"])["status"] == "in_review"


@pytest.mark.parametrize("recovery", [
    "inbox", "owner", "owner_after_revoke", "owner_after_archive_thread", "reply_retry", "retry_after_revoke",
])
def test_recovers_channel_post_after_losing_board_commit(tmp_path, monkeypatch, recovery):
    root, channels, owner, board = _workspace(tmp_path)
    channel, parent, _, issue = _issue_for(channels, owner, board, "重试频道")
    token = muse.connect(root, owner, channel)["token"]
    task = muse.dispatch(root, owner, channel, issue["id"], "检查内容")
    original_db = Board._db

    @contextmanager
    def broken_commit(self, *, write=False):
        with original_db(self, write=write) as conn:
            yield conn
            if write:
                raise OSError("simulated loss of board commit after the channel commit")

    with monkeypatch.context() as mocked:
        mocked.setattr(Board, "_db", broken_commit)
        with pytest.raises(OSError, match="simulated loss"):
            muse.reply(root, token, task["taskId"], "已核对。")

    [original] = [m for m in channels.messages(owner, channel, thread=parent["id"])
                  if m["author"]["id"] == muse.EXTERNAL_MUSE_ID]
    assert board.issue(issue["id"])["status"] == "todo"
    if recovery == "inbox":
        assert muse.pending(root, token) == []
    elif recovery == "owner_after_revoke":
        muse.revoke(root, owner, channel)
    elif recovery == "owner_after_archive_thread":
        channels.change_thread(owner, parent["id"], "archive")
    elif recovery == "reply_retry":
        with pytest.raises(muse.MuseChannelError, match="不能改成另一份回复"):
            muse.reply(root, token, task["taskId"], "换了一份回答。")
        assert muse.reply(root, token, task["taskId"], "已核对。")["replyId"] == original["id"]
    elif recovery == "retry_after_revoke":
        muse.revoke(root, owner, channel)
        fresh = muse.connect(root, owner, channel)
        token = fresh["token"]
        with pytest.raises(muse.MuseChannelError) as refused:
            muse.dispatch(root, owner, channel, issue["id"], "核对新说明", retry=True, grant_id=fresh["grantId"])
        assert refused.value.code == "already_replied"
        with board._db() as conn:
            receipt = conn.execute("SELECT reply_id FROM personal_muse_channel_tasks WHERE id = ?",
                                   (task["taskId"],)).fetchone()
        assert receipt["reply_id"] == original["id"]

    receipt = muse.delivery(root, owner, channel, issue["id"])
    assert receipt["status"] == "replied" and receipt["replyId"] == original["id"]
    expected_status = "todo" if recovery == "owner_after_archive_thread" else "in_review"
    assert board.issue(issue["id"])["status"] == expected_status
    if recovery != "owner_after_revoke":
        assert muse.pending(root, token) == []
    assert len([m for m in channels.messages(owner, channel, thread=parent["id"])
                if m["author"]["id"] == muse.EXTERNAL_MUSE_ID]) == 1


def test_muse_reply_does_not_override_an_intervening_change_to_the_card(tmp_path, monkeypatch):
    root, channels, owner, board = _workspace(tmp_path)
    channel, _, _, issue = _issue_for(channels, owner, board, "真人改过任务")
    token = muse.connect(root, owner, channel)["token"]
    outgoing = muse.dispatch(root, owner, channel, issue["id"], "检查内容")

    monkeypatch.setattr("src.workflow.board.store._now", lambda: "2099-01-01T00:00:00.000Z")
    edited = board.update(issue["id"], issue["createdBy"], {"status": "in_progress", "title": "真人修改后的标题"})
    outcome = muse.reply(root, token, outgoing["taskId"], "收到结果。")
    assert outcome["status"] == "replied"
    assert board.issue(issue["id"]) == edited
