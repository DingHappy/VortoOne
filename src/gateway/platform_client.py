"""瘦登录平台客户端（ADR-036）：供 Home 侧同步心跳、成员目录、统一邀请码与密文推送中继。

边界约束：
- 本模块只依赖标准库与 httpx，不导入 web/runtime/llm，可供独立无执行手机网关与主服务共用。
- 仅传递工作空间元信息、成员主体 ID、邀请令牌与 ECIES 密文包，绝不上传任何聊天内容、文件、记忆或明文通知。
"""
from __future__ import annotations

import asyncio
import contextlib
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, Callable, Dict, Iterator, List, Optional
from urllib.parse import quote

import httpx

from src.gateway import remote_access
from src.utils.file_lock import exclusive_file_lock

logger = logging.getLogger(__name__)
_BINDING_LOCK = threading.RLock()
PLATFORM_HEARTBEAT_INTERVAL_SECONDS = 120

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

    async def heartbeat(
        self,
        home_id: str,
        *,
        name: str = "",
        endpoint: str = "",
        unread_by_subject: Optional[Dict[str, int]] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {}
        if name.strip():
            payload["name"] = name.strip()
        if endpoint.strip():
            payload["endpoint"] = endpoint.strip()
        if unread_by_subject is not None:
            payload["unreadBySubject"] = {
                str(sub).strip(): max(0, int(cnt))
                for sub, cnt in unread_by_subject.items()
                if str(sub).strip()
            }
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

    async def reconcile_members(self, home_id: str, *, subjects: List[str]) -> Dict[str, Any]:
        return await self._request(
            "PUT",
            f"/v1/homes/{quote(home_id, safe='')}/members/reconcile",
            json_body={"subjects": [str(s).strip() for s in subjects if str(s).strip()]},
        )

    async def confirm_invite(
        self,
        home_id: str,
        *,
        home_invite_token: str,
        subject: str,
        role: str = "member",
    ) -> Dict[str, Any]:
        return await self._request(
            "POST",
            f"/v1/homes/{quote(home_id, safe='')}/invites/confirm",
            json_body={
                "homeInviteToken": home_invite_token,
                "subject": str(subject).strip(),
                "role": role,
            },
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


class PlatformBindingStore:
    """持久化当前 Home 在瘦登录平台的注册凭据（`vth_...`、issuer、endpoint），权限 0600，原子写入。"""

    def __init__(self, root: str) -> None:
        from src.utils.state_dir import state_dir

        self.root = str(Path(root).resolve())
        self._dir = state_dir(self.root) / "mobile-v2"
        self._path = self._dir / "platform_binding.json"
        self._lock_path = self._dir / ".platform_binding.lock"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self._dir, 0o700)
        except OSError:
            pass
        with _BINDING_LOCK:
            with exclusive_file_lock(self._lock_path):
                yield

    def read(self) -> Optional[Dict[str, Any]]:
        with self._locked():
            if not self._path.exists():
                return None
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            if not isinstance(data, dict):
                return None
            base_url = str(data.get("base_url") or "").strip().rstrip("/")
            token = str(data.get("home_token") or "").strip()
            if not base_url or not token.startswith("vth_"):
                return None
            return data

    def save(
        self,
        *,
        base_url: str,
        home_id: str,
        home_token: str,
        endpoint: str,
        name: str = "",
    ) -> Dict[str, Any]:
        cleaned_base = str(base_url or "").strip().rstrip("/")
        cleaned_token = str(home_token or "").strip()
        if not cleaned_base or not cleaned_token.startswith("vth_"):
            raise ValueError("保存平台绑定需要合法的平台地址与 vth_ 令牌")
        record = {
            "schema_version": 1,
            "base_url": cleaned_base,
            "home_id": str(home_id or "").strip(),
            "home_token": cleaned_token,
            "endpoint": str(endpoint or "").strip().rstrip("/"),
            "name": str(name or "").strip()[:120],
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with self._locked():
            fd, tmp = tempfile.mkstemp(prefix=".platform-binding-", dir=str(self._dir))
            try:
                os.chmod(tmp, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(record, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, self._path)
            except Exception:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
        return record

    def clear(self) -> None:
        with self._locked():
            with contextlib.suppress(OSError):
                self._path.unlink()


async def register_home_with_platform(
    *,
    platform_url: str,
    access_token: str,
    home_id: str,
    name: str,
    endpoint: str,
    timeout: float = 10.0,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> Dict[str, Any]:
    """用所有者平台 OAuth 令牌在瘦登录平台注册或更新当前 Home，获取专属 `vth_` 令牌。"""
    base = str(platform_url or "").strip().rstrip("/")
    tok = str(access_token or "").strip()
    if not base or not tok:
        raise PlatformClientError("缺少平台地址或所有者平台访问令牌")
    client_kwargs: Dict[str, Any] = {"timeout": timeout}
    if transport is not None:
        client_kwargs["transport"] = transport
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.post(
                f"{base}/v1/homes/register",
                headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
                json={"homeId": home_id, "name": name, "endpoint": endpoint},
            )
    except httpx.HTTPError as error:
        raise PlatformClientError(f"注册工作空间到平台失败：{error}") from error
    try:
        data = resp.json() if resp.content else {}
    except ValueError:
        data = {}
    if resp.status_code >= 400:
        detail = str(data.get("error") or data.get("message") or resp.reason_phrase or "平台拒绝注册")
        raise PlatformClientError(detail, status_code=resp.status_code)
    if not isinstance(data, dict) or not str(data.get("homeToken") or "").startswith("vth_"):
        raise PlatformClientError("平台未返回有效的工作空间凭据")
    return data


def platform_client_from_root(root: str) -> Optional[ThinPlatformClient]:
    """优先读环境变量，其次读持久化 `PlatformBindingStore(root)`，构造瘦登录平台客户端。"""
    base_url = (
        os.getenv("VORTOONE_PLATFORM_URL")
        or os.getenv("VORTOONE_PLATFORM_ISSUER")
        or os.getenv("VORTOONE_ACCOUNT_URL")
        or ""
    ).strip().rstrip("/")
    home_token = os.getenv("VORTOONE_PLATFORM_HOME_TOKEN", "").strip()
    if base_url and home_token.startswith("vth_"):
        return ThinPlatformClient(base_url=base_url, home_token=home_token)
    saved = PlatformBindingStore(root).read()
    if saved is not None:
        return ThinPlatformClient(
            base_url=str(saved["base_url"]),
            home_token=str(saved["home_token"]),
        )
    return None


def directory_client_from_root(root: str) -> Optional[ThinPlatformClient]:
    """仅供新增目录数据。关闭同步仍保留原绑定、密文推送与成员移除通知。"""
    return platform_client_from_root(root) if remote_access.directory_sync_enabled(root) else None


def platform_client_from_env() -> Optional[ThinPlatformClient]:
    """兼容旧调用点：按当前工作目录解析环境变量或持久化的平台绑定。"""
    return platform_client_from_root(os.getcwd())


def _resolved_home_meta(root: str) -> tuple[str, str, str]:
    """返回 (home_id, home_name, public_endpoint)。"""
    from src.gateway.account_registration import AccountRegistration
    from src.gateway.mobile_devices import MobileStoreError
    from src.workflow.home_identity import ensure_home_identity

    home_id = str(ensure_home_identity(root)["home_instance_id"])
    saved = PlatformBindingStore(root).read() or {}
    home_name = os.getenv("VORTOONE_HOME_NAME", "").strip() or str(saved.get("name") or "").strip() or "VortoOne"
    try:
        reg = AccountRegistration(root).read().get("registration")
        if isinstance(reg, dict) and reg.get("name"):
            home_name = str(reg["name"])
    except (MobileStoreError, ValueError, OSError):
        pass
    endpoint = (
        remote_access.active_public_origin(root)
        or os.getenv("VORTOONE_MOBILE_PUBLIC_ORIGIN", "").strip()
        or os.getenv("VORTOONE_PUBLIC_URL", "").strip()
        or str(saved.get("endpoint") or "").strip()
    ).rstrip("/")
    if not remote_access.directory_sync_enabled(root):
        endpoint = ""
    return home_id, home_name, endpoint


def owner_external_subject(root: str, issuer: str) -> Optional[str]:
    """返回本空间所有者在该平台 issuer 下绑定的 subject（未绑定或 issuer 不一致返回 None）。"""
    from src.gateway.account_registration import AccountRegistration
    from src.gateway.mobile_devices import MobileStoreError

    wanted_issuer = str(issuer or "").strip().rstrip("/")
    if not wanted_issuer:
        return None
    try:
        reg = AccountRegistration(root).read().get("registration")
    except (MobileStoreError, ValueError, OSError):
        return None
    if not isinstance(reg, dict):
        return None
    owner = reg.get("owner")
    if not isinstance(owner, dict):
        return None
    if str(owner.get("issuer") or "").strip().rstrip("/") != wanted_issuer:
        return None
    sub = str(owner.get("subject") or "").strip()
    return sub or None


def active_external_member_map(root: str, issuer: str) -> Dict[str, str]:
    """返回本空间所有在册且已绑定到该平台 issuer 的 ``{member_id: subject}`` 映射。"""
    from src.workflow.members.accounts import Damaged, MemberAccounts
    from src.workflow.members.registry import MemberRegistry

    wanted_issuer = str(issuer or "").strip().rstrip("/")
    if not wanted_issuer:
        return {}
    try:
        members = MemberRegistry(root).snapshot().get("members") or {}
        accounts = MemberAccounts(root)
    except (Damaged, ValueError, OSError):
        return {}
    mapping: Dict[str, str] = {}
    for member_id, record in members.items():
        if not isinstance(record, dict):
            continue
        acct_id = record.get("account") or accounts.account_of(str(member_id))
        if not acct_id:
            continue
        try:
            acct = accounts.get(str(acct_id))
        except (Damaged, ValueError, OSError):
            continue
        ext = (acct or {}).get("external_identity")
        if not isinstance(ext, dict):
            continue
        if str(ext.get("issuer") or "").strip().rstrip("/") != wanted_issuer:
            continue
        sub = str(ext.get("subject") or "").strip()
        if sub:
            mapping[str(member_id)] = sub
    return mapping


def active_external_member_subjects(root: str, issuer: str) -> List[str]:
    """收集本空间所有在册且已绑定到该平台 issuer 的成员 subject 列表（供平台目录全量对账）。"""
    subjects: List[str] = []
    for sub in active_external_member_map(root, issuer).values():
        if sub not in subjects:
            subjects.append(sub)
    return subjects


async def enrich_invitation_with_platform(
    root: str,
    invitation: Dict[str, Any],
    *,
    email: str = "",
) -> Dict[str, Any]:
    """Desktop 和手机仅在启用目录同步且已绑定时附带平台邀请码。"""
    if not isinstance(invitation, dict) or invitation.get("platformCode"):
        return invitation
    url = str(invitation.get("url") or "")
    if "/invite/" not in url:
        return invitation
    client = directory_client_from_root(root)
    if client is None:
        return invitation
    from src.workflow.home_identity import ensure_home_identity

    home_id = str(ensure_home_identity(root)["home_instance_id"])
    home_invite_token = url.rsplit("/invite/", 1)[-1].strip()
    if not home_invite_token:
        return invitation
    try:
        plat = await client.create_invite(
            home_id,
            home_invite_token=home_invite_token,
            email=str(email or invitation.get("email") or ""),
        )
        return {
            **invitation,
            "platformCode": plat.get("code"),
            "platformJoinUrl": plat.get("joinUrl"),
            "platformDeepLink": plat.get("deepLink"),
        }
    except PlatformClientError as error:
        logger.warning("同步统一邀请码到瘦登录平台失败（本地邀请仍可用）：%s", error)
        return invitation


async def sync_platform_heartbeat_once(
    root: str,
    *,
    client: Optional[ThinPlatformClient] = None,
    unread_by_subject_provider: Optional[Callable[[str, str], Dict[str, int]]] = None,
) -> bool:
    """发送一次平台心跳（附带各成员未读数），并将本地在册成员目录全量对账到瘦登录平台。未配置平台时静默返回 False。"""
    if not remote_access.directory_sync_enabled(root):
        return False
    active = client if client is not None else platform_client_from_root(root)
    if active is None:
        return False
    home_id, home_name, endpoint = _resolved_home_meta(root)
    unread_map: Optional[Dict[str, int]] = None
    if unread_by_subject_provider is not None:
        try:
            unread_map = await asyncio.to_thread(unread_by_subject_provider, root, active.base_url)
        except Exception:  # noqa: BLE001 —— 未读统计异常不阻塞心跳上报
            logger.warning("统计平台心跳未读数失败", exc_info=True)
    # 读取未读数、等待平台回应期间，所有者都可能已关闭同步。
    if not remote_access.directory_sync_enabled(root):
        return False
    try:
        await active.heartbeat(home_id, name=home_name, endpoint=endpoint, unread_by_subject=unread_map)
    except PlatformClientError as error:
        logger.warning("瘦登录平台心跳失败：%s", error)
        return False
    subjects = await asyncio.to_thread(active_external_member_subjects, root, active.base_url)
    if not remote_access.directory_sync_enabled(root):
        return False
    try:
        await active.reconcile_members(home_id, subjects=subjects)
    except PlatformClientError as error:
        logger.warning("瘦登录平台成员目录对账失败（心跳已成功）：%s", error)
    return True


async def platform_heartbeat_loop(
    root: str,
    stop: asyncio.Event,
    *,
    interval: float = PLATFORM_HEARTBEAT_INTERVAL_SECONDS,
    unread_by_subject_provider: Optional[Callable[[str, str], Dict[str, int]]] = None,
) -> None:
    """常驻后台任务：周期上报 Home 在线心跳与未读数并对账成员目录，保证手机与电脑空间列表始终最新。"""
    while not stop.is_set():
        try:
            await sync_platform_heartbeat_once(root, unread_by_subject_provider=unread_by_subject_provider)
        except Exception:  # noqa: BLE001 —— 平台波动绝不拖垮本地 Home 运行
            logger.warning("瘦登录平台后台心跳异常", exc_info=True)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
