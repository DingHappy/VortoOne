"""Narrow intent hints for an in-channel text draft. Never grants permission."""
from __future__ import annotations

import re

from src.workflow.members.channel_request import authored_prose, expectation, message_request

_HANDLE = re.compile(r"^@[A-Za-z0-9][A-Za-z0-9_-]{1,31}(?=[\s,:，：])")
# Check limits across the *whole* post, including instructions after the source data.
_AMBIGUOUS = re.compile(
    r"[?？“”‘’「」『』\"＠]|转述|转发|引用|举例|示例|例子|模板|教程|写法|假设|比如|假如|如果|除非|先等|暂停|暂缓|等我|确认后|我同意|先确认|未确认|需确认|同意后"
    r"|不(?:再|要|用|必|需|能|可以|允许|应|做|写|生成|创建|建|执行)|(?:先|暂|还)不|别(?:整理|动|再|做|写|生成|创建|建|执行)|禁止"
    r"|仅供|只读|只需(?:回复|解释)|只(?:是|想|问|聊)|怎么|如何|能否|是否|为什么|可不可以|多久|几时|什么时候|什么|哪些|吗|呢"
    r"|\b(?:if|unless|example|quoted?|forwarded|not|no|don['’]t|only|instead|can|could|would|should"
    r"|why|how|what|where|when|which|não|apenas|exemplo|como|pode|poderia)\b", re.I)
_SIDE_EFFECT = re.compile(
    r"发送|发给|发至|发在|发到|发出|发往|发布|外发|群发|推送|邮件|上传|分享|转交|上线|部署|提交|合并"
    r"|代码|脚本|程序|接口|仓库|文件|写入|保存|导出|删除|调用|运行|执行命令"
    r"|\b(?:send|share|e-?mail|publish|release|post|deliver to|forward|upload|export|save|delete"
    r"|script|code|python|sql|git|pr|commit|merge|deploy|mcp|envi\w*|publi\w*|compartilh\w*|código)\b", re.I)


def _directed(body: str) -> str:
    body = body.strip()
    if not _HANDLE.match(body) or body.count("@") != 1 or authored_prose(body) != body:
        return ""
    prose = message_request(body)
    if expectation(body) == "answer" or _AMBIGUOUS.search(prose) or _SIDE_EFFECT.search(prose):
        return ""
    return prose


_POLITE = r"(?:(?:请|麻烦|帮我|帮忙|你|先|直接|再)\s*){0,4}"
_END = r"(?=\s*(?:$|[.。，,！!；;：:\n]))"
_SUBJECT = r"[^。，,！!；;：:\n]{0,64}?"
_CREATE = r"(?:整理|写|撰写|编写|起草|生成|交付|出具|制作)"
_DOCUMENT = r"(?:周报|月报|日报|季报|年报|报告|文档|会议纪要)(?:初稿|草稿)?"
_REPORT = re.compile(
    rf"{_POLITE}(?:(?:根据|基于|结合|用|把|将){_SUBJECT}[，,]?\s*(?:请)?)?"
    rf"(?:整理{_SUBJECT}(?:[，,]\s*|并)(?:再|并|然后)?)?{_CREATE}{_SUBJECT}{_DOCUMENT}{_END}"
    r"|(?:please\s+)?(?:draft|write|prepare|create|generate)\s+(?:(?:a|an|the)\s+)?"
    r"(?:(?:weekly|daily|monthly|quarterly|annual|customer|feedback|sales|status|summary|project)\s+){0,4}"
    r"(?:report|document)\b(?=$|[.,!:;]|\s+(?:for|about|on|from|using|based|with|and)\b)"
    r"|(?:por favor,?\s+)?(?:prepare|escreva|redija|gere|crie)\s+(?:(?:um|o)\s+)?(?:relatório|documento)\b",
    re.I,
)

# An amendment must name an actual change or provide new material. The caller
# additionally resolves an unambiguous existing draft in the same conversation.
_ADD = r"(?:补充|增加|加上|补上|加入|列出|标明|注明|附上)"
_ADDITION = re.compile(
    rf"{_POLITE}(?:补充(?:材料|数据|来源|要求)?[：:]\s*\S"
    rf"|{_ADD}?(?:把|将)?(?:(?:差评|好评|投诉|负面反馈|正面反馈)(?:单列|单独列出(?:来)?)"
    rf"|按(?:周|天|日|月|季度|地区|渠道|类别)(?:统计|汇总|分组|拆分)){_END}"
    rf"|{_ADD}(?:数据来源|来源|统计范围|统计口径|样本量|时间范围){_END})"
    r"|(?:please\s+)?(?:also\s+)?(?:add|include|list)\s+(?:the\s+)?"
    r"(?:sources?|sample size|weekly breakdown|negative reviews separately)\b"
    r"|(?:por favor,?\s+)?(?:inclua|adicione|liste)\s+(?:as\s+)?(?:fontes|avaliações negativas separadamente)\b",
    re.I,
)


def requested_report(body: str) -> bool:
    """An explicit request for a report or document, not just a mention of one."""
    return bool(_REPORT.match(_directed(body)))


def report_addition(body: str) -> bool:
    """An explicit amendment, never a new assignment on its own."""
    return bool(_ADDITION.match(_directed(body)))
