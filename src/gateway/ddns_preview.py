"""Desktop preview of a DNS lease. No public zone, workspace proxy or global DNS changes."""

from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path

from src.gateway.ddns_probe import probe
from src.gateway.ddns_registry import Registry
from src.gateway.desktop_link import GuestError
from src.utils.state_dir import state_dir
from src.workflow.home_identity import ensure_home_identity

_busy: set[Path] = set()
_EMPTY = {"hostname": None, "address": None, "revision": 0, "checked": False}


async def preview_action(root: str, body: dict) -> dict:
    """Run only after the native owner's loopback and same-origin checks."""
    version = os.getenv("VORTOONE_BUNDLED_DESKTOP_VERSION", "")
    if os.getenv("VORTOONE_BUNDLED_DESKTOP") != "1" or not re.fullmatch(
        r"\d+\.\d+\.\d+-preview\.\d+", version
    ):
        raise GuestError("unavailable")
    op = body.get("operation")
    if op not in ("status", "allocate", "check", "change", "release"):
        raise GuestError("invalid")
    fields = {"action", "operation"}
    if op in ("check", "change", "release"):
        fields.add("hostname")
    if set(body) != fields:
        raise GuestError("invalid")

    # No write on merely opening Settings. Allocations are distinct from live server config.
    path = state_dir(root) / "ddns-preview" / "leases.sqlite3"
    if path in _busy:
        raise GuestError("busy")
    if op == "status" and not path.exists():
        return dict(_EMPTY)
    _busy.add(path)
    try:
        identity = await asyncio.to_thread(ensure_home_identity, root)
        owner = identity["home_instance_id"]
        registry = Registry(path)
        lookup = registry.allocate if op == "allocate" else registry.hostname
        hostname = await asyncio.to_thread(lookup, owner)
        if "hostname" in fields and (not hostname or body["hostname"] != hostname):
            raise GuestError("stale")
        if op == "release":
            await asyncio.to_thread(registry.release, owner)
            return dict(_EMPTY)
        if hostname is None:
            return dict(_EMPTY)

        current = await asyncio.to_thread(registry.resolve, hostname, now=int(time.time()))
        if op == "status":
            address, revision = current or (None, 0)
            return {
                "hostname": hostname,
                "address": address,
                "revision": revision,
                "checked": False,
            }

        async def verify(target: str) -> int:
            revision = await asyncio.to_thread(
                registry.update, owner, hostname, target, now=int(time.time())
            )
            await probe(registry, hostname, target)
            return revision

        address = current[0] if current else "127.0.0.1"
        revision = await verify(address)
        if op == "change":
            # Re-resolve the very same name after moving the simulated host. If IPv6 is
            # unavailable, leave the last verified address in place and report failure.
            target = "::1" if address == "127.0.0.1" else "127.0.0.1"
            try:
                revision = await verify(target)
            except (ValueError, OSError, asyncio.CancelledError):
                await asyncio.to_thread(
                    registry.update, owner, hostname, address, now=int(time.time())
                )
                raise
            address = target
        return {"hostname": hostname, "address": address, "revision": revision, "checked": True}
    except (OSError, ValueError, KeyError) as error:
        raise GuestError("probe_failed" if str(error) == "probe_failed" else "storage") from None
    finally:
        _busy.discard(path)
