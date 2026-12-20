"""Explicit receipt reports from the same-origin, local owner desktop API."""
from __future__ import annotations

import asyncio

from src.agents.principal import OWNER, Principal
from src.gateway.desktop_link import GuestError
from src.utils.ids import workspace_owner_id
from src.workflow.members.channel_events import ChannelWatch
from src.workflow.members.channel_history import OWNER_KEY
from src.workflow.members.channels import TeamChannels, is_team_channel
from src.workflow.members.direct_messages import DirectMessages, is_person_dm
from src.workflow.members.registry import Missing, Refused

_WAIT_SECONDS = 22


def _ids(data, field):
    values = data.get(field, [])
    if (not isinstance(values, list) or len(values) > 50
            or any(not isinstance(key, str) or len(key) > 128 for key in values)):
        raise GuestError("invalid")
    return frozenset(values)


def _exchange(owner, channel, mine, delivered=frozenset(), read=frozenset()):
    # Authorization and both database operations share the registry lock.
    def apply(history, peer=None):
        history.confirm_ids(channel, OWNER_KEY, delivered, read, peer=peer)
        return history.receipt_counts(channel, OWNER_KEY, mine, peer=peer)

    try:
        if is_team_channel(channel):
            channels = TeamChannels(owner.home, owner.id)
            with channels.registry._locked_state() as state:
                channels._find(state, owner, channel, archived=False, joined=True)
                return apply(channels.history)
        service = DirectMessages(owner.home, {"userId": owner.id})
        # Do not resolve or create a new conversation from a caller-provided member.
        with service._access(owner, channel) as (_, _, viewer, pair):
            if viewer != OWNER_KEY:
                raise Refused()
            return apply(service.history, service._peer(pair, viewer))
    except (Missing, Refused):
        raise GuestError("forbidden") from None
    except Exception:
        raise GuestError("unavailable") from None


async def host_receipts(root, data):
    """Observe only the current owner's sent IDs. Unrelated wakeups do not complete a poll."""
    if (not isinstance(data, dict) or data.get("action") != "host-receipts"
            or set(data) - {"action", "channelId", "delivered", "read", "mine", "wait", "prior"}
            or type(data.get("wait", False)) is not bool):
        raise GuestError("invalid")
    channel = data.get("channelId")
    if not isinstance(channel, str) or not (is_team_channel(channel) or is_person_dm(channel)):
        raise GuestError("forbidden")
    mine, delivered, read = (_ids(data, key) for key in ("mine", "delivered", "read"))
    prior = data.get("prior")
    if "prior" in data:
        if not data.get("wait") or not isinstance(prior, dict) or not mine.issuperset(prior):
            raise GuestError("invalid")
        for row in prior.values():
            if (not isinstance(row, dict) or set(row) != {"delivered", "read"}
                    or any(type(n) is not int for n in row.values())
                    or not 0 <= row["read"] <= row["delivered"]):
                raise GuestError("invalid")
    owner = Principal(OWNER, workspace_owner_id(root), root)
    if not data.get("wait"):
        return {"receipts": await asyncio.to_thread(_exchange, owner, channel, mine, delivered, read)}

    watch = ChannelWatch(root, owner.id, channel)
    watch.receipts = True
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _WAIT_SECONDS
        baseline = await asyncio.to_thread(_exchange, owner, channel, mine, delivered, read)
        # Close the race between the previous response and subscribing to this watch.
        if prior is not None and baseline != prior:
            return {"receipts": baseline}
        while True:
            try:
                await asyncio.wait_for(watch.wait(), max(0.0, deadline - loop.time()))
            except asyncio.TimeoutError:
                return {"receipts": await asyncio.to_thread(_exchange, owner, channel, mine)}
            current = await asyncio.to_thread(_exchange, owner, channel, mine)
            if current != baseline or loop.time() >= deadline:
                return {"receipts": current}
    finally:
        watch.close()
