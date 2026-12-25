"""Small, live workspace answers for private chats. Never parse actions out of a message."""
from __future__ import annotations

import re
from dataclasses import dataclass

from src.agents.principal import Principal
from src.agents.taint import mark_message_external, mark_tainted
from src.web.app_personal_overview import overview


def private_layout_prompt(agent, text: str) -> str | None:
    """Only a proposal in the preceding reply of this DM can supply layout context."""
    from src.workflow.workbench_space.layout_prompt import workbench_layout_prompt

    history = getattr(agent, "history", None)
    last = history[-1] if isinstance(history, list) and history else None
    reply = last.get("content") if isinstance(last, dict) and last.get("role") == "assistant" else None
    prior = reply if isinstance(reply, str) and "```vorto-workbench" in reply else None
    return workbench_layout_prompt(text, prior_layout=prior)


@dataclass(frozen=True)
class Answer:
    text: str
    view: str


# Whole, standalone read-only questions only. Follow-ups, requests to do something,
# and questions about a particular person, project or date belong to the agent.
_WHEN = r"我?(?:现在|目前|最近)?我?"
_WAITING = re.compile(_WHEN + r"(?:有(?:什么|哪些|多少|几件|几条)?(?:事情?)?"
                      r"(?:等我处理|需要我处理|要我处理|待办(?:事项)?)|待办(?:有哪些|有多少|有几件)?)吗?")
_WORK = re.compile(_WHEN + r"(?:有(?:什么|哪些|多少|几件|几条|事吗)?任务|任务(?:有哪些|有多少|有几件)?)吗?")
_TEAM = re.compile(r"(?:你能看到(?:这个|我们)?团队的?(?:哪些人|什么)|"
                   r"(?:我们|这个)?团队(?:里|中)?(?:有谁|有什么人|有哪些人|有多少人|有哪些成员|有哪些智能体))吗?")


def _display(label: str) -> str:
    # Names and titles can be supplied by other members. Keep them plain even
    # when the chat renders Markdown, and retain their provenance in history.
    return re.sub(r"([\\`*_{}\[\]()<>~|!#])", r"\\\1", label)


def _team(data: dict) -> Answer:
    team = data["team"]
    if team is None:
        return Answer("暂时没能查到团队名单，可以先打开团队视角查看。", "team")
    people = team["peopleCount"]
    count = team["agentsCount"]
    names = "、".join(_display(p) for p in team["people"] if p)
    who = "只有你一位成员" if people == 1 else f"有 {people} 位成员"
    if people > 1 and names:
        who += f"（{'包括' if people > len(team['people']) else ''}{names}）"
    agents = "、".join(_display(a["name"]) + ("（Codex）" if a["personalCodex"] else "")
                      for a in team["agents"] if a["name"])
    if count == 1 and agents:
        others = f"我是你的私人助理，另有一位专员 {agents}"
    elif count:
        others = f"我是你的私人助理，你还能看到 {count} 位专员"
        if agents:
            others += ("，包括 " if count > len(team["agents"]) else "，分别是 ") + agents
    else:
        others = "我是你的私人助理，目前没有其他可见的专员"
    return Answer(f"这个工作区目前{who}。{others}。", "team")


def _waiting(data: dict) -> Answer:
    waiting, running = data["waiting"], data["running"]
    if waiting is None:
        return Answer("暂时没能核实你的待办数量，可以打开「等你处理」查看。", "waiting")
    total = waiting["total"]
    lines = [f"有 {total} 件事等你处理。" if total else "现在没有等你处理的事。"]
    if total and waiting["counts"].get("work_review") == total:
        lines[0] = f"有 {total} 件交付等你复核。"
    active = (data.get("board") or {}).get("counts", {}).get("in_progress", 0)
    if active:
        lines.append(f"工作面板上有 {active} 件标为进行中。")
    if running:
        if running["total"]:
            lines.append(f"你交给专员的工作中，有 {running['total']} 件正在进行。")
        elif not running["queued"]:
            lines.append("目前没有专员在执行你交代的任务。")
        if running["queued"]:
            lines.append(f"还有 {running['queued']} 件在排队。")
    elif running is None:
        lines.append("专员的执行情况暂时没能核实。")
    examples = [item for item in waiting["items"] if item["title"]][:2]
    if examples:
        lines.append("\n\n" + "\n".join("- " + (_display(item["agent"]) + " · " if item["agent"] else "")
                                         + _display(item["title"]) for item in examples))
    return Answer("".join(lines), "waiting" if total or not active else "board")


async def workspace_answer(agent, actor: Principal, text: str) -> Answer | None:
    """Use the same scoped, read-only data as the UI. Preserve the turn for follow-ups."""
    if "work_status" not in getattr(agent, "tools", {}) or len(text) > 64:
        return None
    question = text.strip().rstrip("。？?！!")
    if _WORK.fullmatch(question):
        answer = _waiting(await overview(actor.home, actor, sections={"waiting", "running", "board"}))
    elif _WAITING.fullmatch(question):
        answer = _waiting(await overview(actor.home, actor, sections={"waiting", "running"}))
    elif _TEAM.fullmatch(question):
        answer = _team(await overview(actor.home, actor, sections={"team"}))
    else:
        return None
    mark_tainted()
    if isinstance(getattr(agent, "history", None), list):
        message = {"role": "assistant", "content": answer.text}
        mark_message_external(message)
        agent.history.extend([{"role": "user", "content": text}, message])
    return answer
