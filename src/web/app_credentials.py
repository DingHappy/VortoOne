"""新版界面里的「AI 密钥」：所有者自己加的模型端点（OpenAI 兼容），以及服务配置里的那一个。

- 存在 ``.vortoone/model_credentials.json``（0600）；密钥从不回给界面，只回末 4 位。
- 每个有效的端点登记成一个供应商（``VORTOONE_PROVIDER_<ID>_BASE/_KEY``，见 ``llm/providers.py``），
  agent 的模型写成 ``custom:<密钥 id>:<模型>`` 就走这个端点；key 只跟着自己的端点走，不借给别家。
  这些环境变量在子进程里会被剥掉（``sandbox/policy.py``）。
- 设为默认：这个家默认的模型端点换成它（主助理和没选模型的 agent 都用它），原来服务配置里的
  ``OPENAI_API_BASE/KEY``、``DEFAULT_MODEL`` 记下来，取消默认或删掉它时换回去。
- 服务配置里的那一个（``.env``）列成只读的一行 ``server``：改它要去服务的配置里改。
- 现在只接 OpenAI 兼容的端点：各家官方的 key 请按「自定义端点」填它们的 OpenAI 兼容地址；
  Anthropic Messages 格式的端点本服务的模型客户端不会说，如实拒绝。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.utils.state_dir import state_dir

_FILE = "model_credentials.json"
_LOCK = threading.RLock()
SERVER_ID = "server"
_ENV_PREFIX = "VORTOONE_PROVIDER_"
_ENV_TAG = "CRED_"                  # 只动自己登记的那些，不碰主人自己在 .env 里登记的供应商
_ID = re.compile(r"cred-[0-9a-f]{12}")
MAX_MODELS, MAX_LABEL, MAX_KEY, MAX_URL = 50, 80, 400, 300
CHECK_TIMEOUT = 20.0
# 服务配置里原来的默认端点：设为默认前记下，换回去时用。None 表示还没换过。
_SERVER_ENV: Optional[Dict[str, Optional[str]]] = None
_DEFAULT_KEYS = ("OPENAI_API_BASE", "OPENAI_API_KEY", "DEFAULT_MODEL", "OPENAI_CUSTOM_HEADERS")
DesktopProbeTarget = tuple[str, str, str, tuple[tuple[str, str], ...]]
_DESKTOP_PROBE_TTL = 120.0
_DESKTOP_PROBE_LOCK = threading.Lock()
_desktop_probe_receipt: tuple[bytes, float] | None = None


class CredentialError(ValueError):
    """界面上要说明的拒绝：code 给界面分辨，消息给人看。"""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.status = code, status


def _path(root: str) -> Path:
    return state_dir(root) / _FILE


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read(root: str) -> Dict[str, Any]:
    from src.utils import secret_box
    try:
        data = secret_box.read_json(_path(root))
    except secret_box.SecretBoxError as error:
        raise CredentialError("credentials.locked", f"AI 密钥记录是加密的，现在解不开（{error}），没有改动",
                              409) from error
    except (OSError, ValueError) as error:
        raise CredentialError("credentials.unreadable", "AI 密钥记录读不出来，没有改动", 409) from error
    if data is None:
        return {"credentials": [], "default": None}
    if not isinstance(data, dict) or not isinstance(data.get("credentials"), list):
        raise CredentialError("credentials.unreadable", "AI 密钥记录格式不对，没有改动", 409)
    return data


def _write(root: str, data: Dict[str, Any]) -> None:
    """0600、原子替换；配了主密钥就加密（docs/CREDENTIAL_ENCRYPTION.md）。"""
    from src.utils import secret_box
    try:
        secret_box.write_json(_path(root), data)
    except secret_box.SecretBoxError as error:
        raise CredentialError("credentials.locked", f"AI 密钥记录是加密的，现在解不开（{error}），没有改动",
                              409) from error


# ── 校验 ─────────────────────────────────────────────────────────────────────

def _text(value: Any, label: str, limit: int, *, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise CredentialError("invalid", f"{label}要填，且不超过 {limit} 个字")
    return value.strip()


def _base_url(value: Any, limit: int = MAX_URL) -> str:
    text = _text(value, "地址", limit)
    from urllib.parse import urlsplit
    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password \
            or parsed.query or parsed.fragment:
        raise CredentialError("invalid", "地址要是 http(s)://主机/路径 的形式，不能带账号、参数")
    return text.rstrip("/")


def _style(value: Any) -> str:
    if value != "openai":
        raise CredentialError("endpoint.style_unsupported",
                              "现在只接 OpenAI 兼容的端点（Chat Completions）；Anthropic Messages 格式的还不支持")
    return "openai"


def _prices(value: Any) -> Optional[Dict[str, float]]:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"input", "output", "cacheRead", "cacheWrite"} \
            or not {"input", "output"} <= set(value):
        raise CredentialError("invalid", "价格要有输入和输出（每百万 token 美元）")
    out = {}
    for key, number in value.items():
        if type(number) not in (int, float) or not 0 <= number <= 10000:
            raise CredentialError("invalid", "价格要是 0～10000 之间的数")
        out[key] = float(number)
    return out


def _models(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, list) or not value or len(value) > MAX_MODELS:
        raise CredentialError("invalid", f"至少选一个模型，最多 {MAX_MODELS} 个")
    rows, seen = [], set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"id", "label", "prices", "check"}:
            raise CredentialError("invalid", "模型只能有 id、名字和价格")
        model = _text(item.get("id"), "模型 id", 160)
        if model in seen or ":" in model and model.startswith("custom:"):
            raise CredentialError("invalid", "模型 id 不能重复")
        seen.add(model)
        row: Dict[str, Any] = {"id": model}
        label = _text(item.get("label"), "模型名字", MAX_LABEL, required=False)
        if label:
            row["label"] = label
        prices = _prices(item.get("prices"))
        if prices is not None:
            row["prices"] = prices
        rows.append(row)
    return rows


def _key(value: Any) -> str:
    key = _text(value, "密钥", MAX_KEY)
    if any(ch.isspace() for ch in key):
        raise CredentialError("invalid", "密钥里不能有空格或换行")
    return key


# ── 和端点说话 ───────────────────────────────────────────────────────────────

def _headers(key: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {key}"} if key else {}


def _require_transport(base: str, key: str) -> None:
    from src.llm.providers import InsecureModelTransport, require_model_transport

    try:
        require_model_transport(base, key)
    except InsecureModelTransport as error:
        raise CredentialError("endpoint.insecure_transport", str(error)) from None


def _model_http_request(
    base: str, key: str, custom: tuple[tuple[str, str], ...] = (), *, keyless: bool = False,
) -> tuple[str, dict[str, str], dict[str, str]]:
    from urllib.parse import urlsplit

    from src.llm.providers import cleartext_loopback_base, keyless_loopback_base, require_model_transport

    require_model_transport(base, key, custom)
    direct = (keyless_loopback_base(base) if keyless else None) or cleartext_loopback_base(base)
    headers = _headers(key)
    if custom:
        headers = {**{name.lower(): value for name, value in headers.items()}, **dict(custom)}
    extensions = {}
    if direct and direct != base:
        original = urlsplit(base)
        headers.pop("host", None)
        headers["Host"] = original.netloc
        if original.scheme == "https" and original.hostname:
            extensions["sni_hostname"] = original.hostname
    return direct or base, headers, extensions


async def list_models(base_url: str, key: str) -> Tuple[List[Dict[str, str]], str]:
    """（模型列表, 错误）。端点不给列表就如实说没有。"""
    import httpx
    from src.llm.providers import InsecureModelTransport, local_model_endpoint

    try:
        base, headers, extensions = _model_http_request(base_url, key)
        async with httpx.AsyncClient(timeout=CHECK_TIMEOUT, follow_redirects=False,
                                    trust_env=not local_model_endpoint(base_url)) as client:
            response = await client.get(f"{base}/models", headers=headers, extensions=extensions)
        if response.is_redirect:
            return [], "端点返回了重定向，请填写实际的服务地址。"
        if response.status_code >= 400:
            return [], f"端点回了 {response.status_code}"
        data = response.json()
    except InsecureModelTransport as error:
        return [], str(error)
    except (httpx.HTTPError, ValueError) as error:
        return [], f"连不上这个端点：{type(error).__name__}"
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return [], "端点没有给出模型列表"
    models = []
    for item in items[:200]:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
            models.append({"id": item["id"].strip()[:160]})
    return models, "" if models else "端点没有列出模型"


_PROBE_TOOL = {"type": "function", "function": {
    "name": "report_ready", "description": "Report that you are ready.",
    "parameters": {"type": "object", "properties": {"ready": {"type": "boolean"}}, "required": ["ready"]}}}


def desktop_model_probe_target() -> DesktopProbeTarget | None:
    """Read the active Desktop default as one snapshot, including a keyless local address."""
    from src.llm import endpoints
    from src.llm.client import LLMConfig
    from src.llm.providers import custom_headers, default_chat_ready, keyless_loopback_base, require_model_transport

    with endpoints.LOCK:
        config = LLMConfig()
        key = os.getenv("OPENAI_API_KEY", "").strip()
        headers = custom_headers(os.getenv("OPENAI_CUSTOM_HEADERS"))
        require_model_transport(config.base_url, key, headers)
        if not default_chat_ready():
            return None
        base = _base_url(config.base_url, limit=2048)
        model = config.model.strip()
        if not model:
            return None
        if not key and keyless_loopback_base(base) is None:
            return None
        return base, key, model, headers


def desktop_model_probe_candidate(base_url: str, key: str, model: str) -> DesktopProbeTarget:
    from src.llm.providers import keyless_loopback_base, require_model_transport

    base = _base_url(base_url, limit=2048)
    key = _text(key, "API Key", 16384, required=False)
    model = _text(model, "模型", 256)
    if any(char in key or char in model for char in "\r\n\x00") or (not key and keyless_loopback_base(base) is None):
        raise ValueError("Invalid Desktop model candidate")
    require_model_transport(base, key)
    return base, key, model, ()


def _desktop_probe_digest(target: DesktopProbeTarget) -> bytes:
    return hashlib.sha256(json.dumps(target, separators=(",", ":")).encode()).digest()


def remember_desktop_model_probe(target: DesktopProbeTarget) -> None:
    """Keep a short-lived result for the exact target, without retaining its key."""
    global _desktop_probe_receipt
    with _DESKTOP_PROBE_LOCK:
        _desktop_probe_receipt = (_desktop_probe_digest(target), time.monotonic() + _DESKTOP_PROBE_TTL)


def recent_desktop_model_probe(target: DesktopProbeTarget, *, consume: bool = False) -> bool:
    global _desktop_probe_receipt
    with _DESKTOP_PROBE_LOCK:
        if _desktop_probe_receipt is None:
            return False
        digest, expires = _desktop_probe_receipt
        if time.monotonic() >= expires:
            _desktop_probe_receipt = None
            return False
        if digest != _desktop_probe_digest(target):
            return False
        if consume:
            _desktop_probe_receipt = None
        return True


async def check_desktop_model(
    base_url: str, key: str, model: str, custom: tuple[tuple[str, str], ...] = (),
) -> str | None:
    """Test a short chat reply and return only a safe setup error code on failure."""
    from urllib.parse import urlsplit

    import httpx

    from src.llm.client import is_gemini_openai_base
    from src.llm.providers import InsecureModelTransport, local_model_endpoint

    original = urlsplit(base_url)
    if original.path.rstrip("/").endswith("/chat/completions"):
        return "setup_model_probe_endpoint"
    try:
        base, headers, extensions = _model_http_request(base_url, key, custom, keyless=not key)
    except InsecureModelTransport:
        return "setup_model_probe_insecure_transport"

    body: Dict[str, Any] = {"model": model, "messages": [
        {"role": "user", "content": "Reply with OK."},
    ]}
    # MiMo's completion budget includes thinking tokens. This probe only needs a short reply.
    if original.hostname in {"api.xiaomimimo.com", "token-plan-cn.xiaomimimo.com",
                             "token-plan-sgp.xiaomimimo.com", "token-plan-ams.xiaomimimo.com"}:
        body["max_completion_tokens"] = 128
        body["thinking"] = {"type": "disabled"}
    else:
        body["max_tokens"] = 2048 if is_gemini_openai_base(base_url) else 512
    try:
        async with httpx.AsyncClient(timeout=CHECK_TIMEOUT, follow_redirects=False,
                                    trust_env=not local_model_endpoint(base_url)) as client:
            response = await client.post(f"{base}/chat/completions", headers=headers,
                                         extensions=extensions, json=body)
        status = response.status_code
        if status in (401, 403):
            return "setup_model_probe_auth"
        if response.is_redirect or status == 404:
            return "setup_model_probe_endpoint"
        if status == 429:
            return "setup_model_probe_rate_limit"
        if response.is_server_error:
            return "setup_model_probe_unavailable"
        if response.is_success:
            choice = response.json()["choices"][0]
            content = choice["message"].get("content")
            if isinstance(content, str) and content.strip() and choice.get("finish_reason") != "content_filter":
                return None
    except httpx.TimeoutException:
        return "setup_model_probe_timeout"
    except httpx.HTTPError:
        return "setup_model_probe_network"
    except httpx.InvalidURL:
        return "setup_model_probe_endpoint"
    except (ValueError, AttributeError, IndexError, KeyError, TypeError):
        pass
    return "setup_model_probe_failed"


async def check_model(base_url: str, key: str, model: str, *, trust_env: bool = True) -> Dict[str, Any]:
    """一次真的小调用：调了工具 ok，只说话 no_tools，出错 failed（带端点的原话）。agent 靠调工具干活。"""
    import httpx

    from src.llm.client import is_gemini_openai_base
    from src.llm.providers import InsecureModelTransport, local_model_endpoint

    # Gemini counts thinking tokens inside the completion budget.
    body = {"model": model, "max_tokens": 2048 if is_gemini_openai_base(base_url) else 32, "tools": [_PROBE_TOOL],
            "messages": [{"role": "user", "content": "Call report_ready with ready=true."}]}
    try:
        base, headers, extensions = _model_http_request(base_url, key)
        async with httpx.AsyncClient(timeout=CHECK_TIMEOUT, follow_redirects=False,
                                    trust_env=trust_env and not local_model_endpoint(base_url)) as client:
            response = await client.post(f"{base}/chat/completions", headers=headers, extensions=extensions, json=body)
        if response.is_redirect:
            return {"model": model, "check": "failed", "error": "端点返回了重定向，请填写实际的服务地址。"}
        if response.status_code >= 400:
            detail = response.text[:200].strip()
            return {"model": model, "check": "failed", "error": f"{response.status_code} {detail}".strip()}
        data = response.json()
        message = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
        if message.get("tool_calls"):
            return {"model": model, "check": "ok"}
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return {"model": model, "check": "no_tools"}
    except InsecureModelTransport as error:
        return {"model": model, "check": "failed", "error": str(error)}
    except (httpx.HTTPError, ValueError, AttributeError, IndexError, TypeError) as error:
        return {"model": model, "check": "failed", "error": f"调用失败：{type(error).__name__}"}
    return {"model": model, "check": "failed", "error": "端点未返回模型回复"}


# ── 视图 ─────────────────────────────────────────────────────────────────────

def _hint(key: str) -> str:
    return key[-4:] if len(key) >= 8 else ""


def _server() -> Optional[Dict[str, Any]]:
    """服务配置里的那一个：有 key 才列。设为默认换过之后，列的是原来那份。"""
    env = _SERVER_ENV if _SERVER_ENV is not None else {k: os.getenv(k) for k in _DEFAULT_KEYS}
    key = (env.get("OPENAI_API_KEY") or "").strip()
    if not key:
        return None
    from src.llm.client import DEFAULT_LLM_BASE_URL
    base = (env.get("OPENAI_API_BASE") or DEFAULT_LLM_BASE_URL).rstrip("/")
    model = (env.get("DEFAULT_MODEL") or os.getenv("OPENAI_MODEL") or "").strip()
    return {"id": SERVER_ID, "provider": "custom", "label": "服务配置的模型", "key": key,
            "endpoint": {"style": "openai", "baseURL": base, "models": [{"id": model}] if model else []},
            "createdAt": datetime.fromtimestamp(0, timezone.utc).isoformat(), "revokedAt": None, "server": True}


def _view(item: Dict[str, Any], used_by: List[Dict[str, str]]) -> Dict[str, Any]:
    from src.web.app_views import _iso
    return {"id": item["id"], "provider": "custom", "label": item["label"], "keyHint": _hint(item["key"]),
            "workspaceIdHint": None,
            "endpoint": {"style": "openai", "baseURL": item["endpoint"]["baseURL"],
                         "models": [dict(m) for m in item["endpoint"]["models"]]},
            "usedBy": used_by, "copies": 0, "createdAt": _iso(item["createdAt"]),
            "revokedAt": _iso(item["revokedAt"]) if item.get("revokedAt") else None}


def _used_by(root: str, credential_id: str) -> List[Dict[str, str]]:
    """哪些 agent 的模型写的是这个端点上的（custom:<id>:…）。主助理用默认的那个，不在这里列。"""
    from src.web import app_views as views
    prefix = f"custom:{credential_id}:"
    return [{"id": a["id"], "name": a["name"]} for a in views.agents(root) if str(a.get("model") or "").startswith(prefix)]


def in_use(root: str, credential_id: str) -> bool:
    """这把密钥现在有没有人在用：服务配置那一行、默认的（主助理和没单独选的都走它），或者有 agent 的模型写着它。

    ADR-039 第 2 步第 4 批：在用的密钥换 key、改模型、删，会把正在发生的对话（包括所有者私聊里的）
    送到另一个账号或断掉，只有所有者能做；管理员只管还没人用的。"""
    if credential_id == SERVER_ID:
        return True
    with _LOCK:
        data = _read(root)
    return data.get("default") == credential_id or bool(_used_by(root, credential_id))


def listing(root: str) -> List[Dict[str, Any]]:
    with _LOCK:
        data = _read(root)
    rows = [_view(item, _used_by(root, item["id"])) for item in data["credentials"]]
    server = _server()
    if server is not None:
        rows.insert(0, _view(server, []))
    return rows


def endpoint_credentials(root: str) -> List[Tuple[str, str, str, str]]:
    """Internal endpoint references for runtime integrations. Never serialize the returned keys."""
    with _LOCK:
        items = _read(root)["credentials"]
    endpoints = []
    for item in items:
        if not isinstance(item, dict) or not _active(item):
            continue
        endpoint = item.get("endpoint")
        if not isinstance(endpoint, dict):
            continue
        identity, label, base, key = item.get("id"), item.get("label"), endpoint.get("baseURL"), item.get("key")
        if isinstance(identity, str) and isinstance(label, str) and isinstance(base, str) and isinstance(key, str):
            endpoints.append((identity, label, base, key))
    return endpoints


def decisions_backup_key(root: str) -> str | None:
    with _LOCK:
        key = _read(root).get("decisionsBackupKey")
    return key if isinstance(key, str) and key else None


def set_decisions_backup(root: str, body: Dict[str, Any]) -> Dict[str, bool]:
    if set(body) != {"apiKey"}:
        raise CredentialError("invalid", "请提供 OpenAI Decisions API 密钥，或清除现有密钥")
    key = None if body["apiKey"] is None else _text(body["apiKey"], "API 密钥", MAX_KEY)
    if key is not None and any(not 33 <= ord(char) <= 126 for char in key):
        raise CredentialError("invalid", "API 密钥不能包含空格或不可见字符")
    with _LOCK:
        data = _read(root)
        if data.get("decisionsBackupKey") == key:
            return {"configured": key is not None}
        if key is None:
            data.pop("decisionsBackupKey", None)
        else:
            data["decisionsBackupKey"] = key
        try:
            _write(root, data)
        except OSError as error:
            raise CredentialError("unavailable", "暂时无法保存备用模型配置", 503) from error
    return {"configured": key is not None}


def _find(data: Dict[str, Any], credential_id: str) -> Dict[str, Any]:
    if credential_id == SERVER_ID:
        raise CredentialError("credential.server", "这是服务配置里的模型，要在服务的配置（.env）里改", 409)
    item = next((x for x in data["credentials"] if x["id"] == credential_id), None)
    if item is None:
        raise CredentialError("not_found", "没有这个 AI 密钥", 404)
    return item


def _active(item: Dict[str, Any]) -> bool:
    return not item.get("revokedAt")


def best_model(models: List[Dict[str, Any]]) -> Optional[str]:
    """和界面同一个挑法：调过工具的优先，没测过的其次，只会说话的再次，失败的最后。"""
    rank = {"ok": 0, None: 1, "no_tools": 2, "failed": 3}
    ordered = sorted(models, key=lambda m: rank.get(m.get("check"), 1))
    return ordered[0]["id"] if ordered else None


# ── 让它真的生效 ─────────────────────────────────────────────────────────────

def _env_name(credential_id: str) -> str:
    return _ENV_PREFIX + _ENV_TAG + credential_id[5:].upper()


def provider_name(credential_id: str) -> str:
    """登记成的供应商名（llm/providers 把环境变量里的名字转小写）。"""
    return (_ENV_TAG + credential_id[5:]).lower()


def _registered() -> Dict[str, Tuple[str, str]]:
    """进程环境里现在登记着的端点：名字 → （地址, key）。"""
    names = [k[:-5] for k in os.environ if k.startswith(_ENV_PREFIX + _ENV_TAG) and k.endswith("_BASE")]
    return {name: (os.environ[name + "_BASE"], os.environ.get(name + "_KEY", "")) for name in names}


def apply(root: str, *, refresh_desktop: bool = False) -> None:
    """把记录里的端点登记进进程环境：每个有效的一个供应商；默认的那个换掉服务的默认端点。"""
    global _SERVER_ENV
    from src.llm import desktop_models, endpoints, spending_cap
    from src.llm.providers import LOCAL_MODEL_PLACEHOLDER
    spending_cap.set_price_root(root)
    with _LOCK, endpoints.LOCK:     # 整批一起改：任何客户端都读不到「新地址 + 旧 key」
        try:
            data = _read(root)
        except CredentialError:
            if refresh_desktop:
                raise
            return              # 读不出来就保持现状，不拿半份记录去改模型端点
        default_before = tuple(os.environ.get(k) for k in _DEFAULT_KEYS)
        old_local_models = ()
        if refresh_desktop:
            _, old_local_models = desktop_models.saved()
            local_default, local_models = desktop_models.refresh()
            if local_default is None:
                raise CredentialError("invalid", "无法读取新保存的模型配置")
            local_env = dict(zip(_DEFAULT_KEYS, (
                local_default.base_url, local_default.api_key, local_default.model, local_default.custom_headers,
            )))
            if _SERVER_ENV is None:
                for key, value in local_env.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
            else:
                _SERVER_ENV = local_env
        else:
            _, local_models = desktop_models.saved()
        wanted = {}
        for item in data["credentials"]:
            if _active(item):
                wanted[_env_name(item["id"])] = item
        before = _registered()
        for name in [k for k in os.environ if k.startswith(_ENV_PREFIX + _ENV_TAG)]:
            if name.endswith("_BASE") and name[:-5] not in wanted or name.endswith("_KEY") and name[:-4] not in wanted:
                os.environ.pop(name, None)
        for name, item in wanted.items():
            os.environ[name + "_BASE"] = item["endpoint"]["baseURL"]
            os.environ[name + "_KEY"] = item["key"]
        default = next((x for x in data["credentials"] if x["id"] == data.get("default") and _active(x)), None)
        if default is not None:
            if _SERVER_ENV is None:
                _SERVER_ENV = {k: os.environ.get(k) for k in _DEFAULT_KEYS}
            os.environ["OPENAI_API_BASE"] = default["endpoint"]["baseURL"]
            os.environ["OPENAI_API_KEY"] = default["key"]
            os.environ.pop("OPENAI_CUSTOM_HEADERS", None)
            model = best_model(default["endpoint"]["models"])
            if model:
                os.environ["DEFAULT_MODEL"] = model
        elif _SERVER_ENV is not None:
            for key, value in _SERVER_ENV.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            _SERVER_ENV = None
        after = _registered()
        active = (os.environ.get("OPENAI_API_BASE", ""), os.environ.get("OPENAI_API_KEY", ""))
        desktop_pairs = [(item.base_url, item.api_key or LOCAL_MODEL_PLACEHOLDER) for item in local_models]
        retired_desktop_pairs = [(item.base_url, item.api_key or LOCAL_MODEL_PLACEHOLDER) for item in old_local_models]
        endpoints.replaced([(pair, after.get(name)) for name, pair in before.items() if after.get(name) != pair]
                           + [(pair, None) for pair in retired_desktop_pairs if pair not in desktop_pairs],
                           [*after.values(), *desktop_pairs, active])
        if tuple(os.environ.get(k) for k in _DEFAULT_KEYS) != default_before:
            endpoints.default_changed()
    from src.llm.providers import reset_cache
    reset_cache()


# ── 改动 ─────────────────────────────────────────────────────────────────────

async def endpoint_models(body: Dict[str, Any]) -> Dict[str, Any]:
    _style(body.get("style"))
    base = _base_url(body.get("baseURL"))
    key = _key(body["apiKey"]) if body.get("apiKey") else ""
    _require_transport(base, key)
    models, error = await list_models(base, key)
    return {"baseURL": base, "models": models, **({"error": error} if error else {})}


async def add(root: str, body: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(body, dict) or set(body) - {"provider", "label", "apiKey", "workspaceId", "organizationId",
                                                  "projectId", "endpoint"}:
        raise CredentialError("invalid", "只能填供应商、名字、密钥和端点")
    if body.get("provider") != "custom":
        raise CredentialError("provider.unsupported",
                              "现在只接自定义端点：各家官方的 key 请选「自定义端点」，填它的 OpenAI 兼容地址和模型")
    if any(body.get(name) for name in ("workspaceId", "organizationId", "projectId")):
        raise CredentialError("invalid", "自定义端点不用填工作区、组织或项目")
    endpoint = body.get("endpoint")
    if not isinstance(endpoint, dict) or set(endpoint) - {"style", "baseURL", "models"}:
        raise CredentialError("invalid", "自定义端点要有格式、地址和模型")
    _style(endpoint.get("style"))
    base, models = _base_url(endpoint.get("baseURL")), _models(endpoint.get("models"))
    key, label = _key(body.get("apiKey")), _text(body.get("label"), "名字", MAX_LABEL)
    _require_transport(base, key)
    checks = [await check_model(base, key, m["id"]) for m in models]
    if all(c["check"] == "failed" for c in checks):
        raise CredentialError("credential.refused", "这个端点没接受这把密钥：" + (checks[0].get("error") or ""))
    for row, result in zip(models, checks):
        row["check"] = result["check"]
    with _LOCK:
        data = _read(root)
        same = next((x for x in data["credentials"] if _active(x) and x["key"] == key
                     and x["endpoint"]["baseURL"] == base), None)
        if same is not None:            # 同一把 key、同一个地址：更新那一个，不加副本
            same.update(label=label, endpoint={"style": "openai", "baseURL": base, "models": models})
            item, reused = same, True
        else:
            item = {"id": "cred-" + uuid.uuid4().hex[:12], "label": label, "key": key,
                    "endpoint": {"style": "openai", "baseURL": base, "models": models},
                    "createdAt": _now(), "revokedAt": None}
            data["credentials"].append(item)
            reused = False
        _write(root, data)
    apply(root)
    return {**_view(item, _used_by(root, item["id"])), "check": "ok" if any(c["check"] == "ok" for c in checks)
            else "unchecked", "reused": reused, "checks": checks}


async def set_models(root: str, credential_id: str, models_in: Any) -> Dict[str, Any]:
    with _LOCK:
        item = dict(_find(_read(root), credential_id))
    models = _models(models_in)
    _require_transport(item["endpoint"]["baseURL"], item["key"])
    checks = [await check_model(item["endpoint"]["baseURL"], item["key"], m["id"]) for m in models]
    for row, result in zip(models, checks):
        row["check"] = result["check"]
    with _LOCK:
        data = _read(root)
        current = _find(data, credential_id)
        if current["key"] != item["key"]:
            raise CredentialError("credential.changed", "测试期间密钥换过了，请再试一次", 409)
        current["endpoint"]["models"] = models
        _write(root, data)
    apply(root)
    return {"models": models, "checks": checks}


async def rotate(root: str, credential_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(body, dict) or set(body) - {"apiKey", "label"}:
        raise CredentialError("invalid", "只能换密钥和名字")
    key = _key(body.get("apiKey"))
    with _LOCK:
        item = dict(_find(_read(root), credential_id))
    model = best_model(item["endpoint"]["models"])
    _require_transport(item["endpoint"]["baseURL"], key)
    result = await check_model(item["endpoint"]["baseURL"], key, model) if model else {"check": "failed"}
    if result["check"] == "failed":
        raise CredentialError("credential.refused", "这个端点没接受新密钥：" + str(result.get("error") or ""))
    with _LOCK:
        data = _read(root)
        current = _find(data, credential_id)
        current["key"] = key
        if body.get("label"):
            current["label"] = _text(body["label"], "名字", MAX_LABEL)
        _write(root, data)
        view = _view(current, _used_by(root, credential_id))
    apply(root)
    return view


async def check(root: str, credential_id: str) -> Dict[str, str]:
    with _LOCK:
        data = _read(root)
        item = _server() if credential_id == SERVER_ID else dict(_find(data, credential_id))
    if item is None:
        raise CredentialError("not_found", "没有这个 AI 密钥", 404)
    model = best_model(item["endpoint"]["models"])
    if not model:
        return {"check": "unchecked"}
    result = await check_model(item["endpoint"]["baseURL"], item["key"], model)
    if result["check"] == "failed":
        raise CredentialError("credential.refused", "这个端点没接受这把密钥：" + str(result.get("error") or ""))
    return {"check": "ok" if result["check"] == "ok" else "unchecked"}


def make_default(root: str, credential_id: str) -> Dict[str, Any]:
    """设为默认。服务配置的那一行设为默认，就是换回服务配置。"""
    with _LOCK:
        data = _read(root)
        if credential_id == SERVER_ID:
            server = _server()
            if server is None:
                raise CredentialError("not_found", "服务配置里没有模型", 404)
            data["default"] = None
            _write(root, data)
            view = _view(server, [])
        else:
            item = _find(data, credential_id)
            if not _active(item):
                raise CredentialError("credential.revoked", "这把密钥已经停用", 409)
            if not best_model(item["endpoint"]["models"]):
                raise CredentialError("invalid", "这个端点还没有模型，先选模型")
            _require_transport(item["endpoint"]["baseURL"], item["key"])
            data["default"] = credential_id
            _write(root, data)
            view = _view(item, _used_by(root, credential_id))
    apply(root)
    return view


def remove(root: str, credential_id: str, *, purge: bool, release: bool) -> None:
    """停用（purge 就彻底删掉）。是默认的、或有 agent 在用，要 release 说明看过后果才动。"""
    with _LOCK:
        data = _read(root)
        item = _find(data, credential_id)
        users = _used_by(root, credential_id)
        if (data.get("default") == credential_id or users) and not release:
            who = "、".join(u["name"] for u in users)
            raise CredentialError("credential.in_use", ("它是默认的模型端点" if data.get("default") == credential_id
                                                        else f"{who} 在用它") + "；确认后再删", 409)
        if data.get("default") == credential_id:
            data["default"] = None
        if purge:
            data["credentials"] = [x for x in data["credentials"] if x["id"] != credential_id]
        else:
            item["revokedAt"] = item.get("revokedAt") or _now()
        _write(root, data)
    apply(root)


def remove_copies(root: str, credential_id: str) -> Dict[str, int]:
    """同一把 key、同一个地址保存时就更新原来那个，不会有副本。"""
    with _LOCK:
        if credential_id != SERVER_ID:
            _find(_read(root), credential_id)
    return {"removed": 0}


def default_id(root: str) -> Optional[str]:
    try:
        data = _read(root)
    except CredentialError:
        return None
    return data.get("default")


def models(root: str) -> Dict[str, Any]:
    """The model catalog for this workspace and its bundled desktop runtime."""
    from src.llm import desktop_models, prices as local_pricing

    local_default, local_models = desktop_models.saved()
    pricing = local_pricing.price_table(root)
    try:
        data = _read(root)
    except CredentialError:
        data = {"credentials": [], "default": None}
    def estimate(base_url: str, model: str) -> Dict[str, Any]:
        price = pricing.get(local_pricing.endpoint_model_key(base_url, model))
        if price is None:
            return {"inputUsdPerMTok": 0.0, "outputUsdPerMTok": 0.0, "unpriced": True}
        return {"inputUsdPerMTok": price[0], "outputUsdPerMTok": price[1]}

    rows = [{
        "id": item.choice,
        "label": item.model,
        "provider": "custom",
        "source": "desktop",
        **estimate(item.base_url, item.model),
        "available": True,
        "endpoint": {"credentialId": f"desktop-{item.profile_id}", "name": item.service},
    } for item in local_models]
    for item in data["credentials"]:
        if not _active(item):
            continue
        for model in item["endpoint"]["models"]:
            rows.append({"id": f"custom:{item['id']}:{model['id']}", "label": model.get("label") or model["id"],
                         "provider": "custom", "available": True,
                         "endpoint": {"credentialId": item["id"], "name": model["id"]},
                         **estimate(item["endpoint"]["baseURL"], model["id"])})
    default = next((x for x in data["credentials"] if x["id"] == data.get("default") and _active(x)), None)
    best = best_model(default["endpoint"]["models"]) if default else None
    default_model = f"custom:{default['id']}:{best}" if default and best else ""
    return {"models": rows, "defaultModel": local_default.choice if local_default else default_model}
