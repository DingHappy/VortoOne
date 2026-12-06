"""瘦登录平台客户端（ADR-036）：供 Home 侧同步心跳、成员目录、统一邀请码与密文推送中继。

边界约束：
- 本模块只依赖标准库与 httpx，不导入 web/runtime/llm，可供独立无执行手机网关与主服务共用。
- 仅传递工作空间元信息、成员主体 ID、邀请令牌与 ECIES 密文包，绝不上传任何聊天内容、文件、记忆或明文通知。
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

_FORBIDDEN_PUSH_KEYS = frozenset({
    "body", "content", "text", "message", "preview", "title", "subtitle", "alert", "summary",
})


class PlatformClientError(RuntimeError):
    """与瘦登录平台通信失败或被平台拒绝。"""

    def __init__(self, message: str, *, status_code: int = 0) -> None:
        super().__init__(message)
        self.status_code = status_code


def _assert_ciphertext_only(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).strip().lower() in _FORBIDDEN_PUSH_KEYS:
                raise ValueError(f"推送中继禁止携带明文字段：{key}")
            _assert_ciphertext_only(item)
    elif isinstance(value, list):
        for item in value:
            _assert_ciphertext_only(item)


class ThinPlatformClient:
    """使用 Home 专属令牌（`vth_...`）调用 `vortocode-account` 瘦平台 `/v1/*` 接口。"""

    def __init__(
        self,
        *,
        base_url: str,
        home_token: str,
        timeout: float = 8.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.home_token = str(home_token or "").strip()
        self.timeout = float(timeout)
        self._transport = transport
        if not self.base_url or not self.home_token.startswith("vth_"):
            raise ValueError("ThinPlatformClient 需要合法的平台地址与 vth_ 工作空间令牌")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.home_token}",
            "Accept": "application/json",
        }
        client_kwargs: Dict[str, Any] = {"timeout": self.timeout}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.request(
                    method,
                    f"{self.base_url}{path}",
                    headers=headers,
                    json=json_body,
                )
        except httpx.HTTPError as error:
            raise PlatformClientError(f"连接统一登录平台失败：{error}") from error

        try:
            data = response.json() if response.content else {}
        except ValueError:
            data = {}
        if response.status_code >= 400:
            detail = str(data.get("error") or data.get("message") or response.reason_phrase or "平台拒绝请求")
            raise PlatformClientError(detail, status_code=response.status_code)
        return data if isinstance(data, dict) else {"data": data}

    async def heartbeat(self, home_id: str, *, name: str = "", endpoint: str = "") -> Dict[str, Any]:
        payload: Dict[str, Any] = {}
        if name.strip():
            payload["name"] = name.strip()
        if endpoint.strip():
            payload["endpoint"] = endpoint.strip()
        return await self._request("POST", f"/v1/homes/{quote(home_id, safe='')}/heartbeat", json_body=payload)

    async def sync_member(self, home_id: str, *, subject: str, role: str = "member") -> Dict[str, Any]:
        return await self._request(
            "PUT",
            f"/v1/homes/{quote(home_id, safe='')}/members/{quote(subject, safe='')}",
            json_body={"role": role},
        )

    async def remove_member(self, home_id: str, *, subject: str) -> Dict[str, Any]:
        return await self._request(
            "DELETE",
            f"/v1/homes/{quote(home_id, safe='')}/members/{quote(subject, safe='')}",
        )

    async def create_invite(
        self,
        home_id: str,
        *,
        home_invite_token: str,
        email: str = "",
        max_uses: int = 1,
        ttl_hours: int = 72,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "homeInviteToken": home_invite_token,
            "maxUses": max_uses,
            "ttlHours": ttl_hours,
        }
        if email.strip():
            payload["email"] = email.strip().lower()
        return await self._request("POST", f"/v1/homes/{quote(home_id, safe='')}/invites", json_body=payload)

    async def fetch_push_targets(self, home_id: str, *, subject: str) -> List[Dict[str, Any]]:
        data = await self._request(
            "GET",
            f"/v1/homes/{quote(home_id, safe='')}/push-targets/{quote(subject, safe='')}",
        )
        targets = data.get("targets")
        return list(targets) if isinstance(targets, list) else []

    async def deliver_encrypted_push(
        self,
        home_id: str,
        *,
        subject: str,
        route_hint: Dict[str, Any],
        envelopes: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        _assert_ciphertext_only(route_hint)
        _assert_ciphertext_only(envelopes)
        return await self._request(
            "POST",
            "/v1/push/deliver",
            json_body={
                "homeId": home_id,
                "subject": subject,
                "routeHint": route_hint,
                "envelopes": envelopes,
            },
        )


def platform_client_from_env() -> Optional[ThinPlatformClient]:
    """根据环境变量构造瘦登录平台客户端；未配置 Home 凭据时返回 None（离线自建模式）。"""
    base_url = (
        os.getenv("VORTOONE_PLATFORM_URL")
        or os.getenv("VORTOONE_PLATFORM_ISSUER")
        or os.getenv("VORTOONE_ACCOUNT_URL")
        or ""
    ).strip().rstrip("/")
    home_token = os.getenv("VORTOONE_PLATFORM_HOME_TOKEN", "").strip()
    if not base_url or not home_token.startswith("vth_"):
        return None
    return ThinPlatformClient(base_url=base_url, home_token=home_token)
