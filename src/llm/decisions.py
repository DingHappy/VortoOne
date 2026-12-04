"""判定接口与 OpenAI Decisions API 适配（ADR-032 第 4、5 步）。

决策模型只回答固定形式的问题：选择题（``choice``）、是非题（``predicate``）、打分题（``score``）。
它不写理由、不调工具。见 ``docs/PER_USER_ASSISTANTS.md`` 第 6 节。

这一层只做三件事，别的都不管：

- ``mode()``：``VORTOONE_DECISIONS_MODE`` 是 ``shadow`` 才算打开，其余（含没配）一律关闭。现在只有影子运行：
  模型照常给出判断，调用方只记下来和规则对比，**不改变任何实际行为**。按决策点真正生效是以后的事。
- ``configured_client(root)``：先看 ``VORTOONE_MODEL_ROLES`` 里登记的 ``decide`` 角色（例如 ``decide=openai:gpt-6-luna``）；
  没登记就用所有者在 VortoOne「AI 密钥」里存的 OpenAI Decisions API 密钥（宿主经 ``set_saved_key_source`` 登记读法，
  直连 ``https://api.openai.com/v1``，``gpt-6-luna``）。端点不探测是否支持 ``/v1/decisions``；
  两样都没有、模式关着都是 None，不改用默认付费模型。
- ``DecisionsClient.decide``：一次请求、零重试、短超时。失败、拒答、超时、返回格式不对都给 None（或该题的 None），
  由调用方回到规则结果。用量按 ``decisions`` 来源记账。

这里不导入上层，不读业务记录，也不知道收件人是谁；送什么进来由调用方决定。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple, Union

logger = logging.getLogger(__name__)

ROLE = "decide"
OPENAI_BASE = "https://api.openai.com/v1"
OPENAI_MODEL = "gpt-6-luna"
SHADOW = "shadow"
OFF = "off"
TIMEOUT_SECONDS = 2.0
MAX_INPUT_CHARS = 4_000
USAGE_SOURCE = "decisions"


@dataclass(frozen=True)
class Choice:
    """选择题：从给定选项里选一个。"""
    name: str
    instructions: str
    choices: Tuple[str, ...]


@dataclass(frozen=True)
class Predicate:
    """是非题：给出「为真」的概率。"""
    name: str
    instructions: str


Question = Union[Choice, Predicate]


@dataclass(frozen=True)
class Answer:
    """一道题的回答。``choice`` 是选择题选中的；``probability`` 是是非题的概率或选中项的概率。"""
    name: str
    choice: Optional[str] = None
    probability: Optional[float] = None
    probabilities: Dict[str, float] = field(default_factory=dict)


def mode() -> str:
    return SHADOW if os.getenv("VORTOONE_DECISIONS_MODE", "").strip().lower() == SHADOW else OFF


def _question(question: Question) -> Dict[str, Any]:
    if isinstance(question, Choice):
        if not 2 <= len(question.choices) <= 255 or len(set(question.choices)) != len(question.choices):
            raise ValueError("选择题要有 2 到 255 个互不相同的选项")
        return {"type": "choice", "name": question.name, "instructions": question.instructions,
                "choices": [{"value": value} for value in question.choices]}
    return {"type": "predicate", "name": question.name, "instructions": question.instructions}


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if 0.0 <= number <= 1.0 else None


def parse_answers(payload: Any, questions: Sequence[Question]) -> Dict[str, Optional[Answer]]:
    """按题目名把回答对上。拒答、类型不对、选项不在题目里、概率越界的题都给 None；整体格式不对给全 None。"""
    wanted = {question.name: question for question in questions}
    result: Dict[str, Optional[Answer]] = {name: None for name in wanted}
    answers = payload.get("answers") if isinstance(payload, Mapping) else None
    if not isinstance(answers, list):
        return result
    for raw in answers:
        if not isinstance(raw, Mapping):
            continue
        name = raw.get("name")
        question = wanted.get(name) if isinstance(name, str) else None
        if question is None or result[question.name] is not None:
            continue
        if isinstance(question, Choice) and raw.get("type") == "choice":
            choice = raw.get("choice")
            if not isinstance(choice, str) or choice not in question.choices:
                continue
            spread: Dict[str, float] = {}
            for row in raw.get("probabilities") or []:
                if isinstance(row, Mapping) and isinstance(row.get("value"), str):
                    number = _number(row.get("probability"))
                    if number is not None:
                        spread[row["value"]] = number
            result[question.name] = Answer(question.name, choice=choice,
                                           probability=spread.get(choice, _number(raw.get("confidence"))),
                                           probabilities=spread)
        elif isinstance(question, Predicate) and raw.get("type") == "predicate":
            number = _number(raw.get("probability"))
            if number is not None:
                result[question.name] = Answer(question.name, probability=number)
    return result


class DecisionsClient:
    """OpenAI Decisions API（``POST {base}/decisions``）。base 是登记的端点地址，通常以 ``/v1`` 结尾。"""

    def __init__(self, base_url: str, api_key: str, model: str, *, timeout: float = TIMEOUT_SECONDS) -> None:
        self.base_url, self.api_key, self.model, self.timeout = base_url.rstrip("/"), api_key, model, timeout

    def _url(self) -> str:
        return f"{self.base_url}/decisions"

    async def _post(self, body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        import aiohttp
        from urllib.parse import urlsplit

        from src.llm.providers import cleartext_loopback_base, local_model_endpoint, require_model_transport

        require_model_transport(self.base_url, self.api_key)
        direct = cleartext_loopback_base(self.base_url)
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        if direct and direct != self.base_url:
            headers["Host"] = urlsplit(self.base_url).netloc
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        # 读服务环境里的代理（trust_env=True）：常开的电脑上 api.openai.com 只能经代理到达，直连会超时
        # （2026-11-30 在 97 上实测）；登记在 NO_PROXY 里的端点（如中转站）照旧直连。
        async with aiohttp.ClientSession(timeout=timeout, trust_env=not local_model_endpoint(self.base_url)) as session:
            url = f"{direct}/decisions" if direct else self._url()
            async with session.post(url, json=body, headers=headers, allow_redirects=False) as response:
                if response.status != 200:
                    logger.info("决策模型返回 %s，回到规则结果", response.status)
                    return None
                data = await response.json(content_type=None)
                return data if isinstance(data, dict) else None

    async def decide(self, input_text: str, questions: Sequence[Question]) -> Optional[Dict[str, Optional[Answer]]]:
        """问一次。不重试；失败返回 None。输入超过上限时不截断，直接不问（截断会让判断依据不完整）。"""
        if not questions or len(input_text) > MAX_INPUT_CHARS:
            return None
        body = {"model": self.model, "input": input_text, "questions": [_question(q) for q in questions]}
        try:
            data = await self._post(body)
        except Exception as error:  # noqa: BLE001 —— 网络、超时、解析失败一律回到规则，不影响调用方
            logger.info("决策模型没有给出回答：%s", type(error).__name__)
            return None
        if data is None:
            return None
        _record_usage(data, self.model)
        return parse_answers(data, questions)


def _record_usage(data: Mapping[str, Any], model: str) -> None:
    usage = data.get("usage")
    if not isinstance(usage, Mapping):
        return
    prompt = usage.get("input_tokens")
    if isinstance(prompt, bool) or not isinstance(prompt, int) or prompt < 0:
        return
    details = usage.get("input_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, Mapping) else 0
    try:
        from src.llm.usage_ledger import record
        record(prompt, 0, cached if isinstance(cached, int) and not isinstance(cached, bool) else 0,
               source=USAGE_SOURCE, model=model)
    except Exception:  # noqa: BLE001 —— 记账失败不影响判定本身
        logger.warning("决策模型的用量没能记账")


_saved_key_source: Optional[Callable[[str], Optional[str]]] = None


def set_saved_key_source(source: Optional[Callable[[str], Optional[str]]]) -> None:
    """宿主登记「这个家在 VortoOne 里存的 Decisions API 密钥」怎么读（这一层不反向导入宿主）。"""
    global _saved_key_source
    _saved_key_source = source


def configured_client(root: Optional[str] = None) -> Optional[DecisionsClient]:
    """模式打开，并且登记了 decide 角色或存了 Decisions 密钥才有；否则 None（调用方只用规则）。"""
    if mode() != SHADOW:
        return None
    from src.llm.providers import resolve
    target = resolve(ROLE)
    if target is not None:
        return DecisionsClient(target.provider.base_url, target.provider.api_key, target.model)
    if root is None or _saved_key_source is None:
        return None
    try:
        key = _saved_key_source(root)
    except Exception:  # noqa: BLE001 —— 读不出存的密钥：当作没有
        logger.warning("读不出存的 Decisions 密钥，只用规则")
        return None
    return DecisionsClient(OPENAI_BASE, key, OPENAI_MODEL) if key else None


def dumps_answers(answers: Optional[Mapping[str, Optional[Answer]]]) -> Optional[Dict[str, Any]]:
    """把回答整理成能写进影子记录的样子。"""
    if answers is None:
        return None
    return {name: None if answer is None else {"choice": answer.choice, "probability": answer.probability}
            for name, answer in answers.items()}


__all__ = ["Answer", "Choice", "DecisionsClient", "Predicate", "configured_client", "dumps_answers", "mode",
           "parse_answers"]
