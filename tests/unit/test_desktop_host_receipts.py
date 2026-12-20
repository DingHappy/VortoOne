"""Native owner receipts are explicit, participant-scoped and never advance read markers."""

import asyncio
from uuid import uuid4

import pytest

from src.agents.principal import MEMBER, OWNER, Principal
from src.gateway import desktop_host_receipts as host
from src.gateway.desktop_link import GuestError
from src.gateway.relay_channels import approve_member, dispatch
from src.utils.ids import workspace_owner_id
from src.workflow.members import inbox_events
from src.workflow.members.channels import TeamChannels
from src.workflow.members.direct_messages import DirectMessages


@pytest.fixture
def workspace(tmp_path):
    root = str(tmp_path)
    owner = Principal(OWNER, workspace_owner_id(root), root)
    team = TeamChannels(root, owner.id)
    grant = team.create(owner, "共同频道", "", "private", [], [])["id"]
    first, second = [
        Principal(MEMBER, approve_member(root, str(i), f"person{i}@example.test", [grant]), root)
        for i in (2, 3)
    ]
    return root, owner, team, grant, first, second


def request(root, channel, **fields):
    return host.host_receipts(root, {"action": "host-receipts", "channelId": channel, **fields})


async def test_owner_cannot_guess_delivery_from_native_read_or_ack_unlisted_messages(workspace):
    root, owner, team, grant, first, _ = workspace
    other = team.create(owner, "other", "", "private", [], [first.id])["id"]
    outside = team.post(first, other, "other channel")["id"]
    own = team.post(owner, grant, "mine")["id"]
    ids = [team.post(first, grant, str(i))["id"] for i in range(4)]
    reply = team.post(first, grant, "thread", thread=ids[0])["id"]
    missing = str(uuid4())

    def counts(channel, messages):
        return team.history.receipt_counts(channel, first.id, messages)

    assert await request(root, grant, delivered=[ids[0], own, ids[0], reply, outside, missing],
                         read=[ids[2], reply], mine=[own, missing, outside, ids[0]]) == {
        "receipts": {own: {"delivered": 0, "read": 0}},
    }
    assert counts(other, [outside])[outside]["delivered"] == 0
    assert counts(grant, [reply]) == {}
    assert next(c for c in team.list(owner) if c["id"] == grant)["unreadCount"] > 0
    team.read(owner, grant)
    assert counts(grant, ids) == {
        ids[0]: {"delivered": 1, "read": 0},
        ids[1]: {"delivered": 0, "read": 0},
        ids[2]: {"delivered": 1, "read": 1},
        ids[3]: {"delivered": 0, "read": 0},
    }
    team.join(owner, grant, False)
    with pytest.raises(GuestError, match="forbidden"):
        await request(root, grant, read=[ids[3]], mine=[own])
    assert counts(grant, ids)[ids[3]]["read"] == 0


async def test_only_the_two_native_dm_participants_can_observe_or_confirm(workspace):
    root, owner, _, grant, first, second = workspace
    dm = DirectMessages(root, {"userId": owner.id})
    key = dm.open(first, owner.id)["channelId"]
    secret = dm.open(first, second.id)["channelId"]
    mine = dm.send(owner, key, "owner", client_id="1", reply_to=None)["id"]
    theirs = dm.send(first, key, "guest", client_id="2", reply_to=None)["id"]
    hidden = dm.send(first, secret, "guest only", client_id="3", reply_to=None)["id"]
    dm.mark_read(owner, key)
    assert dm.history.receipt_counts(key, first.id, [theirs])[theirs]["read"] == 0
    assert await request(root, key, delivered=[theirs, hidden], mine=[mine, theirs, hidden]) == {
        "receipts": {mine: {"delivered": 0, "read": 0}},
    }
    assert dm.history.receipt_counts(key, first.id, [theirs])[theirs] == {"delivered": 1, "read": 0}
    with pytest.raises(GuestError, match="forbidden"):
        await request(root, secret, read=[hidden], mine=[hidden])
    assert dm.history.receipt_counts(secret, first.id, [hidden])[hidden]["delivered"] == 0
    await dispatch(root, [grant], {"op": "dm_read", "channelId": grant, "memberId": owner.id,
                                   "messageId": mine}, member_id=first.id, subject="2")
    assert await request(root, key, mine=[mine]) == {"receipts": {mine: {"delivered": 1, "read": 1}}}


@pytest.mark.parametrize("invalid", [
    {"wait": 1}, {"mine": "value"}, {"actor": "other"}, {"read": [None]},
    {"prior": {}}, {"wait": True, "prior": {"other": {"delivered": 0, "read": 0}}},
    {"wait": True, "mine": ["x"], "prior": {"x": {"delivered": 0, "read": 1}}},
    {"delivered": [str(uuid4())] * 51}, {"read": [str(uuid4())] * 51}, {"mine": [str(uuid4())] * 51},
])
async def test_reject_invalid_reports(workspace, invalid):
    root, _, _, grant, _, _ = workspace
    with pytest.raises(GuestError, match="invalid"):
        await request(root, grant, **invalid)
    with pytest.raises(GuestError, match="forbidden"):
        await request(root, "dm_agent", mine=[])


@pytest.mark.parametrize("private", [False, True])
async def test_wait_only_returns_on_requested_receipts_and_unregisters(workspace, monkeypatch, private):
    root, owner, team, grant, first, _ = workspace
    if private:
        dm = DirectMessages(root, {"userId": owner.id})
        key = dm.open(first, owner.id)["channelId"]

        def post(client):
            return dm.send(owner, key, "new", client_id=client, reply_to=None)["id"]

        command = {"op": "dm_delivered", "memberId": owner.id, "channelId": grant}
    else:
        key = grant

        def post(client):
            return team.post(owner, grant, "new", client_id=client)["id"]

        command = {"op": "delivered", "channelId": grant}
    target = post("one")
    prior = (await request(root, key, mine=[target]))["receipts"]
    ready = asyncio.Event()
    original = host.ChannelWatch.wait

    async def watching(watch):
        ready.set()
        return await original(watch)

    monkeypatch.setattr(host.ChannelWatch, "wait", watching)
    waiting = asyncio.create_task(request(root, key, mine=[target], wait=True, prior=prior))
    await asyncio.wait_for(ready.wait(), 2)
    ready.clear()
    unrelated = post("two")
    await asyncio.wait_for(ready.wait(), 2)
    ready.clear()
    await dispatch(root, [grant], {**command, "messageId": unrelated}, member_id=first.id, subject="2")
    await asyncio.wait_for(ready.wait(), 2)
    assert not waiting.done()
    await dispatch(root, [grant], {**command, "messageId": target}, member_id=first.id, subject="2")
    assert await asyncio.wait_for(waiting, 2) == {"receipts": {target: {"delivered": 1, "read": 0}}}
    # A receipt arriving before the next poll must not be delayed until timeout.
    caught_up = await asyncio.wait_for(request(root, key, mine=[target], wait=True, prior=prior), 2)
    assert caught_up == {"receipts": {target: {"delivered": 1, "read": 0}}}
    assert not inbox_events.active_subscriber_count(root, owner.id)


async def test_wait_times_out_with_current_snapshot_and_cancels_cleanly(workspace, monkeypatch):
    root, owner, team, grant, _, _ = workspace
    key = team.post(owner, grant, "test")["id"]
    assert host._WAIT_SECONDS == 22
    monkeypatch.setattr(host, "_WAIT_SECONDS", .1)
    loop = asyncio.get_running_loop()
    started = loop.time()
    assert await request(root, grant, mine=[key], wait=True) == {
        "receipts": {key: {"delivered": 0, "read": 0}},
    }
    assert loop.time() - started >= .08
    monkeypatch.setattr(host, "_WAIT_SECONDS", 22)
    pending = asyncio.create_task(request(root, grant, mine=[key], wait=True))
    await asyncio.sleep(0)
    assert inbox_events.active_subscriber_count(root, owner.id) == 1
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert not inbox_events.active_subscriber_count(root, owner.id)
