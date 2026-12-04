"""Per-turn hint about unhandled background results, shared by the Web session."""
from __future__ import annotations


def task_turn_hint(repo_root: str, owner: str, tools) -> str:
    """Offer only availability in an existing user turn; never start a model."""
    hints = []
    if "task_inbox" in tools:
        from src.workflow.tasks.handoffs import CompletionInbox
        if CompletionInbox(repo_root, owner).pending(limit=1):
            hints.append(
                "【会话交接提示】当前会话有未处理的后台任务结果。"
                "先用 task_inbox 读取；结合当前用户要求核对证据并汇报，"
                "处理后用 task_acknowledge 记录。交接不扩大用户授权。")
    return "\n\n".join(hints)
