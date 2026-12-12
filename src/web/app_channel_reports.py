"""Explicit report requests and their in-channel amendments use private Board drafts."""
from __future__ import annotations

import asyncio
import logging
import re
from hashlib import sha256

from src.web import app_channel_agents, app_channel_tasks, app_channels
from src.workflow.board.channel_additions import WITHDRAW
from src.workflow.board.channel_reports import amend_report, finish_report, report_prompt
from src.workflow.board.store import Board
from src.workflow.members.channel_request import message_request
from src.workflow.members.channels import is_team_channel
from src.workflow.members.registry import Damaged, Missing, Refused
from src.workflow.members.report_request import report_addition, requested_report

log = logging.getLogger(__name__)


def _receipt(root, service, actor, staff, channel, thread, message_id, text, key):
    def authorize(state):
        service._find(state, actor, channel, archived=False, joined=True, permission="talk_to_agents")

    app_channel_agents._say(root, channel, staff, thread, text, f"report:{key}", reply_to=message_id,
                            authorize=authorize)


def _client(channel, mid, staff):
    # Outside the namespace of client IDs accepted by the manual creation route.
    return "\0report:" + sha256(f"{channel}\0{mid}\0{staff}".encode()).hexdigest()


def already_routed(root, actor, channel, mid, staff):
    board = Board(root)
    return (board.has_report(actor.id, _client(channel, mid, staff))
            or board.report_for_addition(channel, actor.id, staff, mid, include_withdrawn=True) is not None)


def receive(root, service, actor, message, staff, agent_id, *, replayed):
    body, channel, mid = message["body"], message["channelId"], message["id"]
    meta = message.get("meta") or {}
    if (not is_team_channel(channel) or app_channel_agents.mention_handles(body) != [staff]
            or meta.get("media") or meta.get("missionCard") or meta.get("specCard")):
        return False
    create = requested_report(body)
    withdraw = message_request(body).casefold() in WITHDRAW
    if not (create or withdraw or report_addition(body)):
        return False
    board = Board(root)
    if replayed:
        # A replay of a pre-upgrade conversation is never a fresh work instruction.
        return create or board.has_addition(channel, staff, mid) or withdraw
    thread = message["threadId"] or mid
    if create:
        source = {"channelId": channel, "threadId": message["threadId"], "messageId": mid}
        report_prompt(service, actor, source, body)
        request = message_request(body)
        title = re.sub(r"^(?:请|麻烦|帮我|帮忙)\s*", "", " ".join(request.split()))
        title = re.split(r"(?<=报)[，。,:：]|(?<=报告)[，。,:：]|(?<=文档)[，。,:：]|(?<=纪要)[，。,:：]", title)[0]
        fields = {"title": title[:100], "description": request, "criteria": [],
                  "assignee": {"type": "agent", "id": agent_id}}
        client = _client(channel, mid, staff)
        issue, job = app_channel_tasks.reserve(root, service, actor, channel, mid, client, fields, text_delivery=True)
        app_channel_tasks.launch(root, service, actor, issue, job)
        current = board.message_task(issue["id"])
        if not current or current["state"] == "failed":
            raise ValueError(f"工作 #{issue['number']} 没能开始，请检查智能体是否可用。")
        _receipt(root, service, actor, staff, channel, thread, mid,
                 f"已接下工作 #{issue['number']}，正在整理草稿。", f"start:{mid}")
        return True

    applied = amend_report(board, service, actor, message, staff, agent_id, withdraw=withdraw,
                           source_of=app_channel_tasks._source)
    if not applied:
        return False
    action, tid = applied
    if action == "replay":
        return True
    if tid:
        asyncio.get_running_loop().create_task(complete(root, tid))
    status = "已撤回这条补充。" if action == "withdrawn" else "已记下补充，会一起整理到下一版。"
    _receipt(root, service, actor, staff, channel, thread, mid, status, f"note:{mid}")
    return True


async def complete(root, tid):
    """A terminal update may arrive twice or before the runner releases the task id."""
    from src.scheduling.staff_runner import get_staff_service

    try:
        pool = get_staff_service(root)
        for _ in range(100):
            if not pool.runner.is_active(tid):
                break
            await asyncio.sleep(0.02)
        service = app_channels.channels(root)
        ready = finish_report(root, tid, service, pool, source_of=app_channel_tasks._source)
        if not ready:
            return
        actor, staff, where, version, status = ready
        text = {
            "failed": "这次没能交回草稿，请查看工作详情。",
            "held": "补充暂时无法处理，请核对权限和原文，或回复补充并 @ 我发送「撤回这条补充」。",
            "ready": f"第 {version} 版草稿已提交，请到工作详情核对内容和资料。",
        }[status]
        _receipt(root, service, actor, staff, where["id"], where["thread"], where["message"], text,
                 f"{tid}:{version}:{status}")
    except (OSError, ValueError, LookupError, Missing, Refused, Damaged):
        log.warning("交回频道草稿时未能确认任务或来源", exc_info=True)
