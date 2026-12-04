"""Explicit local owner's one-shot text handoff to an external agent."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from src.agents.gate import make_confirm_gate
from src.agents.tool import PreparedToolCall, Tool, ToolResult
from src.agents.tool_runtime import ToolExecutionContext, ToolOutcome, ToolRuntime
from src.agents.trust import DELIVER
from src.gateway.audit import record_decision_audit
from src.gateway.computer_file_authority import current_owner_turn
from src.gateway.connected_computers import ComputerUnavailable, ConnectedComputers

MAX_TASK_CHARS = 3000
LOCAL_OWNER_REQUIRED = "请在本机 VortoOne Desktop 的所有者主助理私聊里交接任务。"
_OWNER_CHANGED = "无法核对本机工作区的当前所有者。请刷新工作区后重新发送。"


@dataclass(frozen=True)
class Handoff:
    command: str
    name: str
    approval_detail: str


ANTIGRAVITY = Handoff("/antigravity", "Antigravity",
                     "本次使用本机登录的 Antigravity 个人账号额度，在临时目录中运行。")
DEEPSEEK_HARNESS = Handoff("/deepseek-harness", "DeepSeek Harness",
                          "本次调用 DeepSeek 官方 API，使用这台 Mac 已配置的密钥，按 API 用量计费。")
PI = Handoff("/pi", "Pi", "本次使用这台 Mac 上 Pi 的默认模型和凭据，在临时目录中运行纯文字任务。")
_HANDOFFS = {handoff.command: handoff for handoff in (ANTIGRAVITY, DEEPSEEK_HARNESS, PI)}


def command_task(text: str) -> tuple[Handoff, str] | None:
    parts = text.split(maxsplit=1)
    if not parts or (handoff := _HANDOFFS.get(parts[0])) is None:
        return None
    return handoff, parts[1].strip() if len(parts) == 2 else ""


async def run_owner_task(root: str, handoff: Handoff, task: str, *, confirm, on_event) -> ToolOutcome:
    owner = current_owner_turn.get()
    root = str(Path(root).resolve())

    async def owner_current() -> bool:
        if (owner is None or owner.personal_handoff is None
                or str(Path(owner.root).resolve()) != root):
            return False
        try:
            identity = await asyncio.to_thread(ConnectedComputers(root).identity)
        except (ComputerUnavailable, OSError, ValueError):
            return False
        return identity["ownership_state"] != "unclaimed" and owner.personal_handoff == (
            handoff.command, identity["home_instance_id"], identity["owner_subject"], identity["trust_epoch"],
        )

    async def prepare(args):
        prompt = args["task"]
        if not await owner_current():
            return ToolResult(_OWNER_CHANGED, "blocked")
        if not prompt or len(prompt) > MAX_TASK_CHARS:
            return ToolResult(f"请提供 1 至 {MAX_TASK_CHARS} 字的任务正文。", "blocked")

        if handoff is DEEPSEEK_HARNESS:
            from src.agents.backends.deepseek_harness import (
                personal_deepseek_harness_key_binding, run_personal_deepseek_harness,
            )

            binding = await personal_deepseek_harness_key_binding()
            if not binding:
                return ToolResult("请在「AI 接入」为 DeepSeek Harness 选择或配置官方 API 密钥。", "blocked")

            async def run():
                return await run_personal_deepseek_harness(prompt, credential_binding=binding)
        elif handoff is PI:
            from src.agents.backends.pi import personal_pi_binding, run_personal_pi

            pi_binding = await personal_pi_binding()
            if not pi_binding:
                return ToolResult("没有可复用的 Pi 模型配置。请在「AI 接入」查看状态。", "blocked")

            async def run():
                return await run_personal_pi(prompt, credential_binding=pi_binding)
        else:
            from src.agents.backends.antigravity import run_personal_antigravity

            async def run():
                return await run_personal_antigravity(prompt)

        async def execute():
            if not await owner_current():
                return ToolResult(_OWNER_CHANGED, "blocked")
            result = await run()
            if result.stop_reason == "cancelled":
                return ToolResult(f"{handoff.name} 任务已取消。", "cancelled")
            if result.error:
                return ToolResult(result.error, "failed")
            if result.stop_reason != "end_turn" or not result.text.strip():
                return ToolResult(f"{handoff.name} 未交回完整结果。", "failed")
            return ToolResult(result.text)

        return PreparedToolCall(
            execute,
            handoff.approval_detail + "\n\n" + prompt,
            denied_result=ToolResult(f"本次任务未获批准，未交给 {handoff.name}。", "blocked"),
        )

    def audit(_operation, decision, tainted):
        return record_decision_audit(root, session=owner.session if owner else "", mode="build",
                                     operation=f"把文本任务交给 {handoff.name}", decision=decision,
                                     tainted=tainted, durable=True)

    gate = make_confirm_gate(confirm, can_ask_human=True, capability_profile="external", on_decision=audit)
    name = "personal_" + handoff.command[1:].replace("-", "_")
    tool = Tool.prepared(name, f"运行一次个人 {handoff.name} 任务。", {"task": "任务正文"},
                         prepare, operation_kind=DELIVER, read_only=False, always_confirm=True,
                         outward=True, untrusted_source=True, required_args=("task",))
    runtime = ToolRuntime(lambda: {tool.name: tool}, ToolExecutionContext(confirm=gate, on_event=on_event))
    return await runtime.execute(tool.name, {"task": task})
