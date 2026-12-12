"""Isolated host policy for paired relay devices. No live bridge or model."""
from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import pytest

from src.agents.principal import MEMBER, OWNER, Principal
from src.utils.ids import workspace_owner_id
from src.gateway.relay_channels import approve_member, available_channels, dispatch
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.channels import TeamChannels


@pytest.fixture
def team(tmp_path):
    root = str(tmp_path)
    owner = Principal(OWNER, workspace_owner_id(root), root)
    channels = TeamChannels(root, owner.id)
    _, token = channels.registry.invite(owner)
    person = Principal(MEMBER, channels.registry.accept_invitation(token, "小王"), root)
    private = channels.create(owner, "研发", "do not export topic", "private", [], [person.id])["id"]
    other = channels.create(owner, "公开", "", "public", [], [])["id"]
    return root, channels, owner, person, private, other


def send(channel, text="hello"):
    return {"op": "send", "channelId": channel, "clientId": "device_1-2", "text": text}


async def test_only_paired_joined_channels_and_no_dms_even_if_granted(team):
    root, channels, owner, _, channel, other = team
    assert {row["id"] for row in available_channels(root)} == {channel, other}
    assert await dispatch(root, [channel], {"op": "channels"}) == {"channels": [{"id": channel, "name": "研发"}]}
    assert await dispatch(root, [], {"op": "channels"}) == {"channels": []}
    for candidate in (other, str(uuid4()), "dm_person", "codex_session", "../../private", "ch_" + "a" * 32):
        grant = [channel] if candidate == other else [channel, candidate]
        for request in (send(candidate), {"op": "messages", "channelId": candidate},
                        {"op": "read", "channelId": candidate, "messageId": str(uuid4())}):
            with pytest.raises(ValueError, match="^forbidden$"):
                await dispatch(root, grant, request)
    assert not channels.messages(owner, other)


@pytest.mark.parametrize("revoke", ["leave", "archive"])
async def test_live_access_is_checked_again_after_pairing(team, revoke):
    root, channels, owner, _, channel, _ = team
    message = channels.post(owner, channel, "initial")
    if revoke == "leave":
        channels.join(owner, channel, False)
    else:
        channels.archive(owner, channel, True)
    assert await dispatch(root, [channel], {"op": "channels"}) == {"channels": []}
    for request in (send(channel), {"op": "messages", "channelId": channel},
                    {"op": "read", "channelId": channel, "messageId": message["id"]}):
        with pytest.raises(ValueError, match="^forbidden$"):
            await dispatch(root, [channel], request)


async def test_top_level_text_only_with_exact_retries_and_no_dispatch(team, monkeypatch):
    root, channels, owner, person, channel, _ = team
    channels.set_agent(owner, channel, "alex", True)
    channels.update(owner, channel, {"autoContinue": True})

    def unexpected(*args, **kwargs):
        pytest.fail("relay traffic must not start an agent")

    monkeypatch.setattr("src.web.app_channel_agents.call", unexpected)
    channels.post(person, channel, "进度怎么样？")
    request = send(channel, "已完成初稿")
    sent, replay = await asyncio.gather(*(dispatch(root, [channel], request) for _ in range(2)))
    assert sent == replay and sent["message"]["mine"]
    assert set(sent["message"]) == {"id", "author", "text", "createdAt", "mine"}
    with pytest.raises(ValueError, match="^invalid$"):
        await dispatch(root, [channel], send(channel, "changed"))
    page = await dispatch(root, [channel], {"op": "messages", "channelId": channel})
    assert len(page["messages"]) == 2 and not page["more"]
    assert page["messages"][1] == sent["message"]
    assert page["messages"][0]["author"] == "小王" and not page["messages"][0]["mine"]
    assert channels.messages(owner, channel)[-1]["threadId"] is None


async def test_unknown_fields_commands_and_credentials_do_not_reach_history(team):
    root, channels, owner, _, channel, _ = team
    requests = [None, [], {}, {"op": []}, {"op": "tools"}, {"op": "channels", "path": root},
                {"op": "messages", "channelId": channel, "before": "2026-12-10"},
                {**send(channel), "clientId": "../id"}, {**send(channel), "text": False}]
    requests.extend({**send(channel), field: "x"} for field in
                    ("path", "actor", "threadId", "tool", "attachments", "media", "sessionId", "token"))
    requests.extend(send(channel, text) for text in (
        "", "  ", "x" * 2001, "@alex", "hi ＠assistant", "@everyone", "/pi run", "a\x00b",
        "sk-synthetic1234567890123", "v2m_demo_key", "token=example", "read /etc/demo", "file:///private/foo",
        "https://example.invalid/?ticket=secret",
    ))
    for request in requests:
        with pytest.raises(ValueError, match="^invalid$"):
            await dispatch(root, [channel], request)
    assert not channels.messages(owner, channel)


async def test_history_never_exports_cards_voice_tickets_or_internal_errors(team, monkeypatch):
    root, channels, owner, _, channel, _ = team
    channels.post(owner, channel, "private transcript", media={
        "kind": "voice", "clipId": "secret-clip", "durationMs": 1200, "peaks": [], "expiresAt": "later"})
    channels.post(owner, channel, "decision", card="decision:mission:private")
    channels.post(owner, channel, "vortoone://invite?ticket=sensitive")
    channels.post(owner, channel, "key sk-synthetic1234567890123")
    channels.post(owner, channel, "local /Users/test/private")
    req = {"op": "messages", "channelId": channel}
    page = await dispatch(root, [channel], req)
    assert len(page["messages"]) == 5
    assert {row["text"] for row in page["messages"]} == {"[此消息未同步]"}
    assert all(set(row) == {"id", "author", "text", "createdAt", "mine"} for row in page["messages"])

    def broken(*args, **kwargs):
        raise OSError("private host details")

    monkeypatch.setattr(TeamChannels, "messages", broken)
    with pytest.raises(ValueError, match="^unavailable$"):
        await dispatch(root, [channel], req)


async def test_page_limits_are_gapless_and_anchors_are_channel_local(team):
    root, channels, owner, _, channel, other = team
    req = {"op": "messages", "channelId": channel}
    ids = [channels.post(owner, channel, str(i))["id"] for i in range(53)]
    last = await dispatch(root, [channel], req)
    assert [m["id"] for m in last["messages"]] == ids[3:] and last["more"]
    first = await dispatch(root, [channel], {**req, "before": last["messages"][0]["id"]})
    assert [m["id"] for m in first["messages"]] == ids[:3] and not first["more"]
    elsewhere = channels.post(owner, other, "elsewhere")
    reply = channels.post(owner, channel, "reply", thread=ids[0])
    for row in (elsewhere, reply):
        with pytest.raises(ValueError):
            await dispatch(root, [channel, other], {**req, "before": row["id"]})
        with pytest.raises(ValueError):
            await dispatch(root, [channel, other], {"op": "read", "channelId": channel, "messageId": row["id"]})


async def test_large_messages_fit_and_can_be_paged(team):
    root, channels, owner, _, channel, _ = team
    ids = [channels.post(owner, channel, "💡" * 2001)["id"] for _ in range(26)]
    req = {"op": "messages", "channelId": channel}
    seen = []
    while True:
        page = await dispatch(root, [channel], req)
        assert len(json.dumps(page).encode()) < 160 * 1024
        assert page["messages"] and all(row["text"].endswith("[已截断]") for row in page["messages"])
        seen = [row["id"] for row in page["messages"]] + seen
        if not page["more"]:
            break
        req["before"] = seen[0]
    assert seen == ids


async def test_read_only_advances_to_the_seen_message(team):
    root, channels, owner, person, channel, _ = team
    one, two = [channels.post(person, channel, str(i)) for i in range(2)]
    for row, expected in ((one, 1), (two, 0), (one, 0)):
        assert await dispatch(root, [channel], {"op": "read", "channelId": channel, "messageId": row["id"]}) == {"ok": True}
        assert next(item for item in channels.list(owner) if item["id"] == channel)["unreadCount"] == expected


_ISSUER = "https://account.vortotech.com"
_SUBJECT = "827463"
_EMAIL = "relay.member@example.test"


async def test_member_is_the_author_and_reads_only_as_the_bound_member(team):
    root, channels, owner, _, private, other = team
    member_id = approve_member(root, _SUBJECT, _EMAIL, [private])
    identity = {"member_id": member_id, "subject": _SUBJECT}
    actor = Principal(MEMBER, member_id, root)
    assert channels.registry.snapshot()["members"][member_id]["groups"] == []
    account = MemberAccounts(root).find_by_external_identity(_ISSUER, _SUBJECT)
    assert account["member"] == member_id
    assert approve_member(root, _SUBJECT, _EMAIL, [private]) == member_id
    grant = [private, other]
    assert await dispatch(root, grant, {"op": "channels"}, **identity) == {
        "channels": [{"id": private, "name": "研发"}]}
    with pytest.raises(ValueError, match="^forbidden$"):
        await dispatch(root, grant, send(other), **identity)
    with pytest.raises(ValueError, match="^forbidden$"):
        await dispatch(root, [other], send(private), **identity)

    note = channels.post(owner, private, "host")
    request = {"op": "messages", "channelId": private}
    assert not (await dispatch(root, grant, request, **identity))["messages"][0]["mine"]
    await dispatch(root, grant, {"op": "read", "channelId": private, "messageId": note["id"]}, **identity)
    assert next(row for row in channels.list(actor) if row["id"] == private)["unreadCount"] == 0
    response = await dispatch(root, grant, send(private), **identity)
    assert response["message"]["mine"]
    assert channels.messages(owner, private)[-1]["author"] == {"id": member_id, "type": "person"}
    channels.set_override(owner, private, {"type": "person", "id": member_id}, [], ["post"])
    with pytest.raises(ValueError, match="^forbidden$"):
        await dispatch(root, grant, {**send(private), "clientId": "after-ban"}, **identity)

    channels.set_person(owner, private, member_id, False)
    assert await dispatch(root, grant, {"op": "channels"}, **identity) == {"channels": []}
    for req in (request, send(private), {"op": "read", "channelId": private, "messageId": note["id"]}):
        with pytest.raises(ValueError, match="^forbidden$"):
            await dispatch(root, grant, req, **identity)


@pytest.mark.parametrize("action", ["remove", "unbind", "replace", "drop_account", "wrong_local_member"])
async def test_member_identity_cannot_fall_back_to_owner(team, action):
    root, channels, owner, existing, private, _ = team
    accounts = MemberAccounts(root)
    member_id = approve_member(root, _SUBJECT, _EMAIL, [private])
    for bad in ({"member_id": member_id}, {"subject": _SUBJECT}, {"member_id": member_id, "subject": "999"},
                {"member_id": existing.id, "subject": _SUBJECT}, {"member_id": None, "subject": None}):
        with pytest.raises(ValueError, match="^forbidden$"):
            await dispatch(root, [private], send(private), **bad)
    subject = _SUBJECT
    if action == "remove":
        channels.registry.remove_member(owner, member_id)
    elif action == "unbind":
        accounts.unbind_external_identity(member_id)
    elif action == "replace":
        subject = "123456"
        with pytest.raises(ValueError):
            accounts.bind_external_identity(member_id, _ISSUER, subject)
        assert accounts.find_by_external_identity(_ISSUER, _SUBJECT)["member"] == member_id
    elif action == "drop_account":
        accounts.drop_account(accounts.account_of(member_id))
    else:
        with pytest.raises(ValueError):
            accounts.bind_member(accounts.account_of(member_id), existing.id)
        member_id = existing.id
    for req in ({"op": "channels"}, send(private), {"op": "messages", "channelId": private}):
        with pytest.raises(ValueError, match="^forbidden$"):
            await dispatch(root, [private], req, member_id=member_id, subject=subject)
    assert not channels.messages(owner, private)


def test_email_match_and_other_subject_cannot_claim_a_local_account(team):
    root, channels, _, existing, private, _ = team
    accounts = MemberAccounts(root)
    local = accounts.create(_EMAIL, "Existing", "Random-test-password-42")
    before = channels.registry.snapshot()["members"]
    with pytest.raises(ValueError, match="^forbidden$"):
        approve_member(root, _SUBJECT, _EMAIL.upper(), [private])
    assert accounts.get(local)["member"] == ""
    accounts.bind_member(local, existing.id)
    accounts.bind_external_identity(existing.id, _ISSUER, "9921")
    with pytest.raises(ValueError, match="^forbidden$"):
        approve_member(root, _SUBJECT, _EMAIL, [private])
    assert channels.registry.snapshot()["members"] == before
    assert accounts.find_by_external_identity(_ISSUER, "9921")["member"] == existing.id
    assert accounts.find_by_external_identity(_ISSUER, _SUBJECT) is None


def test_no_restricted_channels_or_ambient_membership(team):
    root, channels, owner, _, private, other = team
    group = channels.registry.create_group(owner, "内部")
    restricted = channels.create(owner, "仅限内部", "", "private", [group], [])["id"]
    channels.join(owner, other, False)
    before = channels.registry.snapshot()["members"]
    for ids in ([], ["dm_private"], [restricted], [other]):
        with pytest.raises(ValueError, match="^forbidden$"):
            approve_member(root, _SUBJECT, _EMAIL, ids)
        assert channels.registry.snapshot()["members"] == before
        assert not MemberAccounts(root).has_email(_EMAIL)
    member_id = approve_member(root, _SUBJECT, _EMAIL, [restricted, private])
    actor = Principal(MEMBER, member_id, root)
    assert channels.can_read(actor, private)
    assert not channels.can_read(actor, restricted)


@pytest.mark.parametrize("failure", ["limit", "binding"])
def test_failed_approval_rolls_back_only_new_records(team, monkeypatch, failure):
    root, channels, owner, _, private, _ = team
    registry = channels.registry
    invitation, _ = registry.invite(owner, email=_EMAIL)
    before = registry.snapshot()
    if failure == "limit":
        monkeypatch.setattr("src.workflow.members.registry.MAX_MEMBERS", len(before["members"]))
    else:
        def fail(*_args):
            raise OSError("sensitive details")
        monkeypatch.setattr(MemberAccounts, "bind_member", fail)
    with pytest.raises(ValueError, match="^(forbidden|unavailable)$"):
        approve_member(root, _SUBJECT, _EMAIL, [private])
    after = registry.snapshot()
    assert after["members"] == before["members"]
    assert after["invitations"] == before["invitations"] and invitation in after["invitations"]
    assert not MemberAccounts(root).has_email(_EMAIL)


def test_existing_members_keep_original_channels_on_partial_write_failure(team, monkeypatch):
    root, channels, owner, _, private, other = team
    third = channels.create(owner, "another", "", "private", [], [])["id"]
    member_id = approve_member(root, _SUBJECT, _EMAIL, [private])
    actor = Principal(MEMBER, member_id, root)
    original = TeamChannels.set_person
    added = []

    def fail_notification(self, viewer, channel_id, person, joined):
        original(self, viewer, channel_id, person, joined)
        if joined:
            added.append(channel_id)
            if len(added) == 2:
                raise OSError("sensitive diagnostics")

    monkeypatch.setattr(TeamChannels, "set_person", fail_notification)
    with pytest.raises(ValueError, match="^unavailable$"):
        approve_member(root, _SUBJECT, _EMAIL, [private, other, third])
    assert set(added) == {other, third}
    assert channels.can_read(actor, private)
    assert not channels.can_read(actor, other)
    assert not channels.can_read(actor, third)
    assert MemberAccounts(root).find_by_external_identity(_ISSUER, _SUBJECT)["member"] == member_id


async def test_two_devices_from_the_same_account_share_one_local_membership(team):
    root, channels, _, _, private, other = team
    members = await asyncio.gather(*(asyncio.to_thread(
        approve_member, root, _SUBJECT, _EMAIL, [channel]) for channel in [private, other]))
    assert members[0] == members[1]
    actor = Principal(MEMBER, members[0], root)
    assert all(channels.can_read(actor, channel) for channel in [private, other])


def test_relay_only_identity_has_no_local_credentials_even_after_unbinding(team):
    from src.workflow.members.accounts import ReauthenticationRequired, WrongCredentials

    root, _, _, existing, private, _ = team
    member = approve_member(root, _SUBJECT, _EMAIL, [private])
    accounts = MemberAccounts(root)
    key = accounts.account_of(member)
    assert accounts.get(key)["auth_mode"] == "external_only"
    assert accounts.get(key)["external_identity"] is None
    assert "password" not in accounts._load()["accounts"][key]
    assert approve_member(root, _SUBJECT, _EMAIL, [private]) == member
    local = accounts.create("legacy@example.test", "Legacy", "Legacy-password")
    accounts.bind_member(local, existing.id)
    with pytest.raises(ValueError):
        accounts.bind_member(local, member)
    with pytest.raises(WrongCredentials):
        accounts.sign_in(_EMAIL, "Legacy-password")
    # Even stale credential fields must not override auth_mode.
    link, _ = accounts.reset_link(local)
    _, token = accounts.sign_in("legacy@example.test", "Legacy-password")
    with accounts._change() as state:
        state["accounts"][key]["password"] = state["accounts"][local]["password"]
        state["accounts"][key]["reset"] = state["accounts"][local].pop("reset")
        next(iter(state["sessions"].values()))["account"] = key
    assert accounts.session(token) is None
    with pytest.raises(ReauthenticationRequired):
        accounts.change_password(key, token, "changed-password")
    with pytest.raises(LookupError):
        accounts.reset_password(link, "changed-password")
    for unbound in (False, True):
        if unbound:
            assert accounts.unbind_external_identity(member)
            assert accounts.find_by_external_identity(_ISSUER, _SUBJECT) is None
            with pytest.raises(ValueError):
                accounts.bind_external_identity(member, _ISSUER, _SUBJECT)
        for method in (accounts.mint_for_claim, accounts.open_session, accounts.reset_link):
            with pytest.raises(LookupError):
                method(key)
        with pytest.raises(WrongCredentials):
            accounts.sign_in(_EMAIL, "Legacy-password")
        with pytest.raises(ValueError):
            accounts.bind_external_identity(existing.id, _ISSUER, _SUBJECT)
        with pytest.raises(ValueError):
            accounts.create_external_only("another@example.test", "Other", _ISSUER, _SUBJECT)


def test_preexisting_password_member_stays_local_when_accepting_relay(team):
    root, channels, owner, _, private, _ = team
    accounts = MemberAccounts(root)
    account_id = accounts.create(_EMAIL, "Existing", "Legacy-password")
    _, invite = channels.registry.invite(owner)
    member_id = channels.registry.accept_invitation(invite, "Existing", email=_EMAIL, account=account_id)
    accounts.bind_member(account_id, member_id)
    accounts.bind_external_identity(member_id, _ISSUER, _SUBJECT)
    before = accounts._load()["accounts"][account_id]
    assert approve_member(root, _SUBJECT, _EMAIL, [private]) == member_id
    assert accounts._load()["accounts"][account_id] == before
    assert accounts.sign_in(_EMAIL, "Legacy-password")[0] == account_id
    assert accounts.unbind_external_identity(member_id)
    link, _ = accounts.reset_link(account_id)
    assert accounts.reset_password(link, "changed-password") == account_id
    assert accounts.sign_in(_EMAIL, "changed-password")[0] == account_id
