"""Authorized Board projections stay in step with a personal Muse handoff."""

from src.web.muse_channel_bridge import app
from tests.unit.test_member_agents import _join, home  # noqa: F401
from tests.unit.test_personal_muse_channel import _client, _owner, _source_task
from tests.unit.test_team_channels import _create


def test_muse_handoff_pending_and_reply_across_boards(home, monkeypatch):
    monkeypatch.setenv("VORTOONE_MUSE_CHANNEL_TRIAL", "1")
    monkeypatch.setenv("VORTOONE_MUSE_CHANNEL_PUBLIC_URL", "http://127.0.0.1:50882")
    reviewer = _join(home)
    reader = _join(home, email="muse.reader@example.test")
    outsider = _join(home, email="muse.outsider@example.test")
    owner = _owner(home)
    room = _create(home, "muse-projection", visibility="private", people=[reviewer.member_id, reader.member_id])
    issue, source_message = _source_task(home, room, reviewer, "projection")
    muse = f"{room}/personal-muse"
    token = owner.post(muse, json={}).json()["token"]
    dispatch = owner.post(f"{muse}/tasks/{issue['id']}", json={"prompt": "Secret handoff text"})
    assert dispatch.status_code == 200, dispatch.text
    task_id = dispatch.json()["taskId"]
    issues_url = f"{home['base']}/issues"
    detail_url = f"{issues_url}/by-number/{issue['number']}"

    for viewer in (owner, reviewer):
        detail = viewer.get(detail_url)
        assert detail.json()["personalMusePending"] is True
        assert "Secret handoff text" not in detail.text
        [card] = [card for card in viewer.get(issues_url).json()["issues"] if card["id"] == issue["id"]]
        assert card["personalMusePending"] is True
    assert "personalMusePending" not in reader.get(detail_url).json()
    assert outsider.get(detail_url).status_code == 404
    assert outsider.get(f"{room}/board").status_code == 404

    response = _client(app).post(
        f"/tasks/{task_id}/reply",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "Reviewed result"},
    )
    assert response.status_code == 200, response.text
    reply_id = response.json()["replyId"]
    detail = reviewer.get(detail_url).json()
    assert "personalMusePending" not in detail
    assert detail["personalMuseReply"] == {"threadId": source_message, "replyId": reply_id, "result": "Reviewed result"}
    [listed] = [card for card in reviewer.get(issues_url).json()["issues"] if card["id"] == issue["id"]]
    assert listed["status"] == "in_review"
    assert "personalMusePending" not in listed and "personalMuseReply" not in listed
    [card] = [card for card in reviewer.get(f"{room}/board").json()["items"] if card.get("issueId") == issue["id"]]
    assert card["state"] == "in_review" and card["resultPreview"] == "Reviewed result"
    assert card["messageId"] == source_message
    assert card["personalMuseReply"] == {"threadId": source_message, "replyId": reply_id}

    waiting_issue, _ = _source_task(home, room, reviewer, "waiting")
    waiting_detail = f"{issues_url}/by-number/{waiting_issue['number']}"
    assert owner.post(f"{muse}/tasks/{waiting_issue['id']}", json={"prompt": "Later task"}).status_code == 200
    assert reviewer.get(waiting_detail).json()["personalMusePending"] is True
    assert owner.delete(muse).status_code == 200
    assert "personalMusePending" not in reviewer.get(waiting_detail).json()
