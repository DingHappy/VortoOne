"""按**工序角色**选「端点 + 模型」——让一条流水线上的各道工序跑在不同厂商的模型上。

两种接法都支持，可以混用：

1. **全挂在自建 One API 中转站后面**：端点只有一个，角色之间只换模型名。最省事，也是默认——
   不配任何东西时整条链路的行为与从前**逐字节一致**。
2. **直连各家官方端点**：每个 provider 自带 base_url + api_key。跨厂商的"独立性"要靠它才真
   （`.env.example` 里那对 ANTHROPIC_* 从前一处都没接上，现在接在这儿）。

为什么值得分层——判据是**"这一步错了代价多大"**，不是"这一步简不简单"：
  · `decompose` 只跑一次、token 最少，但拆错了后面全白干 → 该用最强的，省它毫无意义；
  · `implement` 是烧钱大头，也最吃能力，换弱模型省下的钱会被重试吃回去（还让人多等几倍）；
  · `review`/`verify` 是**异厂商最有价值**的地方，而理由是独立性不是强弱：同一个模型自己审
    自己写的实现，会系统性漏掉自己的盲区——它实现时认为对的地方，审的时候还是认为对。

安全底线（有回归测试钉住）：**一个 provider 的 key 绝不外借**。声明了端点却没给 key 的
远程 provider 一律不可用；本机回环允许固定非秘密占位符，宁可回落默认也不把中转站的 key 发到另一家厂商的地址上。
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

logger = logging.getLogger(__name__)

DEFAULT_PROVIDER = "default"
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def custom_headers(value: str | None) -> tuple[tuple[str, str], ...]:
    """Normalize valid HTTP headers for one provider and its connection identity."""
    headers = {}
    for line in (value or "").split("\n"):
        name, sep, text = line.partition(":")
        name, text = name.strip().lower(), text.strip()
        if sep and _HEADER_NAME.fullmatch(name) and all(32 <= ord(char) < 127 or char == "\t" for char in text):
            headers[name] = text
    return tuple(sorted(headers.items()))


@dataclass(frozen=True)
class ProviderSpec:
    """一个可用的模型端点。api_key 为有效凭据或本机固定占位符；为空表示不可用。"""

    name: str
    base_url: str
    api_key: str = field(repr=False)
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    desktop_choice: str = ""

    @property
    def usable(self) -> bool:
        return bool(self.base_url.strip() and self.api_key.strip() and
                    model_transport_allowed(self.base_url, self.api_key, self.headers))


@dataclass(frozen=True)
class RoleTarget:
    """某个工序角色最终要用的端点 + 模型。"""

    role: str
    provider: ProviderSpec
    model: str


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


LOCAL_MODEL_PLACEHOLDER = "not-required"
INSECURE_MODEL_TRANSPORT = "发送模型密钥或自定义请求头需要 HTTPS，只有本机回环地址可以使用 HTTP。"


class InsecureModelTransport(ValueError):
    """A model request would send credentials over an insecure connection."""


def model_transport_allowed(base_url: str, api_key: str, headers=()) -> bool:
    try:
        parsed = urlsplit(base_url)
        if (not parsed.hostname or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.port == 0):
            return False
        return parsed.scheme == "https" or (parsed.scheme == "http" and (
            local_model_endpoint(base_url) or (not headers and api_key.strip() in ("", LOCAL_MODEL_PLACEHOLDER))))
    except ValueError:
        return False


def require_model_transport(base_url: str, api_key: str, headers=()) -> None:
    if not model_transport_allowed(base_url, api_key, headers):
        raise InsecureModelTransport(INSECURE_MODEL_TRANSPORT)


def local_model_endpoint(base_url: str) -> bool:
    """Use the established transport for a loopback model that supplies its own key."""
    try:
        parsed = urlsplit(base_url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.port == 0):
            return False
        return parsed.hostname == "localhost" or ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


def keyless_loopback_base(base_url: str) -> str | None:
    """Validate the configured address and replace the localhost alias before dialing."""
    if not base_url or len(base_url) > 2048 or any(
        char.isspace() or ord(char) < 33 or ord(char) == 127 or char in "?#\\%" for char in base_url
    ):
        return None
    try:
        parsed = urlsplit(base_url)
        host = parsed.hostname
        port = parsed.port
        authority = host if port is None else f"{host}:{port}"
        if (parsed.scheme not in ("http", "https") or host not in ("127.0.0.1", "localhost")
                or port == 0 or parsed.netloc.lower() != authority):
            return None
        if host == "127.0.0.1":
            return base_url
        loopback = "127.0.0.1" if port is None else f"127.0.0.1:{port}"
        return urlunsplit((parsed.scheme, loopback, parsed.path, "", ""))
    except ValueError:
        return None


def direct_keyless_endpoint(base_url: str) -> bool:
    return keyless_loopback_base(base_url) is not None


def cleartext_loopback_base(base_url: str) -> str | None:
    """Pin allowed HTTP localhost traffic to the literal loopback address."""
    if not local_model_endpoint(base_url):
        return None
    parsed = urlsplit(base_url)
    if parsed.scheme != "http":
        return None
    if parsed.hostname != "localhost":
        return base_url
    port = parsed.port
    authority = "127.0.0.1" if port is None else f"127.0.0.1:{port}"
    return urlunsplit((parsed.scheme, authority, parsed.path, "", ""))


def default_chat_ready() -> bool:
    """A key, or a directly configured local OpenAI-compatible chat model."""
    from src.llm import endpoints
    with endpoints.LOCK:
        key = _env("OPENAI_API_KEY")
        if key:
            from src.llm.client import DEFAULT_LLM_BASE_URL

            return model_transport_allowed(_env("OPENAI_API_BASE") or DEFAULT_LLM_BASE_URL, key,
                                           os.getenv("OPENAI_CUSTOM_HEADERS"))
        model = _env("DEFAULT_MODEL") or _env("OPENAI_MODEL")
        valid_model = 0 < len(model) <= 256 and all(ord(char) >= 32 and ord(char) != 127 for char in model)
        return (valid_model and not _env("OPENAI_CUSTOM_HEADERS")
                and direct_keyless_endpoint(_env("OPENAI_API_BASE")))


def _provider_key(base_url: str, api_key: str) -> str:
    """Non-secret SDK placeholder only for loopback; never borrow the default key."""
    return api_key or (LOCAL_MODEL_PLACEHOLDER if direct_keyless_endpoint(base_url) else "")


def providers() -> Dict[str, ProviderSpec]:
    """当前可见的端点表。`default` 恒在（即主 OPENAI_API_BASE/KEY，通常就是你的 One API）。

    另外两种登记方式：
      · `ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN` → 自动登记成 `anthropic`（沿用既有变量名）；
      · `VORTOONE_PROVIDER_<NAME>_BASE` + `_KEY` → 登记成 `<name>`（小写），想加几家加几家。
    """
    from src.llm import endpoints

    with endpoints.LOCK:                  # 地址和 key 成对读：所有者可能正在换端点
        return _providers()


def _providers() -> Dict[str, ProviderSpec]:
    from src.llm.client import DEFAULT_LLM_BASE_URL

    default_base = _env("OPENAI_API_BASE") or DEFAULT_LLM_BASE_URL
    out: Dict[str, ProviderSpec] = {
        DEFAULT_PROVIDER: ProviderSpec(
            DEFAULT_PROVIDER,
            default_base,
            _provider_key(default_base, _env("OPENAI_API_KEY")),
            custom_headers(os.getenv("OPENAI_CUSTOM_HEADERS")),
        )
    }
    anthropic_base, anthropic_key = _env("ANTHROPIC_BASE_URL"), _env("ANTHROPIC_AUTH_TOKEN")
    if anthropic_base and anthropic_key:
        out["anthropic"] = ProviderSpec("anthropic", anthropic_base, anthropic_key)
    prefix, suffix = "VORTOONE_PROVIDER_", "_BASE"
    for key in os.environ:
        if not (key.startswith(prefix) and key.endswith(suffix)):
            continue
        name = key[len(prefix):-len(suffix)].lower()
        if not name:
            continue
        base = _env(key)
        api_key = _env(f"{prefix}{name.upper()}_KEY")
        out[name] = ProviderSpec(name, base, _provider_key(base, api_key))
    return out


def parse_role_models(raw: str) -> Dict[str, Tuple[Optional[str], str]]:
    """解析 `role=model` / `role=provider:model` 列表（逗号分隔）→ {role: (provider|None, model)}。

    纯函数、不读环境：将来换成从文件读同样能喂进来。无法解析的条目**跳过并记一条日志**，
    不让一处笔误把整张表打翻（静默吞掉才是这仓最恨的那种坏）。
    """
    out: Dict[str, Tuple[Optional[str], str]] = {}
    for item in (raw or "").split(","):
        item = item.strip()
        if not item:
            continue
        role, sep, target = item.partition("=")
        role, target = role.strip().lower(), target.strip()
        if not sep or not role or not target:
            logger.warning("模型角色表里这条看不懂，已跳过：%r（要 role=model 或 role=provider:model）",
                           item)
            continue
        provider, psep, model = target.partition(":")
        if psep and provider.strip() and model.strip():
            out[role] = (provider.strip().lower(), model.strip())
        else:
            out[role] = (None, target)
    return out


def role_models() -> Dict[str, Tuple[Optional[str], str]]:
    """env `VORTOONE_MODEL_ROLES` 里声明的角色表。没配 = 空表 = 全走默认。"""
    return parse_role_models(_env("VORTOONE_MODEL_ROLES"))


def resolve(role: str) -> Optional[RoleTarget]:
    """这个角色该用哪个端点 + 哪个模型。没配 / 配错 → None，调用方沿用默认（零行为变化）。

    配错一律**回落默认并记警告**，不抛异常：模型路由是优化项，不该让一处拼错把整条流水线打死。
    """
    want = role_models().get((role or "").strip().lower())
    if want is None:
        return None
    provider_name, model = want
    table = providers()
    spec = table.get(provider_name or DEFAULT_PROVIDER)
    if spec is None:
        logger.warning("角色 %s 指定了没登记的端点 %s（已登记：%s），回落默认端点",
                       role, provider_name, ", ".join(sorted(table)))
        return None
    if not spec.usable:
        # 这里**绝不**拿 default 的 key 去补：把中转站的 key 发到另一家厂商的地址上是真事故。
        logger.warning("角色 %s 指定的端点 %s 没有可用凭据（base_url/api_key 缺一），回落默认端点——"
                       "不会借用其他端点的 key", role, spec.name)
        return None
    return RoleTarget(role=(role or "").strip().lower(), provider=spec, model=model)


_cache: Dict[Tuple[ProviderSpec, str], Any] = {}


def client_for_role(role: str) -> Optional[Any]:
    """角色专属 LLMClient（按端点+模型缓存，复用连接池）。没配该角色返回 None。

    返回 None 是**正常路径**：调用方照旧用自己的客户端，整条链路与从前一致。
    """
    target = resolve(role)
    if target is None:
        return None
    logger.info("工序 %s 走 %s 端点的 %s", target.role, target.provider.name, target.model)
    return _client(target.provider, target.model)


def _client(provider: ProviderSpec, model: str) -> Any:
    """按 (端点, 模型) 缓存客户端——同一目标复用同一个连接池。"""
    key = (provider, model)
    hit = _cache.get(key)
    if hit is not None:
        return hit
    from src.llm.client import LLMClient, LLMConfig

    client = LLMClient(LLMConfig(
        base_url=provider.base_url, api_key=provider.api_key, model=model,
        custom_headers=provider.headers, desktop_choice=provider.desktop_choice))
    _cache[key] = client
    return client


def _custom_spec(spec: str) -> str:
    """新版界面里端点模型的写法 ``custom:<密钥 id>:<模型>`` → 登记的供应商写法 ``cred_<id>:<模型>``。

    密钥 id 是 ``cred-`` 加 12 位十六进制（见 web/app_credentials.py），登记成 ``VORTOONE_PROVIDER_CRED_<ID>``。
    别的写法原样返回。"""
    head, sep, rest = (spec or "").partition(":")
    if sep and head.strip().lower() == "custom":
        credential, sep2, model = rest.partition(":")
        credential = credential.strip().lower()
        if sep2 and credential.startswith("cred-") and len(credential) == 17 and model.strip():
            return f"cred_{credential[5:]}:{model.strip()}"
    return spec


def client_for_spec(spec: str) -> Optional[Any]:
    """给一条**显式**的 `provider:model` 造客户端（`.vortoone/agents/*.md` 的 `model:` 用）。

    不带 provider 前缀（只写模型名）返回 None——那种情况调用方用 `set_model()` 就够了，端点不变。
    端点没登记/没凭据同样返回 None 并记警告，绝不借别家的 key。
    """
    from src.llm import desktop_models
    if desktop_models.is_desktop_choice(spec):
        desktop_target = chat_target(spec)
        return _client(*desktop_target) if desktop_target is not None else None
    provider_name, sep, model = _custom_spec(spec).partition(":")
    provider_name, model = provider_name.strip().lower(), model.strip()
    if not sep or not provider_name or not model:
        return None
    table = providers()
    target = table.get(provider_name)
    if target is None or not target.usable:
        logger.warning("角色模型 %r 指定的端点不可用（未登记或缺凭据），回落默认端点——"
                       "不会借用其他端点的 key", spec)
        return None
    return _client(target, model)


def chat_target(spec: str) -> Optional[Tuple[ProviderSpec, str]]:
    """聊天里选的 `供应商:模型` → (端点, 模型)。只认已登记且有凭据的**非默认**供应商。

    不是这种形状（或供应商没登记）返回 None，调用方把整串当默认端点上的模型名——
    有些模型名本身就带冒号（如 `qwen2.5:7b`），不能见冒号就拆。
    """
    from src.llm import desktop_models
    if desktop_models.is_desktop_choice(spec):
        profile = desktop_models.resolve(spec)
        if profile is None:
            return None
        key = _provider_key(profile.base_url, profile.api_key)
        return ProviderSpec(
            profile.choice, profile.base_url, key, custom_headers(profile.custom_headers), profile.choice,
        ), profile.model
    provider_name, sep, model = _custom_spec(spec).partition(":")
    provider_name, model = provider_name.strip().lower(), model.strip()
    if not sep or not model or provider_name in ("", DEFAULT_PROVIDER):
        return None
    target = providers().get(provider_name)
    if target is None or not target.usable:
        return None
    return target, model


def describe_roles() -> str:
    """一行人话：当前各工序分别跑在哪。给 doctor / 启动日志用，也便于真机核对。"""
    table = role_models()
    if not table:
        return "模型分层未启用（所有工序走默认模型）"
    parts = []
    for role in sorted(table):
        target = resolve(role)
        if target is None:
            parts.append(f"{role}=默认（配置未生效，见日志）")
        else:
            parts.append(f"{role}={target.provider.name}:{target.model}")
    return "；".join(parts)


def request_target_view(client) -> dict:
    """Non-secret selected request target; never proof of a provider response or weights."""
    from src.memory.write_policy import redact_secret_like
    config = getattr(client, "config", None)
    if client is None:
        from src.llm.client import LLMConfig
        return {"provider": "default", "model": LLMConfig().model, "evidence": "selected_request_target"}
    base = getattr(config, "base_url", None)
    provider = next((name for name, spec in providers().items()
                     if spec.base_url == base and spec.api_key == getattr(config, "api_key", None)), "injected")
    model = redact_secret_like(str(getattr(config, "model", "") or ""))[0][:160]
    return {"provider": provider, "model": model, "evidence": "selected_request_target"}


def reset_cache() -> None:
    """清掉客户端缓存（测试用，或改了 env 想让新配置立刻生效）。"""
    _cache.clear()


def configured_worker_targets() -> dict:
    """Bounded, non-secret candidates; configuration is not tool capability proof.

    No clients or requests. The assessor-only role does not make a worker candidate.
    Match the identity used by request_target_view, including endpoint aliases.
    """
    from types import SimpleNamespace
    from src.llm.client import LLMConfig
    from src.llm.routing import model_choices, routing_tiers
    table = providers()
    defaults = model_choices()
    selections = [(DEFAULT_PROVIDER, LLMConfig().model)]
    selections += [(DEFAULT_PROVIDER, model) for model in sorted(defaults)]
    for model in routing_tiers().values():
        routed = chat_target(model) if model not in defaults else None
        selections.append((routed[0].name, routed[1]) if routed else (DEFAULT_PROVIDER, model))
    for role in sorted(role_models()):
        if role == "assess":
            continue
        target = resolve(role)
        if target:
            selections.append((target.provider.name, target.model))
    unique = {}
    for provider, model in selections:
        spec = table.get(provider)
        if not spec or not (spec.usable or local_model_endpoint(spec.base_url)) or not model:
            continue
        view = request_target_view(SimpleNamespace(config=SimpleNamespace(
            base_url=spec.base_url, api_key=spec.api_key, model=model)))
        unique[(view["provider"], view["model"])] = {"provider": view["provider"], "model": view["model"]}
    return {"targets": [unique[key] for key in sorted(unique)][:64], "truncated": len(unique) > 64,
            "evidence": "configured_not_tool_verified"}
