"""Desktop 收件箱：所有者的读通知台账与成员申请，成员的读他自己的收件箱（ADR-032）。

两边返回同一种条目形状，筛选、计数、已读/完成/推迟的规则共用；数据来源各自独立，
成员这一路只碰 ``workflow/members/member_inbox`` 里属于他本人的那一份。"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from src.scheduling.notices import MAX_NOTICES, load_notices
from src.utils.home_maintenance import home_maintenance
from src.utils.state_dir import ensure_state_gitignore, state_dir
from src.web import app_channels
from src.web.app_views import (_id, _iso, dm_channel_id, main_agent_id, member_agent_id, owner_connection,
                               staff_dm_channel_id)
from src.workflow.members.registry import Damaged, MAX_CHANNEL_AGENT_ASKS, MAX_MEMBERS, MemberRegistry

NoticeFilter = Literal["all", "mentions", "waiting", "unread", "reactions", "done"]
_FILE = "logs/notice-inbox.json"
_STATUS_FIELDS = ("readAt", "doneAt", "snoozedUntil")
_LOCK = threading.Lock()


class NoticeMissing(LookupError):
    pass


class InboxUnavailable(RuntimeError):
    pass


def _format_date(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def snooze_time(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if when.tzinfo is not None:
            return _format_date(when)
    except (OverflowError, ValueError):
        pass
    raise ValueError("稍后提醒时间须为带时区的 ISO 8601 时间")


def _read_status(path):
    if path.is_symlink():
        raise InboxUnavailable("通知状态记录路径无效")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (UnicodeError, ValueError) as error:
        raise InboxUnavailable("通知状态记录损坏") from error
    if not isinstance(data, dict) or len(data) > MAX_NOTICES + MAX_MEMBERS + MAX_CHANNEL_AGENT_ASKS:
        raise InboxUnavailable("通知状态记录无效")
    for row in data.values():
        if not isinstance(row, dict) or row.keys() != set(_STATUS_FIELDS):
            raise InboxUnavailable("通知状态记录无效")
        try:
            if any(value is not None and (not isinstance(value, str) or snooze_time(value) != value)
                   for value in row.values()):
                raise ValueError
        except ValueError as error:
            raise InboxUnavailable("通知状态记录无效") from error
    return data


def _admin_ask(notice_id, member_id, created, reason, source):
    stamp = _iso(created)
    return {"id": notice_id, "kind": "admin_ask", "waiting": False,
            "actors": [{"type": "person", "id": member_id}], "count": 1,
            "source": source, "latest": {"reason": reason}, "readAt": None, "doneAt": None,
            "snoozedUntil": None, "createdAt": stamp, "updatedAt": stamp}


def _admin_asks(root):
    try:
        creation = MemberRegistry(root).agent_creation_requests()
        channel = app_channels.channels(root).agent_requests()
    except Damaged as error:
        raise InboxUnavailable("角色申请不可用") from error
    for member_id, created in creation.items():
        yield _admin_ask(_id("admin-ask", member_id, created), member_id, created, "create_agents", {})
    if channel:
        agents = app_channels.channel_agents(root)
        for key, ask, label in channel:
            agent = agents.get(ask["staff"])
            if agent is not None and agent["joinable"]:
                yield _admin_ask(_id("admin-ask-channel", key), ask["by"], ask["created"], "channel_agent",
                                 {"channelId": ask["channel"], "agentId": agent["id"], "label": label})


def _snapshot(root):
    path = state_dir(root) / _FILE
    status = _read_status(path)
    agent = main_agent_id(root)
    can_mark = owner_connection()
    from src.web import app_notice_feedback
    try:
        feedback = app_notice_feedback.read(root)
    except app_notice_feedback.FeedbackUnavailable:
        feedback = {}                         # 反馈读不出来不挡收件箱；按钮照常可以重新标
    items = {}
    default_reads = {}
    for row in load_notices(root, MAX_NOTICES, strict=True):
        text, stamp = str(row.get("text") or ""), _iso(row.get("ts"))
        if not text:
            continue
        recorded_id = row.get("id")
        if isinstance(recorded_id, str) and len(recorded_id) == 32 and all(c in "0123456789abcdef" for c in recorded_id):
            notice_id, default_read = _id("notice", recorded_id), None
        else:
            key = hashlib.sha256(f"{row.get('ts')}\0{row.get('source')}\0{text}".encode("utf-8", "surrogatepass"))
            notice_id, default_read = _id("notice", key.hexdigest()), stamp
        # An identical legacy entry has the same existing wire identifier.
        if notice_id not in items:
            item = {"id": notice_id, "kind": "agent_reply", "waiting": False,
                    "actors": [{"type": "agent", "id": agent}], "count": 1,
                    "source": {"channelId": dm_channel_id(agent)}, "latest": {"text": text},
                    "readAt": default_read, "doneAt": None, "snoozedUntil": None, "createdAt": stamp,
                    "updatedAt": stamp,
                    # 提醒反馈（ADR-032 6.6）：只对台账里的通知给，和决策模型的影子记录对照
                    "feedbackable": can_mark, "feedback": (feedback.get(notice_id) or {}).get("value")}
            item.update(status.get(notice_id, {}))
            if not can_mark and item["readAt"] is None:
                # Without an owner token the history is readable, but inbox actions are unavailable.
                item["readAt"] = stamp
            items[notice_id] = item
            default_reads[notice_id] = default_read
    if can_mark:
        for item in _admin_asks(root):
            notice_id = item["id"]
            item.update(status.get(notice_id, {}))
            items[notice_id] = item
            default_reads[notice_id] = None
    ordered = dict(sorted(items.items(), key=lambda entry: entry[1]["createdAt"], reverse=True))
    return path, ordered, status, default_reads


def _visible(item, now: str) -> bool:
    return item["doneAt"] is None and (item["snoozedUntil"] is None or item["snoozedUntil"] <= now)


def _select(items, filter_name: NoticeFilter, now: datetime):
    stamp = _format_date(now)
    if filter_name == "done":
        oldest = _format_date(now - timedelta(days=30))
        return sorted((item for item in items if (item["doneAt"] or "") >= oldest),
                      key=lambda item: item["doneAt"], reverse=True)
    if filter_name == "waiting":
        return [item for item in items if item["waiting"] and _visible(item, stamp)]
    if filter_name == "mentions":
        return [item for item in items if item["kind"] in ("mention", "dm") and _visible(item, stamp)]
    if filter_name not in {"all", "unread"}:
        # 「回应」还没有按人的结构化记录，不按文字猜
        return []
    return [item for item in items if _visible(item, stamp)
            and (filter_name == "all" or item["readAt"] is None)]


def _counts(items, now: datetime):
    items = list(items)
    return {"all": len(_select(items, "all", now)), "unread": len(_select(items, "unread", now)),
            "mentions": len(_select(items, "mentions", now)), "waiting": len(_select(items, "waiting", now)),
            "reactions": 0}


def _waiting_item(approval):
    """一条此刻等这个人决定的审批（``app_waiting`` 现算）。它没有已读、完成、推迟这些状态：
    批完或过期就从清单里消失。记成已读，免得「未读」和「等你处理」把同一件事算两遍。"""
    stamp = approval["createdAt"]
    latest = {"title": approval["title"], "expiresAt": approval["expiresAt"]}
    source = {"approvalId": approval["id"], "channelId": approval["channelId"]}
    return {"id": _id("waiting-approval", approval["id"]), "kind": "approval", "waiting": True,
            "actors": [{"type": "agent", "id": approval["agentId"]}], "count": 1, "source": source,
            "latest": latest, "readAt": stamp, "doneAt": None, "snoozedUntil": None,
            "createdAt": stamp, "updatedAt": stamp}


def _with_waiting(items, waiting, mentions=(), work=()):
    """等你处理的排在前面，其余按时间新的在前（与界面的排序一致）。「@我」（``app_mentions``）也并进来。"""
    from src.web.app_mentions import public
    merged = {**{item["id"]: item for item in map(_waiting_item, waiting or ())},
              **{item["id"]: public(item) for item in mentions or ()},
              **{item["id"]: item for item in work}, **items}
    ordered = sorted(merged.items(), key=lambda entry: entry[1]["createdAt"], reverse=True)
    def priority(entry):
        item = entry[1]
        request = item.get("request") or {}
        if item["waiting"]:
            return 0 if item["kind"] in {"approval", "mission_decision"} or request.get("kind") == "decision" else 1
        return 2 if request.get("state") == "answered" else 3

    return dict(sorted(ordered, key=priority))


def _member_item(root, member_id, row):
    from src.workflow.members.member_inbox import OWN_ASSISTANT
    if row["agent"] == OWN_ASSISTANT:          # 他自己的私人助理发的（早晚报）：点开回到和它的私聊
        from src.web import app_member_assistant
        agent = app_member_assistant.agent_id(root, member_id)
        source = {"channelId": app_member_assistant.channel_id(root, member_id)}
    else:
        agent = member_agent_id(root, row["agent"])
        # 从频道里派出的不带频道链接：离开频道后点进去也读不到，不在收件箱里留入口
        source = {} if row["inChannel"] else {"channelId": staff_dm_channel_id(agent, row["codexSession"])}
    return {"id": _id("member-notice", member_id, row["id"]), "kind": "agent_reply", "waiting": False,
            "actors": [{"type": "agent", "id": agent}], "count": 1, "source": source,
            "latest": {"text": row["text"]}, "readAt": row["readAt"], "doneAt": row["doneAt"],
            "snoozedUntil": row["snoozedUntil"], "createdAt": row["ts"], "updatedAt": row["ts"]}


def _member_rows(root, member_id):
    from src.workflow.members import member_inbox
    try:
        return member_inbox.rows(root, member_id)
    except member_inbox.InboxDamaged as error:
        raise InboxUnavailable("收件箱不可用") from error


def _items(root, member_id):
    if member_id is None:
        return _snapshot(root)[1]
    items = (_member_item(root, member_id, row) for row in _member_rows(root, member_id))
    return dict(sorted(((item["id"], item) for item in items), key=lambda entry: entry[1]["createdAt"],
                       reverse=True))


def current_sources(root: str, actor):
    """首页、实时计数和私人助理使用同一份可见提及、工作卡和待审建议。先读，再锁定收件箱。"""
    from src.web import app_mentions, app_proposals, app_work_inbox
    return (app_mentions.items(root, actor),
            app_work_inbox.items(root, actor) + app_proposals.waiting_items(root, actor))


def page(root: str, filter_name: NoticeFilter, cursor: int, limit: int | None, *, member_id: str | None = None,
         waiting=(), mentions=(), work=()):
    items = _with_waiting(_items(root, member_id), waiting, mentions, work)
    now = datetime.now(timezone.utc)
    shown = _select(items.values(), filter_name, now)
    end = len(shown) if limit is None else cursor + limit
    return {"items": shown[cursor:end], "counts": _counts(items.values(), now),
            "nextCursor": str(end) if end < len(shown) else None}


def count(root: str, *, member_id: str | None = None, waiting=(), mentions=(), work=()):
    items = _with_waiting(_items(root, member_id), waiting, mentions, work)
    counts = _counts(items.values(), datetime.now(timezone.utc))
    return {key: counts[key] for key in ("unread", "waiting")}


def _write(root, path, values):
    ensure_state_gitignore(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".notice-inbox-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(values, output, ensure_ascii=False)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _member_change(root, member_id, apply):
    from src.workflow.members import member_inbox

    def run(rows):
        items = {}
        for row in rows:
            item = _member_item(root, member_id, row)
            items[item["id"]] = (item, row)
        ordered = dict(sorted(((key, pair[0]) for key, pair in items.items()),
                              key=lambda entry: entry[1]["createdAt"], reverse=True))
        result = apply(ordered, datetime.now(timezone.utc))
        for item, row in items.values():
            row.update({field: item[field] for field in _STATUS_FIELDS})
        return result

    with home_maintenance(root):
        try:
            return member_inbox.change(root, member_id, run)
        except member_inbox.InboxDamaged as error:
            raise InboxUnavailable("收件箱不可用") from error


def _change(root, apply, member_id=None):
    if member_id is not None:
        return _member_change(root, member_id, apply)
    with _LOCK, home_maintenance(root):
        path, items, previous, default_reads = _snapshot(root)
        now = datetime.now(timezone.utc)
        result = apply(items, now)
        changed = {key: {field: item[field] for field in _STATUS_FIELDS} for key, item in items.items()
                   if (item["readAt"], item["doneAt"], item["snoozedUntil"]) != (default_reads[key], None, None)}
        if changed != previous:
            _write(root, path, changed)
        return result


def _read(item, read: bool, now: str):
    item["readAt"] = (item["readAt"] or now) if read else None


def _done(item, done: bool, now: str):
    item["doneAt"] = (item["doneAt"] or now) if done else None
    if done:
        _read(item, True, now)


def _apply(item, field, value, now: str):
    if field == "read":
        _read(item, bool(value), now)
    elif field == "done":
        _done(item, bool(value), now)
    else:
        item["snoozedUntil"] = value


def set_status(root: str, notice_id: str, field: Literal["read", "done", "snooze"], value: bool | str | None, *,
               member_id: str | None = None, waiting=(), mentions=(), work=(), save_mentions=None):
    projected = next((item for item in work if item["id"] == notice_id), None)
    if projected is not None:
        if field == "read":
            return projected
        raise ValueError("请在原工作中处理这项待办")
    pending = {item["id"]: item for item in map(_waiting_item, waiting or ())}
    if notice_id in pending:
        if field == "read":
            return pending[notice_id]          # 等你处理的事一直算已读，标不标都一样
        raise ValueError("等你处理的事要在审批里批准或拒绝，不能标记完成或推迟")
    mentioned = next((dict(item) for item in mentions or () if item["id"] == notice_id), None)
    if mentioned is not None and save_mentions is not None:
        from src.web.app_mentions import public
        if field == "done" and mentioned["waiting"]:
            raise ValueError("请通过请求操作结束待处理事项")
        _apply(mentioned, field, value, _format_date(datetime.now(timezone.utc)))
        saved = save_mentions([mentioned], field).get(notice_id)
        if saved is None:
            raise NoticeMissing("没有这条通知")
        return public(saved)

    def apply(items, now):
        item = items.get(notice_id)
        if item is None:
            raise NoticeMissing("没有这条通知")
        if field == "read":
            _read(item, bool(value), _format_date(now))
        elif field == "done":
            _done(item, bool(value), _format_date(now))
        else:
            item["snoozedUntil"] = value
        return item
    return _change(root, apply, member_id)


def clear(root: str, filter_name: NoticeFilter, *, done: bool, member_id: str | None = None,
          mentions=(), save_mentions=None):
    def apply(items, now):
        stamp = _format_date(now)
        changed = []
        for item in _select(items.values(), filter_name, now):
            if done and not item["waiting"] and item["doneAt"] is None:
                _done(item, True, stamp)
            elif not done and item["readAt"] is None:
                _read(item, True, stamp)
            else:
                continue
            changed.append(item["id"])
        return {"ids": changed}
    result = _change(root, apply, member_id)
    if mentions and save_mentions is not None:
        # 「@我」不在上面那份状态里：按同一筛选另行标记，各存各的
        now = datetime.now(timezone.utc)
        stamp, touched = _format_date(now), []
        for item in _select([dict(row) for row in mentions], filter_name, now):
            if done and not item["waiting"] and item["doneAt"] is None:
                _done(item, True, stamp)
            elif not done and item["readAt"] is None:
                _read(item, True, stamp)
            else:
                continue
            touched.append(item)
        if touched:
            saved = save_mentions(touched, "done" if done else "read")
            result = {"ids": result["ids"] + list(saved)}
    return result


def give_feedback(root: str, notice_id: str, value):
    """所有者对台账里一条通知的提醒反馈。不是台账里的（等你处理、@我、成员的）返回 NoticeMissing。"""
    from src.web import app_notice_feedback
    _, items, _, _ = _snapshot(root)
    item = items.get(notice_id)
    if item is None or not item.get("feedbackable"):
        raise NoticeMissing("这条通知不能给提醒反馈")
    item["feedback"] = app_notice_feedback.record(root, notice_id, value, item["latest"]["text"])
    return item


_URGENT_STATUSES = ("blocked", "failed", "interrupted")


def _member_row_push(row):
    """成员收件箱里的一条该怎么推：(类别, 是否必须提醒, 推送正文)。正文只用代码拼好的那句（ADR-033 第 7 条）。"""
    from src.workflow.members.member_inbox import OWN_ASSISTANT
    if row["agent"] == OWN_ASSISTANT:
        first = str(row["text"]).split("\n", 1)[0]
        label = next((name for name in ("早报", "晚报") if name in first), "一份汇报")
        return "briefs", False, f"你的私人助理发来了{label}"
    key = str(row.get("key") or "")
    urgent = key.startswith("quota:") or ":approval:" in key or key.rsplit(":", 1)[-1] in _URGENT_STATUSES
    return "replies", urgent, str(row["text"])


def push_candidates(root, member_id, *, waiting=(), mentions=(), work=(), now=None):
    """Read mobile candidates from the same filtered mention projection as the inbox."""
    stamp = _format_date(now or datetime.now(timezone.utc))
    out = []
    for approval in waiting or ():
        out.append({"id": _id("waiting-approval", approval["id"]), "category": "waiting", "urgent": True,
                    "text": "有一件事在等你批准，打开 VortoOne 查看"})
    for item in work:
        label = {"mission_decision": "待决定", "mission_delivery": "待验收", "work_review": "待复核"}.get(item["kind"])
        if item["kind"] == "mission_blocked" and item["source"].get("ciRunId"):
            label = "的构建需要查看"
        if label:
            source = item["source"]
            out.append({"id": item["id"], "category": "replies", "urgent": False,
                        "priority": True, "text": f"有一项工作{label}，打开 VortoOne 查看",
                        "group": f"work:{source['channelId']}:{source['threadId'] or source['messageId']}"})
    for row in _member_rows(root, member_id) if member_id is not None else ():
        if row["readAt"] is not None or not _visible(row, stamp):
            continue
        category, urgent, text = _member_row_push(row)
        out.append({"id": _id("member-notice", member_id, row["id"]), "category": category, "urgent": urgent,
                    "text": text})
    for item in mentions or ():
        request = item.get("request") or {}
        if member_id is None and (not request or not any(author["type"] == "person" for author in item["actors"])):
            continue  # Owners already receive agent mentions through the existing agent notification path.
        snoozed = item.get("snoozedUntil")
        if item.get("doneAt") or (snoozed and snoozed > stamp):
            continue
        state = request.get("state", "info")
        waiting_for_person = state in ("pending", "accepted")
        if state != "info" and state != "pending" and not (waiting_for_person and snoozed):
            continue
        if item.get("readAt") is not None and not (waiting_for_person and snoozed):
            continue
        if item.get("kind") == "dm":
            name = str((item.get("latest") or {}).get("title") or "").strip()[:40]
            text = f"{name} 给你发了私信" if name else "有人给你发了私信"
            out.append({"id": item["id"], "category": "mentions", "urgent": False, "text": text})
            continue
        source = item.get("source") or {}
        # 同一话题里接连几次 @他（比如 agent 来回交接）：同一轮巡检里合成一条（ADR-038 第 11 节第 3 条）
        topic = f"topic:{source.get('channelId')}:{source.get('threadId') or source.get('messageId')}"
        text = "有一件事需要你处理，打开 VortoOne 查看" if waiting_for_person else "有人在频道里 @了你"
        candidate = {"id": item["id"], "category": "replies" if member_id is None else "mentions",
                     "urgent": False, "priority": waiting_for_person, "text": text, "group": topic}
        if snoozed:
            candidate["deliveryKey"] = f"{item['id']}:{snoozed}"
        out.append(candidate)
    return out
