"""成员的登录会话在网页这一层怎么算数。

主人令牌过了鉴权就能用全部接口——那些接口都是按「调用的人是所有者」写的。成员的会话因此**不能**
走同一条路，而是由各路由在声明点显式标注成员策略（``MemberAPIRouter``，默认对成员关闭 / 403）：

- ``member=member_auth.ALLOW``（或带路径参数约束的 ``allow_if(...)`` / ``ALLOW_TEAM_CHANNEL`` 等）：
  放行进处理函数。加这条标注之前，该接口必须已经用 ``principal()`` 分辨调用人并按本人权限核对，
  或者其返回内容本身不含所有者的数据。
- ``member=member_auth.ALLOW_DELETING``：同上，且账号处于 7 天注销等待期时仍允许调用。
- ``member=member_auth.empty(payload)``：仅限 GET；对成员一律直接返回固定空结构，**不进处理函数**。
  所有者的记忆、例行、技能、制品、用量等归这里，保证界面拿到合法空结构而所有者数据绝不外泄。
- 不写 ``member=...``（默认）：仅所有者可调，成员一律 403（fail-closed）。

规则约束：
- 成员会话用自己的 Cookie（``MEMBER_COOKIE``），与主人令牌的 Cookie 不同名；这里的任何凭据都
  不会让 ``auth._token_ok`` 通过。
- 同一个请求既带了主人令牌又带了成员 Cookie 时，算所有者（中间件先认主人令牌）。
- 成员会话靠 Cookie，所以写操作必须从本服务自己的页面发出（来源检查）。
- 没配置主人令牌的服务不认成员会话：那种服务上人人都是所有者，分不清谁是谁。
"""
from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, Literal, Optional, Sequence, Set, Tuple

from fastapi import APIRouter

from src.agents.principal import MEMBER, OWNER, Principal
from src.workflow.members.channels import CHANNEL_CATEGORY_ID_PATTERN, TEAM_CHANNEL_ID_PATTERN

MEMBER_COOKIE = "vortoone_member"
_MAX_AGE = 30 * 24 * 3600

PERSON_DM_ID_PATTERN = r"pd_[a-f0-9]{32}"
CARD_BLOCK_ID_PATTERN = r"blk_[a-f0-9]{32}"
TEAM_OR_DM_CHANNEL_PATTERN = rf"(?:{TEAM_CHANNEL_ID_PATTERN}|{PERSON_DM_ID_PATTERN})"

_PARAM_PLACEHOLDER = re.compile(r"\{([^}:]+)(?::[^}]+)?\}")


@dataclass(frozen=True)
class MemberPolicy:
    """挂在路由声明上的成员访问策略（不挂 = 仅所有者，fail-closed）。"""

    kind: Literal["allow", "empty"]
    params: Tuple[Tuple[str, str], ...] = ()
    empty_payload: Any = None
    allow_deleting: bool = False


def allow_if(**params: str) -> MemberPolicy:
    """放行成员进入处理函数，但仅当指定路径参数满足给定正则约束时。"""
    if not params:
        raise ValueError("allow_if 至少需要一个路径参数约束")
    for name, regex in params.items():
        if not name or not regex:
            raise ValueError(f"无效的路径参数约束：{name!r}={regex!r}")
        re.compile(regex)
    return MemberPolicy("allow", params=tuple(sorted(params.items())))


def empty(payload: Any) -> MemberPolicy:
    """对成员直接返回固定空 JSON 结构，不进入处理函数（仅限 GET 路由）。"""
    # 校验负载可 JSON 序列化，避免运行时崩溃
    json.dumps(payload)
    return MemberPolicy("empty", empty_payload=copy.deepcopy(payload))


ALLOW = MemberPolicy("allow")
ALLOW_DELETING = MemberPolicy("allow", allow_deleting=True)
ALLOW_TEAM_CHANNEL = allow_if(channel_id=TEAM_CHANNEL_ID_PATTERN)
ALLOW_PERSON_DM = allow_if(channel_id=PERSON_DM_ID_PATTERN)
ALLOW_TEAM_OR_DM = allow_if(channel_id=TEAM_OR_DM_CHANNEL_PATTERN)
ALLOW_CATEGORY = allow_if(category_id=CHANNEL_CATEGORY_ID_PATTERN)
ALLOW_ARTIFACT_CARD = allow_if(artifact_id=CARD_BLOCK_ID_PATTERN)
ALLOW_POLL_CARD = allow_if(poll_id=CARD_BLOCK_ID_PATTERN)
ALLOW_CHOICES_CARD = allow_if(choices_id=CARD_BLOCK_ID_PATTERN)
ALLOW_SPEC_CARD = allow_if(channel_id=TEAM_CHANNEL_ID_PATTERN, card_id=r"spc_[a-f0-9]{32}")
ALLOW_SPEC_CHANGE = allow_if(channel_id=TEAM_CHANNEL_ID_PATTERN, change_id=r"scr_[a-f0-9]{32}")
ALLOW_DELIVERY_CARD = allow_if(channel_id=TEAM_CHANNEL_ID_PATTERN, card_id=r"dlv_[a-f0-9]{32}")
ALLOW_VERDICT = allow_if(channel_id=TEAM_CHANNEL_ID_PATTERN, verdict_id=r"vdt_[a-f0-9]{32}")
ALLOW_DISCUSSION = allow_if(channel_id=TEAM_CHANNEL_ID_PATTERN, discussion_id=r"dsc_[a-f0-9]{32}")
ALLOW_GIF_ID = allow_if(gif_id=r"[A-Za-z0-9]+")
ALLOW_VOICE_CLIP_ID = allow_if(clip_id=r"[A-Za-z0-9_-]+")


def compile_route_pattern(path: str, params: Tuple[Tuple[str, str], ...] = ()) -> str:
    """把 FastAPI 路径模板和可选参数约束编译成完整锚定正则（结尾 ``\\Z``）。"""
    param_map = dict(params)
    found_params: Set[str] = set()
    parts: list[str] = []
    pos = 0
    for match in _PARAM_PLACEHOLDER.finditer(path):
        parts.append(re.escape(path[pos:match.start()]))
        name = match.group(1)
        found_params.add(name)
        parts.append(param_map.get(name, r"[^/]+"))
        pos = match.end()
    parts.append(re.escape(path[pos:]))
    unknown = set(param_map) - found_params
    if unknown:
        raise ValueError(f"成员策略参数约束 {sorted(unknown)!r} 不在路由路径 {path!r} 中")
    return "".join(parts) + r"\Z"


# 由各路由模块通过 MemberAPIRouter 自动登记的声明表（单一真相，不再手写总表）
_DECLARED_ALLOW: Dict[Tuple[str, str], "re.Pattern[str]"] = {}
_DECLARED_EMPTY: Dict[str, Tuple["re.Pattern[str]", Any]] = {}
_DECLARED_DELETING: Set[Tuple[str, str]] = set()
_EMPTY_CACHE: list = []
_ROUTES_LOADED = False


def register_route_policy(method: str, path: str, policy: MemberPolicy) -> None:
    """登记单条路由声明的成员访问策略（由 ``MemberAPIRouter`` 在装配路由时调用）。"""
    verb = method.upper()
    if policy.kind == "empty":
        if verb != "GET":
            raise ValueError(f"member_auth.empty() 只能用于 GET 路由，收到 {verb} {path}")
        if policy.allow_deleting:
            raise ValueError(f"member_auth.empty() 不允许同时开启 allow_deleting：{path}")
        pattern_str = compile_route_pattern(path, policy.params)
        _DECLARED_EMPTY[pattern_str] = (re.compile(pattern_str), copy.deepcopy(policy.empty_payload))
        _EMPTY_CACHE.clear()
        return
    pattern_str = compile_route_pattern(path, policy.params)
    _DECLARED_ALLOW[(verb, pattern_str)] = re.compile(pattern_str)
    if policy.allow_deleting:
        if "{" in path:
            raise ValueError(f"ALLOW_DELETING 仅允许用于固定静态路径，收到 {path!r}")
        _DECLARED_DELETING.add((verb, path))


class MemberAPIRouter(APIRouter):
    """支持在路由声明处直接标注 ``member=...`` 策略的 FastAPI ``APIRouter``。

    默认不传 ``member`` 即仅所有者可访问（fail-closed）；显式传 ``member=ALLOW`` /
    ``allow_if(...)`` / ``empty(...)`` 才放行或回固定空结构。
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._member_policies: list[Tuple[str, str, MemberPolicy]] = []

    def add_api_route(  # type: ignore[override]
        self,
        path: str,
        endpoint: Callable[..., Any],
        *,
        methods: Optional[Sequence[str]] = None,
        member: Optional[MemberPolicy] = None,
        **kwargs: Any,
    ) -> None:
        method_list = list(methods) if methods is not None else None
        super().add_api_route(path, endpoint, methods=method_list, **kwargs)
        if member is None:
            return
        full_path = f"{self.prefix}{path}"
        for verb in (method_list or ["GET"]):
            register_route_policy(verb, full_path, member)
            self._member_policies.append((verb.upper(), full_path, member))

    def api_route(  # type: ignore[override]
        self,
        path: str,
        *,
        methods: Optional[Sequence[str]] = None,
        member: Optional[MemberPolicy] = None,
        **kwargs: Any,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            self.add_api_route(path, func, methods=methods, member=member, **kwargs)
            return func
        return decorator

    def get(self, path: str, *, member: Optional[MemberPolicy] = None, **kwargs: Any):
        return self.api_route(path, methods=["GET"], member=member, **kwargs)

    def post(self, path: str, *, member: Optional[MemberPolicy] = None, **kwargs: Any):
        return self.api_route(path, methods=["POST"], member=member, **kwargs)

    def put(self, path: str, *, member: Optional[MemberPolicy] = None, **kwargs: Any):
        return self.api_route(path, methods=["PUT"], member=member, **kwargs)

    def patch(self, path: str, *, member: Optional[MemberPolicy] = None, **kwargs: Any):
        return self.api_route(path, methods=["PATCH"], member=member, **kwargs)

    def delete(self, path: str, *, member: Optional[MemberPolicy] = None, **kwargs: Any):
        return self.api_route(path, methods=["DELETE"], member=member, **kwargs)

    def include_router(self, router: APIRouter, *, prefix: str = "", **kwargs: Any) -> None:
        super().include_router(router, prefix=prefix, **kwargs)
        outer_prefix = f"{self.prefix}{prefix}"
        if outer_prefix and isinstance(router, MemberAPIRouter):
            for verb, route_path, policy in router._member_policies:
                register_route_policy(verb, f"{outer_prefix}{route_path}", policy)


def _ensure_routes_loaded() -> None:
    """确保含成员路由声明的模块已导入，避免测试只导入 ``member_auth`` 时策略表尚未装配。"""
    global _ROUTES_LOADED
    if _ROUTES_LOADED:
        return
    _ROUTES_LOADED = True
    import importlib
    for module_name in (
        "src.web.routers.app_api",
        "src.web.routers.computers",
        "src.web.routers.ai_apps",
        "src.web.routers.workbench",
        "src.web.routers.oidc",
    ):
        importlib.import_module(module_name)


class _CompiledRoutesView:
    """只读视图：向外部暴露与原 ``MEMBER_ROUTES`` 等价的 ``(method, Pattern)`` 序列。"""

    def _snapshot(self) -> Tuple[Tuple[str, "re.Pattern[str]"], ...]:
        _ensure_routes_loaded()
        return tuple((method, pattern) for (method, _raw), pattern in _DECLARED_ALLOW.items())

    def __iter__(self) -> Iterator[Tuple[str, "re.Pattern[str]"]]:
        return iter(self._snapshot())

    def __len__(self) -> int:
        return len(self._snapshot())

    def __bool__(self) -> bool:
        return bool(self._snapshot())

    def __getitem__(self, index: Any) -> Any:
        return self._snapshot()[index]


class _DeletingRoutesView:
    """只读集合视图：注销等待期内放行的固定路由集合（由 ``ALLOW_DELETING`` 声明汇总）。"""

    def _snapshot(self) -> frozenset[Tuple[str, str]]:
        _ensure_routes_loaded()
        return frozenset(_DECLARED_DELETING)

    def __contains__(self, item: object) -> bool:
        return item in self._snapshot()

    def __iter__(self) -> Iterator[Tuple[str, str]]:
        return iter(self._snapshot())

    def __len__(self) -> int:
        return len(self._snapshot())


MEMBER_ROUTES = _CompiledRoutesView()
DELETING_ROUTES = _DeletingRoutesView()


def _empty_table() -> Tuple[Tuple["re.Pattern[str]", Any], ...]:
    _ensure_routes_loaded()
    return tuple(_DECLARED_EMPTY.values())


def empty_answer(method: str, path: str) -> Optional[Any]:
    """这个请求对成员该回的固定空结构；不在表里返回 None。"""
    if method != "GET":
        return None
    if not _EMPTY_CACHE:
        _EMPTY_CACHE.extend(_empty_table())
    return next((json.loads(json.dumps(payload)) for pattern, payload in _EMPTY_CACHE if pattern.match(path)), None)


def same_origin(request) -> bool:
    headers = getattr(request, "headers", None)
    if headers is not None and headers.get("x-vortoone-mobile-relay"):
        from src.web.mobile_v2_bridge import resolve_mobile_v2_bridge
        bridge = resolve_mobile_v2_bridge(request)
        if bridge is not None and bridge.role == "member":
            return True
    from src.web.app_staff import _same_origin
    return _same_origin(request)


def account(request) -> Optional[Dict[str, Any]]:
    """这个请求带的成员会话对应的账号；没有、过期、服务没配主人令牌都返回 None。"""
    from src.web.auth import get_api_token
    from src.workflow.members.accounts import MemberAccounts
    headers = getattr(request, "headers", None)
    if headers is not None and headers.get("x-vortoone-mobile-relay"):
        from src.web.mobile_v2_bridge import resolve_mobile_v2_bridge
        bridge = resolve_mobile_v2_bridge(request)
        if bridge is None or bridge.role != "member" or not bridge.member_id:
            return None
        accounts = MemberAccounts(os.getcwd())
        acct_id = accounts.account_of(bridge.member_id)
        return accounts.get(acct_id) if acct_id else None
    token = request.cookies.get(MEMBER_COOKIE, "")
    if not token or not get_api_token():
        return None
    return MemberAccounts(os.getcwd()).session(token)


def member_id(found: Optional[Dict[str, Any]]) -> str:
    """账号现在是这个空间的哪个成员。登记处里已经没有他（被移除了）就不算成员。"""
    from src.workflow.members.registry import MemberRegistry
    if not found or not found.get("member"):
        return ""
    try:
        record = MemberRegistry(os.getcwd()).snapshot()["members"].get(found["member"])
    except (ValueError, OSError):
        return ""                                      # 登记读不出来：不当成成员
    return found["member"] if record is not None and record.get("account") == found["id"] else ""


def admit(request):
    """主人令牌没通过的请求，凭成员会话能不能进。返回 0 表示放行进处理函数；401/403 是该回的状态码；
    返回一个 dict 时直接把它作为回答（``empty_answer``），不进处理函数。

    放行时把账号记在 ``request.state.member_account`` 上——只有这里会写它，处理函数据此知道
    调用人不是所有者。"""
    found = account(request)
    if found is None:
        return 401
    path, method = request.url.path, request.method
    if found.get("deletion") and (method, path) not in DELETING_ROUTES:
        return 403                                     # 注销中：只能看自己、恢复或退出
    if not any(method == allowed and pattern.match(path) for allowed, pattern in MEMBER_ROUTES):
        empty_payload = empty_answer(method, path)
        return empty_payload if empty_payload is not None else 403
    if not same_origin(request):
        return 403
    request.state.member_account = found
    return 0


def principal(request, root: str) -> Principal:
    """这次请求是谁发起的。

    过了主人令牌的是所有者。凭成员会话进来的（``admit`` 记下的）是那个成员；账号还没加入空间、
    或已被移除的，得到一个登记处不认识的成员——任何需要权限的事他都做不了。"""
    from src.web import app_views as views
    found = getattr(request.state, "member_account", None)
    if found is None:
        return Principal(OWNER, views.owner_id(root), root)
    return Principal(MEMBER, member_id(found) or f"account:{found['id']}", root)


def set_cookie(request, response, token: str) -> None:
    """A successful member sign-in replaces the browser's active account."""
    from src.web.auth import SESSION_COOKIE

    response.set_cookie(MEMBER_COOKIE, token, httponly=True, samesite="lax",
                        secure=(request.url.scheme == "https"), path="/", max_age=_MAX_AGE)
    response.delete_cookie(SESSION_COOKIE, path="/")


def clear_cookie(response) -> None:
    response.delete_cookie(MEMBER_COOKIE, path="/")
