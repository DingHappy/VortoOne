"""Durable per-pairing desktop delivery. Only the authorized local owner can inspect drafts."""

from __future__ import annotations

import asyncio
from contextlib import suppress

from src.gateway.desktop_link import GuestError
from src.gateway.desktop_outbox import OutboxError


class Delivery:
    def __init__(self, guest, store):
        self.guest = guest
        self.store = store
        self.version = 0
        self.items = []
        self.error = False
        self.task = None
        self.inflight = ""
        if guest.record.get("host") and guest.record.get("account") and guest.record.get("key"):
            try:
                self.snapshot()
            except GuestError:
                self.error = True

    @property
    def pending(self):
        return any(not item.get("failed") for item in self.items)

    def call(self, operation, *args):
        try:
            return operation(self.guest.route, self.guest.record, *args)
        except OutboxError as exc:
            if str(exc) == "storage":
                self.error = True
            raise GuestError(str(exc)) from None

    def snapshot(self):
        view = self.call(self.store.snapshot)
        self.items = view["items"]
        self.error = False
        return {**view, "version": self.version}

    def updated(self):
        self.version += 1
        view = self.snapshot()
        self.guest.changed()
        return view

    def remember(self, request, result):
        # Storage failure must not take down reading an authenticated conversation.
        try:
            self.call(self.store.remember, request, result)
        except GuestError:
            self.error = True

    def action(self, action, data):
        view = self.snapshot()
        if action == "outbox":
            return view
        if action == "enqueue":
            req = data.get("request")
            if not isinstance(req, dict) or req.get("op") not in ("send", "dm_send"):
                raise GuestError("invalid")
            channel = req.get("channelId")
            if not any(row["id"] == channel for row in view["channels"]):
                raise GuestError("forbidden")
            if req["op"] == "dm_send" and (
                not self.guest.dm
                or not any(
                    row["id"] == req.get("memberId") and not row.get("mine")
                    for row in view["members"].get(channel, [])
                )
            ):
                raise GuestError("forbidden")
            self.call(self.store.enqueue, req)
        else:
            client_id = data.get("clientId")
            if not client_id or client_id == self.inflight:
                raise GuestError("sending")
            if not any(row["clientId"] == client_id for row in self.items):
                raise GuestError("invalid")
            if action == "discard":
                self.call(self.store.remove, client_id)
            elif action == "resend":
                self.call(self.store.fail, client_id, False)
            else:
                raise GuestError("invalid")
        view = self.updated()
        self.start()
        return view

    def start(self):
        if not self.pending or self.guest.state not in ("direct", "relay") or not self.guest.link:
            return
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.drain(self.guest.link))

    async def stop(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    async def drain(self, link):
        guest = self.guest
        while guest.link is link and guest.state in ("direct", "relay") and self.pending:
            item = next(row for row in self.items if not row.get("failed"))
            self.inflight = item["clientId"]
            request = {
                key: item[key]
                for key in ("op", "channelId", "memberId", "clientId", "text")
                if key in item
            }
            if guest.receipts:
                request["receipts"] = "1"
            try:
                try:
                    result = await guest.request(request)
                    msg = result.get("message") if isinstance(result, dict) else None
                    if (
                        not isinstance(msg, dict)
                        or msg.get("mine") is not True
                        or not isinstance(msg.get("id"), str)
                        or not 0 < len(msg["id"]) <= 128
                        or not msg["id"].isprintable()
                        or not msg["id"].strip()
                        or msg.get("text") != request["text"]
                        or msg.get("clientId", None if guest.receipts else self.inflight)
                        != self.inflight
                    ):
                        raise GuestError("unavailable")
                except GuestError as exc:
                    if str(exc) not in ("invalid", "forbidden", "unavailable"):
                        return  # Keep the entry for the next authenticated connection.
                    # Permission changes and definitive application rejections need review.
                    self.call(self.store.fail, self.inflight)
                else:
                    self.call(self.store.remove, self.inflight)
                self.updated()
            except GuestError:
                # Even if a checkpoint failed after commit, replay uses the same client ID.
                self.error = True
                guest.changed()
                return
            except (TimeoutError, ConnectionError, OSError):
                link.stop()
                return
            except Exception:
                # A transport exception can include private frame contents. Retry on a new link.
                link.stop()
                return
            finally:
                self.inflight = ""
            await asyncio.sleep(0)
        if guest.manager.active != guest.route and not self.pending and guest.link is link:
            link.stop()
