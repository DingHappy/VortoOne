"""Bind review hints to visible requests and the precise version being reviewed."""
from __future__ import annotations

from hashlib import sha256

from src.workflow.board.channel_tasks import _current_receipt, channel_delivery_id, task_origin
from src.workflow.board.reference_targets import unconfirmed_target
from src.workflow.members.channel_request import message_request, resume_request, review_retry
from src.workflow.members.registry import Missing


def previous_locations(ledger, where, project, branch, head):
    """Require the exact pinned predecessor, also for an unquoted same-topic continuation."""
    from src.workflow.board.channel_deliveries import channel_review_id
    from src.workflow.members.delivery_cards import DeliveryCards
    from src.workflow.members.registry import MemberRegistry

    if not branch or not head:
        return {}
    card = DeliveryCards(MemberRegistry(ledger.repo_root).directory).latest(
        where["id"], where["thread"], project=project, card_id=where.get("deliveryId"))
    if not card or card["head"] != head or card["branch"] != branch:
        return {}
    delivery_id = card["id"]
    task = ledger.load(channel_review_id(delivery_id))
    origin = task_origin(task)
    if (not task or channel_delivery_id(task) != delivery_id or task.collaboration.get("review") != "pending"
            or any(origin.get(key) != where.get(key) for key in ("id", "thread"))):
        return {}
    links = {}
    for row in _current_receipt(task).get("requirements", []):
        ref = row.get("evidence")
        if (ref and ref.get("file") in card["files"] and type(ref.get("line")) is int
                and isinstance(ref.get("digest"), str)):
            links[row["messageId"]] = ref
    return links


def _digest(body):
    return sha256(body.encode()).hexdigest()


def _repeated_requests(source, prior, history, db, card):
    """A numbered, editable reply may point back to earlier requests by exact text only."""
    if not source["reply_to"]:
        return {}
    lines = review_retry(source["body"])
    if not lines:
        return {}
    requests = {}
    for row in prior:
        try:
            item = history.find(db, card["channel"], row["messageId"])
        except Missing:
            continue
        if _digest(item["body"]) == row["digest"]:
            requests.setdefault(message_request(item["body"]), []).append(row["messageId"])
    matched = {}
    for i, text in enumerate(lines, 1):
        ids = requests.get(text, [])
        if len(ids) != 1 or ids[0] in matched:
            return {}
        matched[ids[0]] = str(i)
    return matched


def recovery_requests(history, db, original, source, agent, staff):
    """Follow only the owner's recovery replies through authenticated execution receipts.

    A second failed attempt may already contain an important correction. Keep those
    instructions in order for both dispatch and review. Never copy the agent's text.
    """
    from src.workflow.board.store import WorkChanged
    from src.workflow.staff.service import channel_mention_task_id

    channel = original["channel"]
    thread = original["thread"] or original["id"]
    row = source
    requests = []
    while row["id"] != original["id"]:
        if (row["author"] != original["author"] or row["thread"] != thread or row["channel"] != channel
                or len(requests) >= 12):
            raise WorkChanged("无法完整核对之前的补充，请回原话题确认最新要求")
        requests.append(row)
        if not resume_request(row["body"]):
            break
        receipt = history.find(db, channel, row["reply_to"])
        previous = history.find(db, channel, receipt["reply_to"])
        task = channel_mention_task_id(channel, previous["id"], staff)
        if (history.author(receipt["author"]) != {"type": "agent", "id": agent} or receipt["thread"] != thread
                or not (receipt["client"] or "").startswith(task + ":")
                or not previous["sequence"] < receipt["sequence"] < row["sequence"]):
            raise WorkChanged("补充要求的来源已变化，请查看最新进展")
        row = previous
    return [original, *reversed(requests)]


def requirements(conn, issue_id, card, original, source, history, db, prior, locations, reply_delivery):
    """Store source pointers, never a second copy of requests, code or worker prose."""
    previous = _current_receipt(prior).get("requirements", []) if prior else []
    rows = {row["messageId"]: {k: row[k] for k in ("messageId", "digest", "kind")} for row in previous}
    root = original["id"]
    rows.setdefault(root, {"messageId": root, "kind": "original", "digest": _digest(original["body"])})
    if resume_request(source["body"]):
        for row in recovery_requests(history, db, original, source, card["agent"], card["staff"]):
            rows.setdefault(row["id"], {"messageId": row["id"], "kind": "followup", "digest": _digest(row["body"])})
    indices = {}
    # A continuation is triggered by its last addition. Preserve all earlier inputs too,
    # including pre-upgrade additions that have no recorded location.
    for addition in conn.execute(
        "SELECT message_id, digest, next_task FROM channel_additions WHERE issue_id = ? AND withdrawn = 0 "
        "AND (applied_revision IS NOT NULL OR next_task = ?) ORDER BY sequence", (issue_id, card["task"])
    ):
        mid = addition["message_id"]
        rows[mid] = {"messageId": mid, "kind": "addition", "digest": addition["digest"]}
        if addition["next_task"] == card["task"]:
            indices[mid] = str(len(indices) + 1)
    if indices:
        indices[root] = "0"
    else:
        # Do not merge free-form follow-ups by similarity or recency.
        matched = {}
        if previous and reply_delivery == channel_delivery_id(prior):
            matched = _repeated_requests(source, previous, history, db, card)
        if matched:
            indices = matched
        else:
            mid = source["id"]
            rows.setdefault(mid, {"messageId": mid, "kind": "followup", "digest": _digest(source["body"])})
            indices[mid] = "0"
    current, retained = locations.get("current", {}), locations.get("retained", {})
    for mid, row in rows.items():
        link = current.get(indices.get(mid)) or retained.get(mid)
        if link and link["file"] in card["files"]:
            row["evidence"] = link
    return list(rows.values())


def review_items(history, task):
    """Resolve only intact messages from the original channel and topic at read time."""
    where = task_origin(task)
    receipt = _current_receipt(task)
    records = receipt.get("requirements", [])
    if not records:
        return None
    reply = receipt.get("deliveryMessageId")
    sources = history.work_sources(where["id"], [reply, *(row["messageId"] for row in records)])
    items = []
    for record in records:
        row = sources.get(record["messageId"])
        if (row is None or (row["thread"] or row["id"]) != where["thread"]
                or _digest(row["body"]) != record["digest"]):
            continue
        item = {"messageId": row["id"], "request": message_request(row["body"]), "kind": record["kind"]}
        if evidence := record.get("evidence"):
            item["evidence"] = {"file": evidence["file"], "line": evidence["line"]}
            if unconfirmed_target(item["request"], evidence):
                item["concern"] = "unconfirmed"
        items.append(item)
    result = {"revision": receipt["channelRevision"], "items": items}
    if reply in sources and sources[reply]["thread"] == where["thread"]:
        result["deliveryMessageId"] = reply
    if len(records) != len(items):
        result["unavailableCount"] = len(records) - len(items)
    return result
