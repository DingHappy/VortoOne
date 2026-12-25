"""工作台内置对话。模型只能收到当前主体当前会话的文本，不连接主助理和工具。"""

from __future__ import annotations

import asyncio
from typing import Callable

from src.agents.backends.tool_adapters import ToolPromptContext
from src.llm import endpoints, providers
from src.llm.client import LLMClient, LLMConfig
from src.llm.usage_ledger import usage_source
from src.utils.ids import workspace_owner_id
from src.workflow import usage_month
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.registry import MemberRegistry
from src.workflow.workbench_space.layout_prompt import workbench_layout_prompt
from src.workflow.workbench_space.models import WorkbenchError, WorkbenchSecurityError
from src.workflow.workbench_space.policy_guard import PolicyGuard
from src.workflow.workbench_space.store import WorkbenchStore

_SYSTEM = (
    "你是 VortoOne 工作台内置助理。你只能看到本次对话中的文字，无法访问文件、其他会话或调用工具。"
    "请按用户的语言作答，需要额外资料时请对方提供，不要声称已执行操作。"
)
_UNAVAILABLE = "未配置符合工作台策略的对话模型，请联系工作空间管理员。"
_FAILED = "内置助理未能返回有效回复，请稍后重试或联系工作空间管理员。"


class BuiltinChat:
    def __init__(self, store: WorkbenchStore, guard: Callable[[], PolicyGuard]) -> None:
        self.store = store
        self.guard = guard

    def _config(self) -> LLMConfig:
        # 复用 VORTOONE_MODEL_ROLES 的 workbench=provider:model。明确指定的提供方
        # 缺凭据/被策略禁用时直接拒绝，显式配置也能阻止运行时自动改发备用端点。
        with endpoints.LOCK:
            choice = providers.role_models().get("workbench")
            if choice is None:
                if not providers.default_chat_ready():
                    raise WorkbenchError(_UNAVAILABLE)
                name, model = providers.DEFAULT_PROVIDER, LLMConfig().model
            else:
                name, model = choice[0] or providers.DEFAULT_PROVIDER, choice[1]
            provider = providers.providers().get(name)
            if not provider or not provider.usable or not model.strip():
                raise WorkbenchError(_UNAVAILABLE)
            if not self.guard().check_model_provider(provider.name, is_byos=False).allowed:
                raise WorkbenchSecurityError(_UNAVAILABLE)
            return LLMConfig(
                base_url=provider.base_url, api_key=provider.api_key, model=model,
                custom_headers=provider.headers, vision_model="",
            )

    def ready(self) -> bool:
        """只检查配置和当前策略，不发出请求。"""
        try:
            self._config()
        except ValueError:
            return False
        return True

    def _usage_source(self, subject: str, budget: float | None) -> str:
        root = self.store.root
        if subject == workspace_owner_id(root):
            person, source = usage_month.OWNER, "工作台内置助理"
        else:
            account_id = subject.removeprefix("account:")
            account = MemberAccounts(root).get(account_id) if subject.startswith("account:") else None
            person = str((account or {}).get("member") or "")
            record = MemberRegistry(root).snapshot()["members"].get(person)
            if not person or not record or record.get("account") != account_id:
                raise WorkbenchSecurityError("当前账号没有可用的工作空间成员身份")
            usage_month.check_member(root, person)
            source = f"personal:{person}"
        if budget is not None and usage_month.person_month_cost(root, person) >= budget:
            raise WorkbenchSecurityError("已达到工作台策略规定的本月用量上限")
        return source

    def _messages(self, ctx: ToolPromptContext) -> list[dict[str, str]]:
        events = self.store.list_recent_events(ctx.owner_subject, ctx.session_id)
        # 只回放成功的一问一答。当前 prompt 已写入事件表，但尚无答复，最后单独加入一次。
        prompts = {
            e.turn_id: e.payload.get("text")
            for e in events if e.turn_id and e.event_type == "user_prompt"
        }
        history: list[dict[str, str]] = []
        remaining = 32000
        for event in reversed(events):
            if event.event_type != "assistant_text" or not event.turn_id or event.payload.get("error"):
                continue
            question, answer = prompts.get(event.turn_id), event.payload.get("text")
            if not isinstance(question, str) or not isinstance(answer, str) or not answer.strip():
                continue
            remaining -= len(question) + len(answer)
            if remaining < 0:
                break
            history.extend([{"role": "assistant", "content": answer}, {"role": "user", "content": question}])
        layout = workbench_layout_prompt(
            ctx.prompt, prior_layout=history[0]["content"] if history else None
        )
        user = {"role": "user", "content": ctx.prompt}
        if layout:
            return [{"role": "system", "content": layout}, user]
        return [{"role": "system", "content": _SYSTEM}, *reversed(history), user]

    async def __call__(self, ctx: ToolPromptContext) -> str:
        source = await asyncio.to_thread(
            self._usage_source, ctx.owner_subject, self.guard().policy.monthly_budget_usd
        )
        messages = self._messages(ctx)
        config = self._config()
        try:
            client = LLMClient(config)
            try:
                with usage_source(source):
                    reply = await client.chat(messages)
            finally:
                await client.close()
        except Exception:
            # 上游异常可能含请求、凭据及内部端点，不能进入会话事件。
            raise WorkbenchError(_FAILED) from None
        text = reply.get("content") if isinstance(reply, dict) else None
        if not isinstance(text, str) or not text.strip() or reply.get("tool_calls"):
            raise WorkbenchError(_FAILED)
        return text.strip()
