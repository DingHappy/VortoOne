"""Map an accepted, host-approved relay invitation to an ordinary local member."""
from __future__ import annotations

import re
import threading
from contextlib import ExitStack, contextmanager, suppress

from src.agents.principal import MEMBER, Principal
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.registry import MemberRegistry, Missing, Refused, is_member_id, login_name

_ISSUER = "https://account.vortotech.com"
_APPROVAL_LOCK = threading.Lock()


def _subject(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,64}", value):
        raise Refused()
    return value


@contextmanager
def verified_member(root, member_id, subject):
    """Hold the account binding stable while TeamChannels checks current permissions and acts."""
    if not is_member_id(member_id):
        raise Refused()
    accounts = MemberAccounts(root)
    with accounts._lock_state():
        account = accounts.find_by_external_identity(_ISSUER, _subject(subject))
        if not account or account["member"] != member_id:
            raise Refused()
        member = MemberRegistry(root).snapshot()["members"].get(member_id)
        if not member or member.get("account") != account["id"]:
            raise Refused()
        if accounts._load()["accounts"][account["id"]].get("deletion"):
            raise Refused()
        yield Principal(MEMBER, member_id, root)


def _new_member(channels, owner, accounts, subject, address, rollback):
    registry = channels.registry
    if accounts.account_with_email(address) is not None:
        raise Refused()  # An email match never authenticates a local account, even an unbound one.
    if any(row.get("email") == address for row in registry.snapshot()["members"].values()):
        raise Refused()
    # This one-use token never leaves this call. Do not replace a pending email invitation or inherit its roles.
    invitation, token = registry.invite(owner, groups=())
    name = address.split("@", 1)[0][:64]
    try:
        account_id = accounts.create_external_only(address, name, _ISSUER, subject)
        rollback.callback(accounts.drop_account, account_id)
        member_id = registry.accept_invitation(token, name, email=address, account=account_id)
    except Exception:
        with suppress(Missing):
            registry.revoke_invitation(owner, invitation)
        raise
    rollback.callback(registry.remove_member, owner, member_id)
    accounts.bind_member(account_id, member_id)
    return member_id


def _undo_join(channels, owner, actor, channel_id):
    if channels.can_read(actor, channel_id):
        channels.set_person(owner, channel_id, actor.id, False)


def approve(channels, owner, subject, email, selected, *, save_device=None):
    """Called only after the account accepted its invite and the local owner verified the device."""
    if not selected:
        raise Refused()
    root = channels.registry.root
    address = login_name(email)
    accounts = MemberAccounts(root)
    with _APPROVAL_LOCK, ExitStack() as rollback:
        binding = accounts.find_by_external_identity(_ISSUER, _subject(subject))
        if binding:
            if accounts.account_with_email(address) not in (None, binding["id"]):
                raise Refused()
            member_id = binding["member"]
        else:
            member_id = _new_member(channels, owner, accounts, subject, address, rollback)
        with verified_member(root, member_id, subject) as actor:
            joined = False
            for channel_id in selected:
                if not channels.can_read(owner, channel_id):
                    continue
                if not channels.can_read(actor, channel_id):
                    if binding:
                        # set_person may fail notifying the inbox after persisting membership.
                        rollback.callback(_undo_join, channels, owner, actor, channel_id)
                    try:
                        channels.set_person(owner, channel_id, member_id, True)
                    except (Refused, Missing):
                        continue  # A department's group requirement still applies.
                if channels.can_read(actor, channel_id):
                    joined = True
            if not joined:
                raise Refused()
        # Preserve compensation until the device grant also reached durable storage.
        if save_device is not None:
            save_device(member_id)
        rollback.pop_all()
        return member_id
