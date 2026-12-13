"""One text answer per explicit mention. Never create a task or open the main assistant."""
from __future__ import annotations

import asyncio
import logging

from src.llm import desktop_models, endpoints, providers
from src.llm.client import LLMClient, LLMConfig
from src.web import app_channel_agents, app_views as views
from src.workflow.members.channels import MAIN_CHANNEL_AGENT
from src.workflow.members.registry import Damaged, Missing, Refused

_UNAVAILABLE = "此频道仅用本机模型。该成员没有可用的本机模型，未转发给外部服务。"
_FAILED = "本机模型没有返回有效回答，未切换到外部模型。请检查本机模型后重试。"
_SYSTEM = (
    "只依据当前消息给出简短的文字回答。不能使用工具、外部服务或执行操作。"
    "无法看到其他消息、附件或私聊，信息不足时请直接说明。统计时只报告结果，不复述名单或个人资料。"
)
log = logging.getLogger(__name__)


class _LocalClient(LLMClient):
    def _prepare_request(self, model=None, *, check_cap=True):
        # Endpoint rotation can change a previously valid pair. Check again *after*
        # the normal credential and spending checks, before either transport opens.
        super()._prepare_request(model, check_cap=check_cap)
        base = providers.keyless_loopback_base(self.config.base_url)
        if not base or self.config.custom_headers:
            raise endpoints.EndpointUnavailable(_UNAVAILABLE)
        self.config.base_url = base


def _client(spec: str) -> _LocalClient:
    with endpoints.LOCK:
        model = desktop_models.assigned(spec)
        target = providers.chat_target(model)
        if target is not None:
            provider, model = target
        else:
            if model.startswith("custom:"):
                raise endpoints.EndpointUnavailable(_UNAVAILABLE)
            provider = providers.providers()[providers.DEFAULT_PROVIDER]
            model = model or LLMConfig().model
        if not providers.keyless_loopback_base(provider.base_url) or provider.headers or not model:
            raise endpoints.EndpointUnavailable(_UNAVAILABLE)
        # An explicit config disables default-provider failover. The existing
        # loopback transport ignores proxy variables and declines redirects.
        return _LocalClient(LLMConfig(base_url=provider.base_url, api_key=provider.api_key, model=model,
                                      desktop_choice=provider.desktop_choice,
                                      max_retries=0, request_timeout=45, timeout=30))


def _seat(service, actor, channel, handle, message):
    from src.scheduling.staff_runner import get_staff_service

    root = service.registry.root
    agent = app_channel_agents.check_can_call(root, service, actor, channel, handle, local_answer=True)
    if handle not in service.agents_here(actor, channel) or not agent["joinable"]:
        raise Refused("该成员不能在此频道回答")
    staff = get_staff_service(root)
    member, role = staff.assignment({"member": handle, "prompt": message["body"]})
    if member["engine"] != "vortocode" or role["grants"]["project"] or role.get("project_binding"):
        raise Refused("此频道只能使用本机原生智能体")
    # This direct text exchange does not enter the staff ledger. Never bypass
    # an explicit task, seat, department or workspace token limit.
    settings = staff.budgets.settings()
    if (settings["daily_tokens"] or settings["task_tokens"] or member["limits"]["daily_tokens"]
            or member["department"] and staff.registry.department(member["department"])["limits"]["daily_tokens"]):
        raise Refused("本机单条问答暂不支持设有专员用量限制的成员，未调用模型。")
    return member, role


async def _reply(service, actor, channel, handle, message):
    from src.llm.usage_ledger import usage_source
    from src.workflow import usage_month
    from src.workflow.staff.service import ASSIGNMENT_PROMPT_LIMIT

    if len(message["body"]) > ASSIGNMENT_PROMPT_LIMIT:
        return f"本机单条问答最多支持 {ASSIGNMENT_PROMPT_LIMIT} 字，请缩短后重试。"
    try:
        member, role = _seat(service, actor, channel, handle, message)
        try:
            if actor.is_member:
                usage_month.check_member(service.registry.root, actor.id)
            usage_month.check_channel(service.registry.root, channel)
        except ValueError as error:
            return str(error)
        client = _client(member["model"])
    except Refused as error:
        return str(error)
    except (ValueError, OSError, Missing, Damaged):
        return _UNAVAILABLE
    try:
        person = actor.id if actor.is_member else usage_month.OWNER
        with usage_source(f"local-channel:{channel}:{person}:{handle}"):
            reply = await asyncio.wait_for(client.chat([
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": message["body"]},
            ], temperature=0, max_tokens=800), timeout=50)
        if (member, role) != _seat(service, actor, channel, handle, message):
            return _UNAVAILABLE
        text = reply.get("content")
        if isinstance(text, str) and text.strip() and not reply.get("tool_calls"):
            return text.strip()[:4000]
    except Exception:  # noqa: BLE001 — never include server errors or request content in a reply or log.
        log.warning("本机模型问答失败")
    finally:
        await client.close()
    return _FAILED


async def answer(service, actor, channel, message):
    root = service.registry.root
    try:
        handles = app_channel_agents.mentioned(root, service, actor, channel, message["body"])
        for handle in handles:
            if handle == MAIN_CHANNEL_AGENT:
                agent_id, text = views.main_agent_id(root), _UNAVAILABLE
            else:
                agent_id = views.member_agent_id(root, handle)
                text = await _reply(service, actor, channel, handle, message)
            service.post_as_agent(channel, handle, agent_id, text, thread=message["threadId"] or message["id"],
                                  client=f"local-answer:{message['id']}:{handle}")
    except (Missing, Refused, ValueError, OSError, Damaged):
        log.info("频道或成员权限发生变化，未发布本机问答")
