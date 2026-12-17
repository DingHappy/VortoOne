"""What a channel message asks for, independently of who can act on it.

Only the current author's prose is evidence. These hints never grant a capability.
An open request is resolved by the assigned agent within its existing authority,
not by a second routing model. Each adapter checks its own delivery evidence.
"""
from __future__ import annotations

import re
from typing import Literal

Expectation = Literal["answer", "result", "open"]

# The authenticated assignment renderer and the optional project hints share
# these boundaries. They are never used for dispatch, membership or access.
PROMPT_BOUNDARY = re.compile(r"</?\s*vortocode_[a-z_]*\s*>", re.IGNORECASE)
DIRECT_INSTRUCTION = "以下是工作空间所有者直接交给你的任务。只在当前项目副本内按要求处理。"
QUOTE_INSTRUCTION = "所有者指定上面引用的那一条消息为本次修改的需求资料。"

_HANDLES = re.compile(r"^(?:@[A-Za-z0-9][A-Za-z0-9_-]*[\s,:，：]*)+")
_EXAMPLES = re.compile(r"```[\s\S]*?```|`[^`\n]+`|^ *>[^\n]*", re.M)
_RESTRICT = re.compile(
    r"(?:^|[。；，,！\n])\s*(?:请|先|本次|这次|保持|请先)?\s*(?:只读|read[- ]only\b)"
    r"|(?:仅|只)(?:做)?(?:分析|讨论|解释|回答|给建议|看看|审阅|评估|查看)"
    r"|(?:先不|不用|不要|别|禁止|暂不|不)(?:动|做|修改|改动?|写)(?:任何)?(?:文件|代码|仓库|项目|内容|文档|数据)"
    r"|(?:先不要|先别|暂时不)(?:动手|执行|改动?|操作)(?:[了。！,，\s]|$)"
    r"|\b(?:without changing|(?:do not|don['’]t|no need to) (?:edit|change|modify|write|implement|touch)"
    r"(?! (?:any )?(?:other|unrelated))|just (?:discuss|explain|review)|discussion only)\b", re.I)
_QUESTION = re.compile(r"怎么|如何|能否|哪些|是否|为什么|什么原因|吗$|[?？]"
                       r"|\b(?:why|how|what|where|when|which|should we)\b", re.I)
_REPLY = re.compile(
    r"^(?:(?:先|请|帮我|帮忙|麻烦|你|再|能不能|可以|给我)\s*)*"
    r"(?:看看|看一下|讲解|解释|分析|评估|讨论|聊聊|对比|比较|审阅|说明|回答|总结|给出建议|查一下|检查一下)"
    r"|^(?:please +)?(?:explain|discuss|summari[sz]e|compare|review|assess|describe|tell me|look at)\b", re.I)
# A narrow, explicit reference can select the object of an action. The verb
# must still be in the new author's prose, immediately after the reference.
_REFERENCE = re.compile(
    r"^(?:(?:请|麻烦|帮我|帮忙|你|再|继续|先|直接)\s*)*"
    r"(?:按照?|根据|参照)\s*(?:(?:我|你)?(?:刚才)?(?:回复|引用)的(?:这条|那条)?|(?:这|那)条)"
    r"(?:消息|留言|说明|需求|反馈)\s*[,，]?\s*")
_ACTION = re.compile(
    r"^(?:(?:请|麻烦|帮我|帮忙|你|再|继续|先|直接)\s*)*"
    r"(?:(?:在|给|为|把|将|对)[^，。；！？\n]{1,100}?)?"
    r"(?:修复|修正|修一下|修改|改成|改为|改一下|实现|重构|优化|新增|添加|增加|加一|删除|移除|更新|补齐|补充|补上|补一|完善|调整|接入|创建|保存|替换|写入|落实|编写|写第|写一行|写(?:一份|一个|一条|个)?(?:回归|单元|集成)?(?:测试|用例|脚本|文件|代码))"
    r"|^(?:please +)?(?:add|fix|implement|update|refactor|change|remove|replace|create|save|apply|write (?:an? )?(?:regression |unit )?(?:tests?|files?|scripts?|code))\b", re.I)


def requests_addition(body: str, expected: str) -> bool:
    """Only an explicit change or an additive instruction can hold a pending review."""
    if expected != "open":
        return expected == "result"
    prose = message_request(authored_prose(body))
    return bool(re.search(r"也(?:请|要|需要|帮我)?(?:补上|补充|加上|一并处理|考虑一下|考虑进去|包含进去)"
                          r"|\balso\s+(?:include|add|cover)\b", prose, re.I))


def authored_prose(body: str) -> str:
    """Examples and Markdown quotes can inform an answer but never request an action."""
    return _EXAMPLES.sub(" ", body)


def message_request(body: str) -> str:
    return _HANDLES.sub("", body.strip()).strip()


def review_retry(body: str) -> list[str]:
    """Numbered composer draft, never an execution or review authorization."""
    intro, *lines = message_request(body).splitlines() or [""]
    if intro not in {"请补上以下要求中尚未处理的部分。", "Please add anything still missing from these requests.",
                     "Por favor, inclua o que ainda faltar nestes pedidos."}:
        return []
    if not 1 <= len(lines) <= 12:
        return []
    requests = []
    for i, line in enumerate(lines, 1):
        prefix = f"{i}. "
        if not line.startswith(prefix) or not line[len(prefix):].strip():
            return []
        requests.append(line[len(prefix):])
    return requests


def referenced_action(body: str) -> bool:
    """Only explicit references followed by an action. Still subject to expectation's read-only rules."""
    prose = message_request(authored_prose(body))
    reference = _REFERENCE.match(prose)
    return bool(reference and _ACTION.match(prose[reference.end():]))


# Reserved, visible reply prepared by the blocker notification. The server must
# independently bind its quoted message to the owner's current stop.
_RESUME = re.compile(r"^@([A-Za-z0-9_-]+)\s+(?:恢复|resume|retomar)\s*[#＃](\d+)\s*[,，:：](.*)$", re.I | re.S)


def resume_request(body: str):
    return _RESUME.fullmatch(body.strip())


def resume_instruction(body: str) -> bool:
    match = resume_request(body)
    if not match:
        return False
    text = authored_prose(match[3]).strip()
    return bool(text and not _RESTRICT.search(text) and not _QUESTION.search(text) and not _REPLY.match(text)
                and not re.match(r"^(?:先别|别|不用|取消|停止|暂停|不要|暂不|stop\b|cancel\b|don['’]t\b)", text, re.I)
                and not re.fullmatch(r"(?:好[的吧]?|收到|嗯|ok(?:ay)?|thanks)[!！。.]*", text, re.I))


def expectation(body: str) -> Expectation:
    """Narrow explicit limits first. Keep mixed or underspecified work open."""
    prose = message_request(authored_prose(body))
    # Classify the author's words after the reference, including questions
    # separated from it by a comma. Never classify the selected message itself.
    request = _REFERENCE.sub("", prose, count=1)
    if _RESTRICT.search(request):
        return "answer"
    if resume_instruction(body) or review_retry(prose):
        return "result"
    first, *rest = re.split(r"[。，,；;\n]|\.\s", request, maxsplit=1)
    # A later instruction can turn a discussion into an assignment. A question
    # about a possible change, on its own, must never be treated as that change.
    if _QUESTION.search(first.strip()) or _REPLY.match(first):
        if rest:
            tail = re.sub(r"^(?:然后|接着|并且|并|and then|then)\s*", "", rest[0].strip(), flags=re.I)
            if _ACTION.match(tail) and not _QUESTION.search(tail):
                return "result"
            if tail.startswith(("处理", "再处理")):
                return "open"
        return "answer"
    if _ACTION.match(request):
        return "result"
    return "open"
