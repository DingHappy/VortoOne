"""成员登记处（HOME_AND_MEMBERS_DESIGN 7.2、7.3，ADR-019）。

这里只管存和取：成员、身份组及其先后、邀请、对单个 agent 单独给人定的办事级别，都在状态目录下
一个文件里。**能不能做**一律问内核的 ``agents/identity_groups.py``，本模块不自己写规则——每个写操作
先读出当前登记、交给内核判定、通过了才落盘，判定和落盘在同一把锁里。

操作人用 ``Principal`` 表示：所有者恒通过内核那一关；成员按他持有的身份组判定；没有真人发起的
（system）以及登记处不认识的成员，任何写操作都拒绝。

登记处不管登录：接受邀请只产生一条成员记录，凭什么证明「我是这个成员」由入口另行处理。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, FrozenSet, Iterable, Iterator, List, Mapping, Optional, Tuple

from src.agents import identity_groups as rules
from src.agents.identity_groups import ADMIN, ADMINS, EVERYONE, Post
from src.agents.principal import ALLOWABLE, MEMBER, OWNER, Principal
from src.utils import parsed_cache
from src.utils.state_dir import ensure_state_gitignore, state_dir

_FILE = "space.json"
_MAX_BYTES = 1024 * 1024
_LOCK = threading.RLock()
_LOG = logging.getLogger(__name__)
_NAME = re.compile(r"^[^\x00-\x1f\x7f]{1,64}$")
_EMAIL = re.compile(r"^[^@\s\x00-\x1f\x7f]{1,64}@[^@\s\x00-\x1f\x7f]{1,190}$")
_AGENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MEMBER_ID = re.compile(r"m_[a-f0-9]{12}")
MAX_GROUPS, MAX_MEMBERS, MAX_INVITATIONS = 64, 500, 200
INVITE_DAYS_DEFAULT, INVITE_DAYS_MAX = 7, 30
_JOIN_ID = re.compile(r"j_[a-f0-9]{32}")
_MAX_JOIN_SUGGESTIONS, _MAX_JOIN_SUGGESTIONS_PER_MEMBER = 200, 10
_JOIN_SUGGESTION_DAYS = 7
ADMIN_ASK_COOLDOWN = timedelta(days=1)
ADMIN_ASK_TTL = timedelta(days=7)
MAX_CHANNEL_AGENT_ASKS = 200


def is_member_id(value: object) -> bool:
    return isinstance(value, str) and bool(_MEMBER_ID.fullmatch(value))


class Refused(PermissionError):
    """操作人没有做这件事的权限。"""


class Damaged(ValueError):
    """登记文件读不出来或内容不合规矩。停下等人处理，不回到默认登记。"""


class Missing(LookupError):
    """说的那个成员、身份组或邀请不存在（或邀请已失效）。"""


class _RegistryReplaced(OSError):
    """新登记已原子替换，但同步目录失败。调用者须区分已经生效和未写入。"""


class JoinSuggestionConflict(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _fresh() -> Dict[str, Any]:
    return {
        "version": 1,
        "groups": {
            ADMINS: {"name": "管理员", "items": [ADMIN], "computer": rules.COMPUTER_LEVELS[-1],
                     "act": rules.ACT_LEVELS[-1]},
            EVERYONE: {"name": "所有人", "items": sorted(rules.EVERYONE_DEFAULT),
                       "computer": rules.COMPUTER_DEFAULT, "act": rules.ACT_DEFAULT},
        },
        "order": [ADMINS, EVERYONE],
        "members": {},
        "invitations": {},
        "join_suggestions": {},
        "agent_create_asks": {},
        "channel_agent_asks": {},
        "agent_levels": {},
        "plans_shared": {},
        "agent_audiences": {},
        "agent_policies": {},
        "channels": {},
        "channel_categories": [],
    }


def _name(value: Any, label: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not _NAME.fullmatch(text):
        raise ValueError(f"{label}不能为空，最长 64 个字，不能有控制字符")
    return text


def login_name(value: Any) -> str:
    """登录用的邮箱：去空白、转小写。登记处不验证它收不收得到信，只当登录名。"""
    text = value.strip().lower() if isinstance(value, str) else ""
    if not _EMAIL.fullmatch(text):
        raise ValueError("邮箱格式不对")
    return text


def _look(value: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """身份组的展示信息（图标、颜色之类）：登记处只存不解释，只收短字符串和布尔值。"""
    look: Dict[str, Any] = {}
    for key, item in (value or {}).items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z_]{1,24}", key):
            raise ValueError("展示信息的字段名无效")
        if not (isinstance(item, bool) or (isinstance(item, str) and len(item) <= 32)):
            raise ValueError("展示信息只能是短文字或开关")
        look[key] = item
    if len(look) > 8:
        raise ValueError("展示信息太多了")
    return look


def _post(group_id: str, record: Mapping[str, Any]) -> Post:
    return Post(group_id, frozenset(str(item) for item in record.get("items") or []) - rules.RETIRED,
                str(record.get("computer") or "none"), str(record.get("act") or "none"))


def _group_act_level(held: List[str], posts: Mapping[str, Post]) -> str:
    return rules.act_level(held, posts) if rules.has("roles.talk", held, posts) else "none"


def _member_act_level(state: Mapping[str, Any], agent: str, person: str, held: List[str],
                      posts: Mapping[str, Post]) -> str:
    return rules.act_level_on(state["agent_levels"].get(agent) or {}, person, _group_act_level(held, posts),
                              audience=state["agent_audiences"].get(agent), held=held)


class MemberRegistry:
    def __init__(self, root: str):
        self.root = str(root)
        self.directory = state_dir(root) / "members"

    # ── 存取 ──────────────────────────────────────────────────────────────────

    def _load(self) -> Dict[str, Any]:
        path = self.directory / _FILE
        if self.directory.is_symlink():
            raise Damaged("成员登记目录不能是符号链接")
        if not path.exists():
            return _fresh()
        if path.is_symlink() or path.stat().st_size > _MAX_BYTES:
            raise Damaged("成员登记文件无效或过大")
        # 内容和上次一样就不再解析、校验（每个请求要读好几次）；每次拿到的都是新副本
        return parsed_cache.load(path, self._parse)

    @classmethod
    def _parse(cls, raw: bytes) -> Dict[str, Any]:
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError) as error:
            # 读坏了就停：不回到默认登记，那等于把所有人的身份组悄悄清掉
            raise Damaged("成员登记文件损坏，未恢复默认登记") from error
        if not isinstance(value, dict) or value.get("version") != 1:
            raise Damaged("成员登记文件版本无效")
        for key, kind in (("groups", dict), ("order", list), ("members", dict), ("invitations", dict),
                          ("agent_levels", dict)):
            if not isinstance(value.get(key), kind):
                raise Damaged("成员登记文件结构无效")
        value.setdefault("plans_shared", {})          # 早于这一项的登记文件没有它：一个都没打开
        value.setdefault("agent_audiences", {})       # 早于这一项的：没设受众，按所有人
        value.setdefault("agent_policies", {})
        value.setdefault("channels", {})
        value.setdefault("channel_categories", [])
        value.setdefault("join_suggestions", {})
        value.setdefault("agent_create_asks", {})
        value.setdefault("channel_agent_asks", {})
        if any(not isinstance(value[key], dict) for key in ("plans_shared", "agent_audiences", "agent_policies", "channels")):
            raise Damaged("成员登记文件结构无效")
        try:
            cls._check(value)
        except Damaged:
            raise
        except ValueError as error:
            raise Damaged(f"成员登记文件内容不合规矩：{error}") from error
        return value

    @staticmethod
    def _check(state: Mapping[str, Any]) -> None:
        """落盘前和读出后都过一遍：身份组各自合规、顺序表与身份组一一对应、「所有人」在最后。"""
        groups, order = state["groups"], state["order"]
        for group_id, record in groups.items():
            rules.check_post(_post(group_id, record))
        rules.check_order(order)
        if set(order) != set(groups) or ADMINS not in groups:
            raise ValueError("身份组与顺序表对不上")
        for agent, policy in state["agent_policies"].items():
            if (not _AGENT.fullmatch(agent) or not isinstance(policy, dict)
                    or not isinstance(policy.get("roleVersion"), str) or type(policy.get("actForMembers")) is not bool
                    or not isinstance(policy.get("autoApprove"), list)
                    or any(not isinstance(kind, str) or kind not in ALLOWABLE for kind in policy["autoApprove"])):
                raise ValueError("智能体成员权限设置无效")
        suggestions = state["join_suggestions"]
        if not isinstance(suggestions, dict) or len(suggestions) > _MAX_JOIN_SUGGESTIONS:
            raise ValueError("加入建议登记无效")
        for suggestion_id, item in suggestions.items():
            if (not isinstance(suggestion_id, str) or not _JOIN_ID.fullmatch(suggestion_id)
                    or not isinstance(item, dict) or set(item) != {"email", "note", "by", "created", "expires"}
                    or not all(isinstance(value, str) for value in item.values())
                    or login_name(item["email"]) != item["email"] or len(item["note"]) > 200
                    or not is_member_id(item["by"])):
                raise ValueError("加入建议登记无效")
        asks = state["agent_create_asks"]
        if not isinstance(asks, dict) or len(asks) > MAX_MEMBERS:
            raise ValueError("创建角色申请登记无效")
        for member_id, created in asks.items():
            if not is_member_id(member_id) or member_id not in state["members"] or not isinstance(created, str):
                raise ValueError("创建角色申请登记无效")
            moment = datetime.fromisoformat(created)
            if moment.utcoffset() != timedelta(0) or moment.isoformat(timespec="seconds") != created:
                raise ValueError("创建角色申请登记无效")
        channel_asks = state["channel_agent_asks"]
        if not isinstance(channel_asks, dict) or len(channel_asks) > MAX_CHANNEL_AGENT_ASKS:
            raise ValueError("频道角色申请登记无效")
        for request_id, item in channel_asks.items():
            if (not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id) or not isinstance(item, dict)
                    or set(item) != {"by", "channel", "staff", "created"}
                    or not all(isinstance(value, str) for value in item.values())
                    or item["by"] not in state["members"] or item["channel"] not in state["channels"]
                    or not _AGENT.fullmatch(item["staff"])):
                raise ValueError("频道角色申请登记无效")
            moment = datetime.fromisoformat(item["created"])
            if moment.utcoffset() != timedelta(0) or moment.isoformat(timespec="seconds") != item["created"]:
                raise ValueError("频道角色申请时间无效")
        from src.workflow.members.channels import check_channels
        check_channels(state)

    def _save(self, state: Dict[str, Any]) -> None:
        self._check(state)
        if self.directory.is_symlink():
            raise ValueError("成员登记目录不能是符号链接")
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / _FILE
        if path.is_symlink():
            raise ValueError("成员登记文件不能是符号链接")
        encoded = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        if len(encoded.encode("utf-8")) > _MAX_BYTES:
            raise ValueError("成员登记文件过大，未写入")
        ensure_state_gitignore(self.root)
        temporary = self.directory / f".{_FILE}.{uuid.uuid4().hex}.tmp"
        try:
            fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(encoded)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        if hasattr(os, "O_DIRECTORY"):
            try:
                dir_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError as error:
                raise _RegistryReplaced("成员登记已更新，但无法同步目录") from error

    @contextmanager
    def _locked_state(self) -> Iterator[Dict[str, Any]]:
        """Keep membership and authorization stable while committing a change."""
        with _LOCK:
            try:
                import fcntl
            except ImportError:
                yield self._load()
                return
            if self.directory.is_symlink():
                raise Damaged("成员登记目录不能是符号链接")
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / ".lock"
            fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "a+b") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                yield self._load()

    @contextmanager
    def _change(self) -> Iterator[Dict[str, Any]]:
        """读、判定与保存使用同一把锁。"""
        with self._locked_state() as state:
            yield state
            self._save(state)

    @contextmanager
    def while_member_active(self, actor: Principal) -> Iterator[None]:
        """Hold the membership check stable while another local store commits."""
        if not actor.is_member:
            raise Refused("只有在册成员能执行此操作")
        with self._locked_state() as state:
            self._actor(state, actor)
            yield

    @contextmanager
    def while_actor_current(self, actor: Principal) -> Iterator[Dict[str, Any]]:
        """Hold the current roster and roles stable during an authorized related operation."""
        with self._locked_state() as state:
            self._actor(state, actor)
            yield state

    # ── 判定用的小工具 ────────────────────────────────────────────────────────

    @staticmethod
    def _posts(state: Mapping[str, Any]) -> Dict[str, Post]:
        return {group_id: _post(group_id, record) for group_id, record in state["groups"].items()}

    @staticmethod
    def _actor(state: Mapping[str, Any], actor: Principal) -> Tuple[bool, List[str]]:
        """操作人是不是所有者、持有哪些身份组。不是所有者也不是在册成员的，一律拒绝。"""
        if actor.is_owner:
            return True, []
        member = state["members"].get(actor.id) if actor.is_member else None
        if member is None:
            raise Refused("只有所有者和在册成员能改成员登记")
        return False, list(member.get("groups") or [])

    @staticmethod
    def _member(state: Mapping[str, Any], member_id: str) -> Dict[str, Any]:
        member = state["members"].get(str(member_id))
        if member is None:
            raise Missing("没有这个成员")
        return member

    # ── 读 ────────────────────────────────────────────────────────────────────

    def snapshot(self) -> Dict[str, Any]:
        """当前登记的副本（邀请只带摘要，没有令牌本身）。"""
        with _LOCK:
            return self._load()                       # 已经是一份新副本

    def standing(self, member_id: str) -> Dict[str, Any]:
        """一个成员现在的权限：权限项集合、电脑权限级别、按身份组得到的办事级别。不在册的抛 Missing。"""
        state = self.snapshot()
        held = self._member(state, member_id).get("groups") or []
        posts = self._posts(state)
        return {"groups": [group for group in held if group in posts],
                "permissions": rules.permissions_of(held, posts),
                "computer": rules.computer_level(held, posts),
                "act": rules.act_level(held, posts)}

    # ── 用个人订阅的 agent 回不回应别人 ─────────────────────────────────────────
    # Claude Code 保留旧的共享设置。个人 Codex 的订阅与私聊始终仅所有者可用。

    def _personal_codex(self, agent_id: str) -> bool:
        from src.workflow.staff.registry import StaffRegistry

        return any(row['id'] == agent_id and row.get('engine') == 'codex'
                   for row in StaffRegistry(self.root).members())

    def plan_shared(self, agent_id: str) -> bool:
        agent = str(agent_id)
        return agent in self.snapshot()["plans_shared"] and not self._personal_codex(agent)

    def share_plan(self, actor: Principal, agent_id: str, shared: bool, *, now: Optional[datetime] = None) -> None:
        """打开或关上。调用方负责先让所有者看过条款提示，并记审计。"""
        agent = str(agent_id)
        if not _AGENT.fullmatch(agent):
            raise ValueError("agent 标识无效")
        if not actor.is_owner:
            raise Refused("只有所有者能决定自己的订阅回不回应别人")
        if shared and self._personal_codex(agent):
            raise Refused("个人 Codex 的订阅仅供所有者使用")
        with self._change() as state:
            if shared:
                state["plans_shared"][agent] = {"at": _iso(now or _now())}
            else:
                state["plans_shared"].pop(agent, None)

    def act_level_on(self, agent_id: str, principal: Principal) -> str:
        """这个人对这一个 agent 的办事级别。所有者最高；不在册的成员、没有真人发起的，不能对话。"""
        if principal.is_owner:
            return rules.ACT_LEVELS[-1]
        if not principal.is_member:
            return "none"
        try:
            return self.member_act_level_on(agent_id, principal.id)
        except Missing:
            return "none"

    def member_has(self, member_id: str, permission: str) -> bool:
        """在册成员现在有没有这个权限项。不在册、登记读不出来都按没有；权限项写错是代码错误，照常抛。"""
        if permission not in rules.PERMISSIONS:
            raise ValueError(f"没有这个权限项：{permission!r}")
        try:
            state = self.snapshot()
            held = self._member(state, str(member_id)).get("groups") or []
        except (Missing, Damaged, OSError):
            return False
        return rules.has(permission, held, self._posts(state))

    def member_groups(self, member_id: str) -> FrozenSet[str]:
        """在册成员现在持有的身份组（含自动持有的「所有人」）。不在册、登记读不出来都是空集。"""
        try:
            state = self.snapshot()
            held = self._member(state, str(member_id)).get("groups") or []
        except (Missing, Damaged, OSError):
            return frozenset()
        return frozenset(str(group) for group in held if group in state["groups"]) | {rules.EVERYONE}

    def member_act_level_on(self, agent_id: str, member_id: str, *, required_permission: Optional[str] = None,
                            requires_shared_plan: bool = False) -> str:
        """在同一份快照核对成员、所需的权限项和对智能体的办事级别。不在册的抛 Missing。"""
        state = self.snapshot()
        held = self._member(state, member_id).get("groups") or []
        if self._personal_codex(str(agent_id)):
            return "none"
        posts = self._posts(state)
        if required_permission is not None and not rules.has(required_permission, held, posts):
            return "none"
        if requires_shared_plan and str(agent_id) not in state["plans_shared"]:
            return "none"
        return _member_act_level(state, str(agent_id), member_id, held, posts)

    # ── 身份组 ────────────────────────────────────────────────────────────────

    def create_group(self, actor: Principal, name: str, *, items: Iterable[str] = (), computer: str = "none",
                     act: str = rules.ACT_DEFAULT, before: Optional[str] = None,
                     look: Optional[Mapping[str, Any]] = None) -> str:
        """新建身份组，放在 before 之前（默认放在「所有人」之前，也就是自定义身份组的最后）。"""
        with self._change() as state:
            owner, held = self._actor(state, actor)
            if len(state["groups"]) >= MAX_GROUPS:
                raise ValueError("身份组太多了")
            group_id = f"g_{uuid.uuid4().hex[:12]}"
            wanted = frozenset(str(item) for item in items)
            post = Post(group_id, wanted, str(computer), str(act))
            rules.check_post(post)
            anchor = before or EVERYONE
            if anchor not in state["order"]:
                raise Missing("没有这个身份组")
            order = list(state["order"])
            order.insert(order.index(anchor), group_id)
            posts = self._posts(state)
            if not rules.may_change_post(held, group_id, posts, order, before=frozenset(), after=wanted, owner=owner):
                raise Refused("不能新建这个身份组：位置要排在你之后，权限项要是你自己有的")
            self._check_levels(state, held, posts, owner, computer=post.computer, act=post.act)
            state["groups"][group_id] = {"name": _name(name, "身份组名字"), "items": sorted(wanted),
                                         "computer": post.computer, "act": post.act, "look": _look(look)}
            state["order"] = order
            return group_id

    @staticmethod
    def _check_levels(state: Mapping[str, Any], held: List[str], posts: Mapping[str, Post], owner: bool, *,
                      computer: Optional[str] = None, act: Optional[str] = None) -> None:
        """身份组上的两条阶梯也不能给出自己没有的：定出去的级别不高于操作人自己按身份组得到的。"""
        if owner:
            return
        if computer is not None and not rules.computer_level_at_most(computer, rules.computer_level(held, posts)):
            raise Refused("电脑权限级别不能高于你自己的")
        if act is not None and rules.ACT_LEVELS.index(act) > rules.ACT_LEVELS.index(rules.act_level(held, posts)):
            raise Refused("办事级别不能高于你自己的")

    def _checked_post_change(self, state: Mapping[str, Any], owner: bool, held: List[str],
                             posts: Mapping[str, Post], current: Post, *, items: frozenset[str] | None,
                             computer: str | None, act: str | None) -> Post:
        changed = Post(current.id, current.items if items is None else items,
                       current.computer if computer is None else str(computer),
                       current.act if act is None else str(act))
        rules.check_post(changed)
        if not rules.may_change_post(held, current.id, posts, state["order"], before=current.items,
                                     after=changed.items, owner=owner):
            raise Refused("不能改这个身份组：它要排在你之后，改动的权限项要是你自己有的")
        self._check_levels(state, held, posts, owner,
                           computer=None if computer is None else changed.computer,
                           act=None if act is None else changed.act)
        return changed

    def change_group(self, actor: Principal, group_id: str, *, name: Optional[str] = None,
                     items: Optional[Iterable[str]] = None, computer: Optional[str] = None,
                     act: Optional[str] = None, look: Optional[Mapping[str, Any]] = None) -> None:
        """改一个身份组；没给的字段不动。look 给了就并进现有的展示信息。"""
        with self._change() as state:
            owner, held = self._actor(state, actor)
            record = state["groups"].get(str(group_id))
            if record is None:
                raise Missing("没有这个身份组")
            posts = self._posts(state)
            if group_id == ADMINS and (items is not None or computer is not None or act is not None):
                raise ValueError("「管理员」身份组的权限是固定的，只能改名字")
            changed = self._checked_post_change(state, owner, held, posts, posts[group_id],
                                                items=None if items is None else frozenset(str(item) for item in items),
                                                computer=computer, act=act)
            if name is not None:
                record["name"] = _name(name, "身份组名字")
            if look is not None:
                record["look"] = _look({**(record.get("look") or {}), **look})
            record.update(items=sorted(changed.items), computer=changed.computer, act=changed.act)
        if changed.items != posts[group_id].items or changed.act != posts[group_id].act:
            from src.workflow.members import inbox_events
            inbox_events.notify_workspace(self.root)

    def set_permission_row(self, actor: Principal, item: str | None, everyone: int,
                           levels: Mapping[str, int]) -> Dict[str, Any]:
        """Edit one permission or the computer ladder for all writable groups in a single commit.

        Needs space.manage_posts (ADR-039). Only groups whose value actually changes are checked against
        the actor's rank and own permissions, so groups above the actor may stay as they are."""
        if item is not None and (item not in rules.PERMISSIONS or item == ADMIN):
            raise ValueError("没有这个权限项")
        max_level = len(rules.COMPUTER_LEVELS) - 1 if item is None else 1
        if any(type(level) is not int or not 0 <= level <= max_level for level in (*levels.values(), everyone)):
            raise ValueError("权限级别不在可选范围内")

        with self._change() as state:
            owner, held = self._actor(state, actor)
            posts = self._posts(state)
            if not rules.has("space.manage_posts", held, posts, owner=owner):
                raise Refused("批量改身份组权限要有「管理身份组」权限")
            for group_id in levels:
                if group_id not in posts:
                    raise Missing("没有这个身份组")
                if group_id == EVERYONE or ADMIN in posts[group_id].items:
                    raise ValueError("只接受普通的自定义身份组，请单独设置「所有人」")
            for group_id, current in posts.items():
                if ADMIN in current.items:
                    continue
                level = everyone if group_id == EVERYONE else levels.get(group_id, 0)
                if item is None:
                    items, computer = None, rules.COMPUTER_LEVELS[level]
                    if computer == current.computer:
                        continue
                else:
                    items = current.items | {item} if level else current.items - {item}
                    computer = None
                    if items == current.items:
                        continue
                changed = self._checked_post_change(state, owner, held, posts, current,
                                                    items=items, computer=computer, act=None)
                if changed != current:
                    state["groups"][group_id].update(items=sorted(changed.items), computer=changed.computer)
        if item is not None:
            from src.workflow.members import inbox_events
            inbox_events.notify_workspace(self.root)
        return state

    def delete_group(self, actor: Principal, group_id: str) -> None:
        """删除身份组。持有它的成员随之失去它；带着它的邀请在接受时自动跳过它。"""
        with self._change() as state:
            owner, held = self._actor(state, actor)
            if group_id in (EVERYONE, ADMINS):
                raise ValueError("内置的身份组不能删除")
            if group_id not in state["groups"]:
                raise Missing("没有这个身份组")
            posts = self._posts(state)
            if not rules.may_change_post(held, group_id, posts, state["order"], before=posts[group_id].items,
                                         after=frozenset(), owner=owner):
                raise Refused("不能删除这个身份组")
            del state["groups"][group_id]
            state["order"] = [item for item in state["order"] if item != group_id]
            for member in state["members"].values():
                member["groups"] = [item for item in member.get("groups") or [] if item != group_id]
            for channel in state["channels"].values():
                channel["audience_roles"] = [role for role in channel["audience_roles"] if role != group_id]
                channel["overrides"] = [item for item in channel["overrides"]
                                        if item["target"] != {"type": "role", "id": group_id}]
            for member_id in state["members"]:
                self._prune_department_membership(state, member_id)
        from src.workflow.members import inbox_events
        inbox_events.notify_workspace(self.root)

    def reorder_groups(self, actor: Principal, order: Iterable[str]) -> None:
        with self._change() as state:
            owner, held = self._actor(state, actor)
            wanted = [str(item) for item in order]
            if not rules.may_reorder(held, state["order"], wanted, self._posts(state), owner=owner):
                raise Refused("不能这样调整先后：只能动排在你之后的身份组，「所有人」留在最后")
            state["order"] = wanted

    # ── 成员 ──────────────────────────────────────────────────────────────────

    def set_member_groups(self, actor: Principal, member_id: str, groups: Iterable[str]) -> List[str]:
        """把一个成员的身份组改成给定的这些。加上的和拿掉的每一个，操作人都得授予得了。"""
        with self._change() as state:
            owner, held = self._actor(state, actor)
            member = self._member(state, member_id)
            posts = self._posts(state)
            wanted = list(dict.fromkeys(str(group) for group in groups if group != EVERYONE))
            current = [group for group in member.get("groups") or [] if group in posts]
            self._check_member_group_changes(owner, held, posts, state["order"], current, wanted)
            member["groups"] = wanted
            self._prune_department_membership(state, str(member_id))
        if set(current) != set(wanted):
            from src.workflow.members import inbox_events
            inbox_events.notify_member(self.root, member_id)
        return wanted

    @staticmethod
    def _check_member_group_changes(owner, held, posts, order, current, wanted) -> None:
        for group in set(wanted) ^ set(current):
            if not rules.may_grant(held, group, posts, order, target_held=current, owner=owner):
                raise Refused(f"不能授予或收回身份组 {group}")

    def check_group_grants(self, actor: Principal, group_id: str, member_ids: Iterable[str]) -> None:
        """按同一份登记预查给这些成员授予身份组，实际保存时仍重新核对。"""
        state = self.snapshot()
        owner, held = self._actor(state, actor)
        posts = self._posts(state)
        if group_id not in posts:
            raise Missing("没有这个身份组")
        for member_id in dict.fromkeys(member_ids):
            member = self._member(state, member_id)
            current = [group for group in member.get("groups") or [] if group in posts]
            wanted = current if group_id == EVERYONE else [*current, group_id]
            self._check_member_group_changes(owner, held, posts, state["order"], current, wanted)

    @classmethod
    def _prune_department_membership(cls, state, member_id):
        held = state["members"][member_id].get("groups") or []
        privileged = rules.has(ADMIN, held, cls._posts(state))
        for channel in state["channels"].values():
            if channel["kind"] == "department" and not rules.channel_visible(
                    "department", channel["audience_roles"], held, joined=False, privileged=privileged):
                channel["joined"].pop(member_id, None)

    def set_member_email(self, member_id: str, address: str) -> None:
        """成员改了登录邮箱：登记上的邮箱跟着换（查重、名单都看它）。"""
        with self._change() as state:
            member = state["members"].get(str(member_id))
            if member is not None:
                member["email"] = address

    def remove_member(self, actor: Principal, member_id: str) -> None:
        """把成员移出空间；在各个 agent 上单独给他定的级别一并清掉。成员也可以自己退出。"""
        with self._change() as state:
            owner, held = self._actor(state, actor)
            member = self._member(state, member_id)
            leaving = actor.is_member and actor.id == str(member_id)
            if not leaving and not rules.may_remove_member(held, member.get("groups") or [], self._posts(state),
                                                           state["order"], owner=owner):
                raise Refused("不能移除这个成员")
            del state["members"][str(member_id)]
            state["join_suggestions"] = {key: item for key, item in state["join_suggestions"].items()
                                         if item["by"] != str(member_id)}
            state["agent_create_asks"].pop(str(member_id), None)
            state["channel_agent_asks"] = {key: item for key, item in state["channel_agent_asks"].items()
                                           if item["by"] != str(member_id)}
            for agent_id in list(state["agent_levels"]):
                state["agent_levels"][agent_id].pop(str(member_id), None)
                if not state["agent_levels"][agent_id]:
                    del state["agent_levels"][agent_id]
            for audience in state["agent_audiences"].values():
                if str(member_id) in audience.get("userIds", []):
                    audience["userIds"].remove(str(member_id))
            for channel in state["channels"].values():
                channel["joined"].pop(str(member_id), None)
                channel["overrides"] = [item for item in channel["overrides"]
                                        if item["target"] != {"type": "person", "id": str(member_id)}]
        # 他的收件箱一并删掉（ADR-032）：登记已经保存，删不掉只记日志，下次移出或清理时再删
        from src.workflow.members import inbox_events, member_inbox, personal_space
        from src.workflow.members.channel_history import ChannelHistory
        from src.workflow.members.person_mentions import exists as has_person_mentions
        try:
            member_inbox.discard(self.root, str(member_id))
        except (OSError, ValueError):
            _LOG.warning("移出成员后没能删掉他的收件箱")
        try:
            history = ChannelHistory(self.directory, "")
            with self._locked_state() as state, history.database() as conn:
                cleanup = member_id not in state["members"] and has_person_mentions(conn)
                if cleanup:
                    with history.database(write=True) as writer:
                        writer.execute("DELETE FROM person_mentions WHERE recipient=?", (member_id,))
                        writer.execute("DELETE FROM person_mention_progress_policies WHERE recipient=?", (member_id,))
        except (Damaged, OSError):
            _LOG.warning("移出成员后没能删掉他的频道请求")
        inbox_events.notify_member(self.root, member_id)
        # 个人空间保留 7 天再删（主人 2026-11-30 定），这期间不再给这个 id 建
        try:
            personal_space.schedule_deletion(self.root, str(member_id))
        except (OSError, ValueError):
            _LOG.warning("移出成员后没能登记删除他的个人空间")

    def channels_created_by(self, person: str) -> list[str]:
        """这个人（成员 id，所有者是 "owner"）建的团队频道。"""
        return [channel_id for channel_id, channel in self.snapshot()["channels"].items()
                if channel.get("creator") == person]

    def hand_over_channels(self, person: str, heir: str) -> int:
        """离职交接：他建的频道，创建者改成接手人（"owner" 或成员 id），返回改了几个。

        创建者的那份额外权限只在接手人加入了这个频道时才有（TeamChannels._access），所以不必先看接手人读不读得到。"""
        if not person or not heir or person == heir:
            raise ValueError("交接要有两个不同的人")
        with self._change() as state:
            if heir != "owner" and heir not in state["members"]:
                raise Missing("接手人不在册")
            changed = 0
            for channel in state["channels"].values():
                if channel.get("creator") == person:
                    channel["creator"] = heir
                    changed += 1
            return changed

    def request_agent_creation(self, actor: Principal) -> None:
        """Deliver an inbox request without creating a role, changing an identity group, or granting anything."""
        with self._locked_state() as state:
            owner, held = self._actor(state, actor)
            if owner or rules.has("roles.create_own", held, self._posts(state)):
                raise Refused("你已有创建角色入口，无须发送申请")
            now = _now()
            asks = state["agent_create_asks"]
            previous = asks.get(actor.id)
            if previous is not None and now - datetime.fromisoformat(previous) < ADMIN_ASK_COOLDOWN:
                return
            asks[actor.id] = _iso(now)
            self._save(state)

    def agent_creation_requests(self) -> dict[str, str]:
        """Local inbox projection for the owner. Records have no email or request body."""
        state = self.snapshot()
        oldest = _iso(_now() - ADMIN_ASK_TTL)
        return {member_id: created for member_id, created in state["agent_create_asks"].items()
                if created > oldest}

    # ── 邀请 ──────────────────────────────────────────────────────────────────

    def invite(self, actor: Principal, *, groups: Iterable[str] = (), days: int = INVITE_DAYS_DEFAULT,
               note: str = "", email: str = "", now: Optional[datetime] = None,
               member_id: str = "") -> Tuple[str, str]:
        """发一份邀请，返回（邀请 id，令牌）。令牌只在这里出现一次，登记里只留它的摘要。

        写了 email 的邀请只有那个邮箱的账号能接受；同一个邮箱只留最新的一份邀请。
        ``member_id`` 只给所有者转让（``owner-handover``，服务器本机命令）用：给前任预留成员标识，他接受后频道里
        原来的发言归回他名下。网页与手机的邀请接口都不传它。"""
        address = login_name(email) if email else ""
        if type(days) is not int or not 1 <= days <= INVITE_DAYS_MAX:
            raise ValueError(f"邀请有效期是 1 到 {INVITE_DAYS_MAX} 天")
        if member_id and not (address and is_member_id(member_id)):
            raise ValueError("预留成员标识只给写了邮箱的邀请")
        with self._change() as state:
            if member_id in state["members"]:
                raise ValueError("成员标识已占用")
            invitation_id, token = self._issue_invitation(state, actor, address, groups, days, note,
                                                          now or _now())
            if member_id:
                state["invitations"][invitation_id]["member"] = member_id
            return invitation_id, token

    def _issue_invitation(self, state: Dict[str, Any], actor: Principal, address: str, groups: Iterable[str],
                          days: int, note: str, moment: datetime) -> Tuple[str, str]:
        owner, held = self._actor(state, actor)
        self._drop_expired(state, moment)
        if address:
            if any(member.get("email") == address for member in state["members"].values()):
                raise ValueError("这个邮箱已经是成员了")
            for stale in [key for key, item in state["invitations"].items() if item.get("email") == address]:
                del state["invitations"][stale]
        if len(state["invitations"]) >= MAX_INVITATIONS:
            raise ValueError("还没用掉的邀请太多了，先撤回一些")
        try:
            chosen = rules.invite_posts(held, groups, self._posts(state), state["order"], owner=owner)
        except PermissionError as error:
            raise Refused(str(error)) from error
        invitation_id, token = f"i_{uuid.uuid4().hex[:12]}", secrets.token_urlsafe(32)
        state["invitations"][invitation_id] = {
            "digest": _digest(token), "groups": chosen, "by": actor.id, "note": str(note or "")[:200],
            "email": address, "by_kind": actor.kind,
            "created": _iso(moment), "expires": _iso(moment + timedelta(days=days))}
        return invitation_id, token

    # ── 在册成员向所有者推荐人选 ───────────────────────────────────────────

    @staticmethod
    def _open_join_suggestions(state: Mapping[str, Any], moment: datetime) -> Dict[str, Any]:
        stamp = _iso(moment)
        return {key: item for key, item in state["join_suggestions"].items()
                if item["expires"] > stamp and item["by"] in state["members"]}

    def reviews_joins(self, state: Mapping[str, Any], actor: Principal) -> bool:
        """能不能处理加入申请（看全部、批准、拒绝）：所有者，或持有「管理成员」（ADR-039）。"""
        owner, held = self._actor(state, actor)
        return rules.has("space.manage_members", held, self._posts(state), owner=owner)

    def may_issue(self, state: Mapping[str, Any], actor: Principal, groups: Iterable[str]) -> bool:
        """这份邀请（带这些身份组）发起人自己能不能发：要有「邀请」，带的身份组都要授予得了。

        邀请链接和邮箱邀请的新链接会交回给操作的人，所以看、续、换链都按这一条：
        管理员拿不到一条能让人当上比自己还高的身份组的链接。"""
        try:
            owner, held = self._actor(state, actor)
        except Refused:
            return False
        try:
            rules.invite_posts(held, groups, self._posts(state), state["order"], owner=owner)
        except PermissionError:
            return False
        return True

    def join_suggestions(self, actor: Principal, *, everyone: bool = False) -> Dict[str, Any]:
        """everyone：处理申请的人看全部（要能处理申请）；否则成员只看自己提的。"""
        state = self.snapshot()
        owner, _ = self._actor(state, actor)
        if everyone and not self.reviews_joins(state, actor):
            raise Refused("处理加入申请要有「管理成员」权限")
        pending = self._open_join_suggestions(state, _now())
        if owner or everyone:
            for item in pending.values():
                item["suggested_by"] = state["members"][item["by"]]["name"]
            return pending
        return {key: item for key, item in pending.items() if item["by"] == actor.id}

    def suggest_join(self, actor: Principal, email: str, note: str) -> str:
        try:
            address = login_name(email)
        except ValueError as error:
            raise JoinSuggestionConflict("join.invalid_email", "邮箱格式不对") from error
        if not isinstance(note, str) or len(note) > 200:
            raise ValueError("加入建议的备注最长 200 字")
        note = note.strip()
        with self._locked_state() as state:
            owner, held = self._actor(state, actor)
            if owner or rules.has("space.invite", held, self._posts(state)):
                raise Refused("已有邀请权限，请直接邀请")
            moment = _now()
            pending = self._open_join_suggestions(state, moment)
            mine = [(key, item) for key, item in pending.items() if item["by"] == actor.id]
            for key, item in mine:
                if item["email"] == address:
                    if item["note"] == note:
                        return key
                    raise JoinSuggestionConflict("join.waiting", "你已为此邮箱提交建议，可先撤回原建议")
            if len(mine) >= _MAX_JOIN_SUGGESTIONS_PER_MEMBER or len(pending) >= _MAX_JOIN_SUGGESTIONS:
                raise JoinSuggestionConflict("join.full", "待核对的加入建议太多了")
            suggestion_id = f"j_{uuid.uuid4().hex}"
            pending[suggestion_id] = {"email": address, "note": note, "by": actor.id, "created": _iso(moment),
                                      "expires": _iso(moment + timedelta(days=_JOIN_SUGGESTION_DAYS))}
            state["join_suggestions"] = pending
            self._save(state)
            return suggestion_id

    def close_join_suggestion(self, actor: Principal, suggestion_id: str, *, review: bool = False) -> None:
        with self._change() as state:
            owner, _ = self._actor(state, actor)
            if review and not self.reviews_joins(state, actor):
                raise Refused("拒绝建议要有「管理成员」权限，成员可撤回自己的建议")
            if not review and owner:
                raise Refused("所有者处理建议请用拒绝")
            pending = self._open_join_suggestions(state, _now())
            item = pending.get(suggestion_id)
            if review and item is None:
                raise JoinSuggestionConflict("join.answered", "建议已处理或过期")
            if item is None or (not review and item["by"] != actor.id):
                raise Missing("没有这份建议")
            del pending[suggestion_id]
            state["join_suggestions"] = pending

    def approve_join_suggestion(self, actor: Principal, suggestion_id: str) -> str:
        """批准成员的推荐：发一份不带身份组的邮箱邀请。要能处理申请，发邀请本身还要有「邀请」。"""
        with self._change() as state:
            if not self.reviews_joins(state, actor):
                raise Refused("批准加入建议要有「管理成员」权限")
            moment = _now()
            pending = self._open_join_suggestions(state, moment)
            item = pending.get(suggestion_id)
            if item is None:
                raise JoinSuggestionConflict("join.answered", "建议已处理或过期")
            address = item["email"]
            if any(member.get("email") == address for member in state["members"].values()):
                raise JoinSuggestionConflict("join.member", "这个邮箱已经是成员")
            if any(invite.get("email") == address and invite.get("expires", "") > _iso(moment)
                   for invite in state["invitations"].values()):
                raise JoinSuggestionConflict("join.invited", "已有有效邀请，请继续使用原邀请")
            _, token = self._issue_invitation(state, actor, address, (), INVITE_DAYS_DEFAULT, "", moment)
            del pending[suggestion_id]
            state["join_suggestions"] = pending
            return token

    @staticmethod
    def _drop_expired(state: Dict[str, Any], moment: datetime) -> None:
        stamp = _iso(moment)
        for invitation_id in [key for key, item in state["invitations"].items()
                              if str(item.get("expires") or "") <= stamp]:
            del state["invitations"][invitation_id]

    def update_invitation(self, actor: Principal, invitation_id: str, groups: Iterable[str]) -> List[str]:
        """改一份还没用掉的邀请给的身份组：同一个链接，不重发。谁能改和撤回一样（发的人自己，或有「管理成员」的人）；
        给哪些身份组照发邀请时的规矩核对（不能给超过自己的）。"""
        with self._change() as state:
            owner, held = self._actor(state, actor)
            self._drop_expired(state, _now())
            invitation = state["invitations"].get(str(invitation_id))
            if invitation is None:
                raise Missing("没有这份邀请")
            mine = actor.is_member and invitation.get("by") == actor.id
            if not (owner or mine or rules.has("space.manage_members", held, self._posts(state))):
                raise Refused("不能改别人发的邀请")
            try:
                chosen = rules.invite_posts(held, groups, self._posts(state), state["order"], owner=owner)
            except PermissionError as error:
                raise Refused(str(error)) from error
            invitation["groups"] = chosen
            return list(chosen)

    def revoke_invitation(self, actor: Principal, invitation_id: str) -> None:
        """撤回邀请：发出的人自己，或有「管理成员」的人。"""
        with self._change() as state:
            owner, held = self._actor(state, actor)
            invitation = state["invitations"].get(str(invitation_id))
            if invitation is None:
                raise Missing("没有这份邀请")
            mine = actor.is_member and invitation.get("by") == actor.id
            if not (owner or mine or rules.has("space.manage_members", held, self._posts(state))):
                raise Refused("不能撤回别人发的邀请")
            del state["invitations"][str(invitation_id)]

    @classmethod
    def _rotatable_email_invitation(cls, state: Mapping[str, Any], invitation_id: str,
                                   moment: datetime) -> Tuple[Dict[str, Any], List[str]]:
        invitation = state["invitations"].get(invitation_id)
        if invitation is None:
            raise Missing("没有这份邀请")
        if not isinstance(invitation, dict):
            raise Damaged("邀请登记无效")
        email = invitation.get("email")
        if email == "":
            raise Missing("没有这份邮箱邀请")
        expires_at = invitation.get("expires")
        try:
            if login_name(email) != email or not isinstance(expires_at, str):
                raise ValueError
            expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            if expiry.tzinfo is None:
                raise ValueError
        except ValueError as error:
            raise Damaged("邮箱邀请登记无效") from error
        if expiry <= moment:
            raise Missing("邀请已过期，请重新创建邮箱邀请")
        digest = invitation.get("digest")
        groups = invitation.get("groups")
        if (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
                or not isinstance(groups, list) or any(not isinstance(group, str) for group in groups)):
            raise Damaged("邮箱邀请登记无效")
        return invitation, cls._invited_groups(state, invitation)

    def may_rotate(self, state: Mapping[str, Any], actor: Principal, invitation: Mapping[str, Any],
                   groups: Iterable[str]) -> bool:
        """能不能为这份邀请换链：所有者；或成员是发出人 / 持有「管理成员」，且这份邀请他自己发得了。"""
        try:
            owner, held = self._actor(state, actor)
        except Refused:
            return False
        if owner:
            return True
        mine = invitation.get("by") == actor.id
        return ((mine or rules.has("space.manage_members", held, self._posts(state)))
                and self.may_issue(state, actor, groups))

    @classmethod
    def can_rotate_email_invitation(cls, state: Mapping[str, Any], invitation_id: str, moment: datetime) -> bool:
        """同一份登记快照中，这份邀请是否可更换链接。调用处另核对所有者证明。"""
        try:
            cls._rotatable_email_invitation(state, invitation_id, moment)
        except (Missing, Damaged):
            return False
        return True

    def rotate_email_invitation(self, actor: Principal, invitation_id: str) -> Tuple[str, str]:
        """为仍有效的邮箱邀请换令牌。保留原邮箱、有效角色、邀请人和日期。

        所有者都能换；成员要是自己发的或持有「管理成员」，而且这份邀请他自己发得了（新链接交回给他）。"""
        with self._locked_state() as state:
            invitation, groups = self._rotatable_email_invitation(state, invitation_id, _now())
            if not self.may_rotate(state, actor, invitation, groups):
                raise Refused("不能更换这份邮箱邀请的链接")
            token = secrets.token_urlsafe(32)
            invitation.update(digest=_digest(token), groups=groups)
            try:
                self._save(state)
            except _RegistryReplaced:
                # 文件已经换过。返回这次的新令牌，避免报告失败后主人只剩失效的旧链接。
                _LOG.warning("邮箱邀请已换链，但成员登记目录同步失败")
            return token, invitation["expires"]

    @staticmethod
    def _invited_groups(state: Mapping[str, Any], invitation: Mapping[str, Any]) -> List[str]:
        posts = MemberRegistry._posts(state)
        invited = rules.accepted_posts(invitation.get("groups") or [], posts)
        issuer = invitation.get("by")
        kind = invitation.get("by_kind")
        if kind is None and isinstance(issuer, str) and issuer:
            # Version-one invitations used the generated member id or the owner's UI id.
            kind = MEMBER if is_member_id(issuer) else OWNER
        if kind == OWNER:
            return invited
        member = state["members"].get(issuer) if kind == MEMBER and isinstance(issuer, str) else None
        if member is not None:
            try:
                return rules.invite_posts(member.get("groups") or [], invited, posts, state["order"])
            except PermissionError:
                pass
        raise Missing("邀请权限已变化，请让有权限的人重新发送")

    def invitation(self, token: str, *, now: Optional[datetime] = None,
                   expired: bool = False) -> Optional[Dict[str, Any]]:
        """凭令牌只读邀请。默认查有效邀请，也可查尚未清理的过期邮箱邀请。"""
        moment = (now or _now()).astimezone(timezone.utc)
        digest = _digest(str(token or ""))
        stamp = _iso(moment)
        state = self.snapshot()
        for invitation_id, item in state["invitations"].items():
            if not secrets.compare_digest(str(item.get("digest") or ""), digest):
                continue
            ends = str(item.get("expires") or "")
            if expired:
                if not isinstance(item.get("email"), str) or not item["email"]:
                    continue
                try:
                    expiry = datetime.fromisoformat(ends.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if expiry.tzinfo is None or expiry > moment:
                    continue
            elif ends <= stamp:
                continue
            try:
                groups = self._invited_groups(state, item)
            except Missing:
                return None
            return {**item, "groups": groups, "id": invitation_id}
        return None

    def accepted_invitation_at(self, token: str, member_id: str, account_id: str) -> Optional[str]:
        """仅在原有效期内，返回该成员用这一份邀请加入的时间。"""
        if not member_id or not account_id:
            return None
        record = self.snapshot()["members"].get(member_id)
        if record is None or record.get("account") != account_id:
            return None
        receipt = record.get("invitation_receipt")
        if not isinstance(receipt, dict):
            return None
        digest, expires = receipt.get("digest"), receipt.get("expires")
        if (not isinstance(expires, str) or not isinstance(digest, str)
                or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            return None
        if not secrets.compare_digest(digest, _digest(token)):
            return None
        try:
            expiry = datetime.fromisoformat(expires.replace("Z", "+00:00"))
        except ValueError:
            return None
        return record.get("joined") if expiry.tzinfo is not None and expiry > _now() else None

    def manages(self, actor: Principal, member_id: str) -> bool:
        """操作人管不管得了这个成员（重置他的密码、移除他）：所有者，或有「管理成员」且排在他之前。"""
        state = self.snapshot()
        member = state["members"].get(str(member_id))
        if member is None:
            raise Missing("没有这个成员")
        try:
            owner, held = self._actor(state, actor)
        except Refused:
            return False
        return rules.may_remove_member(held, member.get("groups") or [], self._posts(state), state["order"],
                                       owner=owner)

    def accept_invitation(self, token: str, name: str, *, email: str = "", account: str = "",
                          now: Optional[datetime] = None) -> str:
        """凭令牌加入，返回新成员的 id。邀请用一次就作废；发出后被删掉的身份组自动跳过。

        邀请写了邮箱的，接受的人必须是那个邮箱（email 由入口从已登录的账号取，不取请求里的）。"""
        with self._change() as state:
            return self._accept_invitation(state, token, name, email=email, account=account,
                                           moment=now or _now(), member_id=f"m_{uuid.uuid4().hex[:12]}")

    def _accept_invitation(self, state: Dict[str, Any], token: str, name: str, *, email: str, account: str,
                           moment: datetime, member_id: str) -> str:
        self._drop_expired(state, moment)
        digest = _digest(str(token or ""))
        found = next((key for key, item in state["invitations"].items()
                      if secrets.compare_digest(str(item.get("digest") or ""), digest)), None)
        if found is None:
            raise Missing("邀请不存在或已失效")
        if len(state["members"]) >= MAX_MEMBERS:
            raise ValueError("成员数已到上限")
        reserved = state["invitations"][found].get("member")
        if is_member_id(reserved) and reserved not in state["members"]:
            member_id = reserved             # 所有者转让时给前任预留的标识
        if member_id in state["members"]:
            raise ValueError("成员标识已占用")
        wanted = str(state["invitations"][found].get("email") or "")
        if wanted and wanted != str(email or ""):
            raise Refused("这份邀请是发给另一个邮箱的")
        groups = self._invited_groups(state, state["invitations"][found])
        invitation = state["invitations"].pop(found)
        record: Dict[str, Any] = {
            "name": _name(name, "名字"), "joined": _iso(moment), "invited_by": str(invitation.get("by") or ""),
            "email": str(email or ""), "account": str(account or ""),
            "groups": groups}
        if wanted and account:
            # 消费邀请时，回执和成员记录一起落盘。
            record["invitation_receipt"] = {"digest": digest, "expires": invitation["expires"]}
        state["members"][member_id] = record
        return member_id

    def provision_external_member(
        self,
        *,
        name: str,
        email: str,
        account: str,
        issuer: str,
        now: Optional[datetime] = None,
    ) -> str:
        """企业通用 OIDC 自动开通成员（仅授予 EVERYONE 身份组，绝不授予管理员或所有者权限）。"""
        with self._change() as state:
            if len(state["members"]) >= MAX_MEMBERS:
                raise ValueError("成员数已到上限")
            member_id = f"m_{uuid.uuid4().hex[:12]}"
            state["members"][member_id] = {
                "name": _name(name, "名字"),
                "joined": _iso(now or _now()),
                "invited_by": f"oidc:{str(issuer or '')[:120]}",
                "email": login_name(email),
                "account": str(account or ""),
                "groups": [EVERYONE],
            }
            return member_id

    # ── 对单个 agent 单独定级别 ───────────────────────────────────────────────

    def audience(self, agent_id: str) -> Dict[str, Any]:
        """这个 agent 的受众；没设过是所有人。"""
        agent = str(agent_id)
        if self._personal_codex(agent):
            return {"mode": "owner", "userIds": [], "roleIds": []}
        found = self.snapshot()["agent_audiences"].get(agent)
        return dict(found) if isinstance(found, dict) else {"mode": "everyone", "userIds": [], "roleIds": []}

    def set_audience(self, actor: Principal, agent_id: str, audience: Mapping[str, Any]) -> Dict[str, Any]:
        """定谁能和这个 agent 对话。现在只有所有者能定（agent 都是所有者的）。"""
        agent = str(agent_id)
        if not _AGENT.fullmatch(agent):
            raise ValueError("agent 标识无效")
        private = self._personal_codex(agent)
        with self._change() as state:
            owner, _held = self._actor(state, actor)
            if not owner:
                raise Refused("只有所有者能定谁能和 agent 对话")
            checked = rules.check_audience(audience, state["members"], state["groups"])
            if private and checked["mode"] != "owner":
                raise Refused("个人 Codex 只回应所有者")
            if checked["mode"] == "everyone":
                state["agent_audiences"].pop(agent, None)
            else:
                state["agent_audiences"][agent] = checked
            return dict(checked)

    def forget_agent(self, actor: Principal, agent_id: str) -> None:
        """agent 彻底删除时清掉受众、成员权限和订阅共享设置。"""
        agent = str(agent_id)
        with self._change() as state:
            owner, _held = self._actor(state, actor)
            if not owner:
                raise Refused("只有所有者能删除 agent")
            for key in ("agent_audiences", "agent_levels", "plans_shared", "agent_policies"):
                state[key].pop(agent, None)

    @staticmethod
    def _agent_policy(state, agent, role_version):
        entry = state["agent_policies"].get(agent, {})
        if entry.get("roleVersion") != role_version:
            return {"roleVersion": role_version, "actForMembers": False, "autoApprove": []}
        return dict(entry)

    def member_execution_policy(self, agent, principal, role_version, *, requires_shared_plan=False):
        """Read membership, audience, subscription sharing, and policy from one snapshot."""
        state = self.snapshot()
        member = state["members"].get(principal.id) if principal.is_member else None
        if member is None or (requires_shared_plan and agent not in state["plans_shared"]):
            return "none", False, frozenset()
        level = _member_act_level(state, agent, principal.id, member.get("groups") or [], self._posts(state))
        policy = self._agent_policy(state, agent, role_version)
        return level, policy["actForMembers"], frozenset(policy["autoApprove"])

    @staticmethod
    def _policy_access(state, actor, agent, role):
        owner, held = MemberRegistry._actor(state, actor)
        posts = MemberRegistry._posts(state)
        level = _member_act_level(state, agent, actor.id, held, posts) if not owner else "execute"
        grants = role["grants"]
        can_delegate = rules.may_set_act_for_members(
            level, grants["operations"], holds_permission=rules.has("roles.act_for_members", held, posts),
            private=bool(grants["sees"] or grants["project"]), owner=owner)
        if not can_delegate:
            raise Refused("需要代成员办事权限，且智能体的岗位权限不能超出你自己的权限")
        return owner

    def agent_policy(self, actor, agent, role, role_version, approval_kinds):
        state = self.snapshot()
        owner = self._policy_access(state, actor, agent, role)
        return {**self._agent_policy(state, agent, role_version), "canSetAutoApprove": owner,
                "availableAutoApprove": sorted(approval_kinds) if owner else []}

    def change_agent_policy(self, actor, agent, role, role_version, approval_kinds, change):
        from src.gateway.audit import append_audit

        if not _AGENT.fullmatch(agent):
            raise ValueError("agent 标识无效")
        with self._change() as state:
            owner = self._policy_access(state, actor, agent, role)
            if change.get("roleVersion") != role_version:
                raise ValueError("岗位已变化，请重新读取权限设置")
            if "autoApprove" in change and not owner:
                raise Refused("只有所有者能设置成员放行")
            previous = self._agent_policy(state, agent, role_version)
            result = {**previous, **change}
            if "autoApprove" in change and not set(change["autoApprove"]) <= approval_kinds:
                raise ValueError("只能放行岗位内可用于成员的写入或执行工具")
            if result != previous:
                if not append_audit(self.root, {"category": "event", "operation": "授权修改智能体成员权限",
                                    "actor_kind": actor.kind, "actor_id": actor.id, "staff_member": agent,
                                    "previous": previous, "requested": result}, durable=True):
                    raise OSError("权限变更审计无法保存，未修改权限")
                if result["actForMembers"] or result["autoApprove"]:
                    state["agent_policies"][agent] = result
                else:
                    state["agent_policies"].pop(agent, None)
            return {**result, "canSetAutoApprove": owner,
                    "availableAutoApprove": sorted(approval_kinds) if owner else []}

    @staticmethod
    def _act_level_ceiling(state: Mapping[str, Any], agent: str, actor: Principal, owner: bool, held: List[str],
                           posts: Mapping[str, Post], *, responsible: bool = False) -> str:
        if owner:
            return rules.ACT_LEVELS[-1]
        mine = _member_act_level(state, agent, actor.id, held, posts)
        if mine == "none" or not rules.may_set_act_level(
                "none", actor_level=mine, responsible=responsible, manages_all=rules.has("roles.manage_all", held, posts)):
            raise Refused("只有所有者、能使用此智能体的负责人或智能体管理员能管理办事级别")
        return mine

    def agent_member_action_levels(self, actor: Principal, agent: str) -> Dict[str, Any]:
        """给管理界面的名单、已设的级别和角色默认值，使用同一份登记快照。"""
        state = self.snapshot()
        owner, held = self._actor(state, actor)
        posts = self._posts(state)
        ceiling = self._act_level_ceiling(state, agent, actor, owner, held, posts)
        levels = state["agent_levels"].get(agent) or {}
        audience = state["agent_audiences"].get(agent)
        members = []
        for member_id, member in state["members"].items():
            groups = member.get("groups") or []
            members.append({"userId": member_id, "name": member["name"], "level": levels.get(member_id),
                            "roleLevel": _group_act_level(groups, posts),
                            "inAudience": rules.in_audience(audience, member_id, groups)})
        return {"maxLevel": ceiling, "members": members}

    def set_act_level_on(self, actor: Principal, agent_id: str, member_id: str, level: Optional[str], *,
                         responsible: bool = False) -> None:
        """在一个 agent 上给某个成员单独定办事级别；level 为 None 是撤掉单独定的、回到按身份组算。

        responsible 由调用方查好传入：操作人是不是这个 agent 的负责人。撤掉也按同一条规矩——
        撤掉之后对方回到身份组的级别，那一级同样不能高于操作人自己的。"""
        agent = str(agent_id)
        if not _AGENT.fullmatch(agent):
            raise ValueError("agent 标识无效")
        with self._change() as state:
            owner, held = self._actor(state, actor)
            posts = self._posts(state)
            mine = self._act_level_ceiling(state, agent, actor, owner, held, posts, responsible=responsible)
            member = self._member(state, member_id)
            result = level if level is not None else _group_act_level(member.get("groups") or [], posts)
            if not rules.act_level_at_most(result, mine):
                raise Refused("设定或恢复的办事级别不能高于你自己的级别")
            levels = state["agent_levels"].get(agent) or {}
            if level is None:
                levels.pop(str(member_id), None)
            else:
                levels[str(member_id)] = str(level)
            if levels:
                state["agent_levels"][agent] = levels
            else:
                state["agent_levels"].pop(agent, None)
        from src.workflow.members import inbox_events
        inbox_events.notify_member(self.root, member_id)
