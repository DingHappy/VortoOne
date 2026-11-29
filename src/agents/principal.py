"""回合的发起人，以及按发起人封顶的权限判定（ADR-019）。

内核原先只有一个主人。成员进来之后要补的是「这一回合是谁发起的」：它由装配会话的宿主申报，
内核只使用，回合内不变。本模块是纯数据和纯函数——不查名册、不读配置、不导入上层；发起人有哪些
权限、角色登记了什么、所有者对这个角色放行了什么，都由上层查好传进来。

规矩：

- 没申报发起人的回合按 ``system``（没有真人发起）处理，走现有的无人值守规则：新入口漏了申报只会更严。
- 发起人是所有者时这一关恒通过，所以单人时的行为与没有本模块时一致。
- 成员回合的有效权限 = 角色的权限 ∩ 发起人的权限；角色打开「代成员办事」时只用角色的。
- 成员回合里写及以上默认要问人。所有者可以按角色放行，但只限写与执行；对外发送、不可逆、交互
  始终要问，污点回合里放行失效。

个人空间（ADR-032）：每个人有自己的一份个人空间（记忆、事项、聊天）。宿主装配会话时连同发起人
一起申报「这个会话用的是谁的个人空间」：所有者的是 ``OWNER_SPACE``，成员的是他的成员 id。没申报
就是所有者的那一份，所以只有所有者一个人时行为不变。规矩只有一条：**在自己的个人空间里，自己
就是资源的主人**——成员能写自己的记忆、按自己的档位免问、批准自己会话里的操作；碰团队的东西
仍按上面的规矩走，所有者的授权照旧不借给成员。谁都进不了别人的个人空间。
"""

from __future__ import annotations

import contextvars
from dataclasses import dataclass, field
from typing import FrozenSet, Iterable, Optional

OWNER = "owner"
MEMBER = "member"
SYSTEM = "system"
_KINDS = frozenset({OWNER, MEMBER, SYSTEM})

# 与 trust.py 的操作类别同名；这里不导入它，免得判定函数的含义跟着别处的表变
READ, WRITE, EXECUTE, INTERNAL = "read", "write", "execute", "internal"
ALLOWABLE = frozenset({WRITE, EXECUTE})      # 所有者能对成员放行的只有这两类


@dataclass(frozen=True)
class Principal:
    kind: str = SYSTEM
    id: str = ""
    home: str = ""

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise ValueError(f"未知的发起人类别：{self.kind!r}")
        if self.kind != SYSTEM and not self.id:
            raise ValueError("真人发起的回合必须写明是谁")

    @property
    def is_owner(self) -> bool:
        return self.kind == OWNER

    @property
    def is_member(self) -> bool:
        return self.kind == MEMBER


NOBODY = Principal()

OWNER_SPACE = "owner"          # 所有者的个人空间；成员的个人空间用他的成员 id 标识

_current: contextvars.ContextVar[tuple] = contextvars.ContextVar(
    "vortoone_principal", default=(NOBODY, frozenset(), OWNER_SPACE))


def current_principal() -> Principal:
    return _current.get()[0]


def current_member_allowance() -> FrozenSet[str]:
    """所有者对当前角色登记的「成员放行」。只在成员回合里有意义；没申报就是空。"""
    return _current.get()[1]


def current_space() -> str:
    """这一回合用的是谁的个人空间；没申报就是所有者的。"""
    return _current.get()[2]


def set_principal(principal: Principal, *, member_allowed: Iterable[str] = (),
                  space: str = OWNER_SPACE) -> contextvars.Token:
    """回合开始时由宿主调用一次；返回的 token 交给 ``reset_principal`` 在回合结束时还原。

    member_allowed 与发起人一起申报、一起失效：它是「这个角色对成员放行了哪几类」，由上层查好传入。
    space 是这个会话的个人空间（见模块说明），同样由宿主申报，回合内不变。"""
    if not isinstance(principal, Principal):
        raise TypeError("发起人必须是 Principal")
    if not isinstance(space, str) or not space:
        raise ValueError("个人空间必须写明是谁的")
    return _current.set((principal, frozenset(str(kind) for kind in member_allowed or ()), space))


def reset_principal(token: contextvars.Token) -> None:
    _current.reset(token)


def _set(values: Optional[Iterable[str]]) -> FrozenSet[str]:
    return frozenset(str(value) for value in values or ())


@dataclass(frozen=True)
class Grants:
    """一组权限，和专员岗位登记的 grants 同一套词：操作类别、工具、看得到的来源、出网、项目。"""

    operations: FrozenSet[str] = field(default_factory=frozenset)
    tools: FrozenSet[str] = field(default_factory=frozenset)
    sees: FrozenSet[str] = field(default_factory=frozenset)
    web: bool = False
    project: bool = False

    @classmethod
    def of(cls, value: Optional[dict]) -> "Grants":
        """从登记里的 grants 字典读。缺的字段一律按「没有」：读不全只会更严。"""
        value = value if isinstance(value, dict) else {}
        return cls(_set(value.get("operations")), _set(value.get("tools")), _set(value.get("sees")),
                   value.get("web") is True, value.get("project") is True)

    def meet(self, other: "Grants") -> "Grants":
        return Grants(self.operations & other.operations, self.tools & other.tools, self.sees & other.sees,
                      self.web and other.web, self.project and other.project)


def effective_grants(principal: Principal, role: Grants, initiator: Optional[Grants] = None, *,
                     acts_for_members: bool = False) -> Grants:
    """这一回合里角色实际能用的权限。

    所有者：就是角色的权限。成员：与他自己的权限取交集；该角色打开了「代成员办事」才只用角色的。
    没有真人发起（system）：这里不放宽也不收紧，仍是角色的权限——无人值守的限制在能力档案里。
    成员却没给出他的权限：按什么都没有。
    """
    if not principal.is_member or acts_for_members:
        return role
    return role.meet(initiator or Grants())


def member_initiator_grants(role: Grants, operations: Iterable[str]) -> Grants:
    """一个成员自己带到回合里的权限，供 ``effective_grants`` 与角色的权限取交集。

    operations 是他对这个角色的办事级别放出来的操作类别（上层按级别算好）。其余固定：主人的私人
    来源（记忆、对话、事项、邮箱、日历之类）一样都没有；主人登记的项目副本也没有；出网跟角色的走。
    工具不在这里筛——一个工具用不用得了，由它需要的操作类别和来源决定。"""
    return Grants(_set(operations) & role.operations, role.tools, frozenset(), role.web, False)


def may_address_main_assistant(principal: Principal) -> bool:
    """主助理连着主人的个人记忆、个人事项和电脑，属于个人空间：只有所有者和系统回合能到它。"""
    return not principal.is_member


def owns_space(principal: Principal, space: str) -> bool:
    """这个人是不是这份个人空间的主人。系统回合（定时、巡视）只算在所有者的那一份里。"""
    if space == OWNER_SPACE:
        return not principal.is_member
    return principal.is_member and principal.id == space


def may_write_owner_memory(principal: Principal) -> bool:
    """成员的发言不能写进主人的个人记忆。"""
    return owns_space(principal, OWNER_SPACE)


def may_write_personal_memory(principal: Principal, space: str) -> bool:
    """个人记忆只能写进自己的那一份：所有者写所有者的，成员写他自己的，谁都写不进别人的。"""
    return owns_space(principal, space)


def pre_authorized_for(principal: Principal, kind: str, *, owner_pre_authorized: bool,
                       member_allowed: Iterable[str] = (), tainted: bool = False,
                       space: str = OWNER_SPACE) -> bool:
    """这次操作在发起人这一维上算不算已经授权免问。结果交给 ``gate.decide`` 的 ``pre_authorized``。

    ``owner_pre_authorized`` 是这个会话自己的预授权（档位、始终允许、--yes）：所有者的会话里是所有者
    的档位，成员自己个人空间的会话里是成员自己的档位（由宿主按他的办事级别封顶后传入）。

    - 所有者、系统回合：原样用这份预授权，本函数不改变它。
    - 成员在自己的个人空间里：他就是资源的主人，用他自己的这份预授权。
    - 成员在别处（团队 agent 的回合）：主人给自己的预授权不借给他。只认所有者对这个角色登记的
      「成员放行」，且只对写与执行生效；读直接放行（读不读得到由有效权限决定）。
    - 成员回合在污点下一律不算（decide 里污点本来也一票否决，这里再挡一次，是为了调用方单独用本函数时也不出错）。
    """
    if not principal.is_member:
        return owner_pre_authorized
    if tainted:
        return False
    if owns_space(principal, space):
        return owner_pre_authorized
    if kind == READ:           # 读不读得到由有效权限决定（工具本身给不给），到了这里就不再问
        return True
    if kind == INTERNAL:       # 任务内部协作：由宿主按任务范围检查，与是谁发起无关，沿用现有判定
        return owner_pre_authorized
    return kind in ALLOWABLE and kind in _set(member_allowed)


def may_approve(approver: Principal, initiator: Principal, *, holds_approval: bool = False,
                space: str = OWNER_SPACE) -> bool:
    """approver 的批准对 initiator 发起的这次操作作不作数。

    所有者的会话里（``space`` 是所有者的）：所有者的批准总是作数；成员的批准只有在他持有对应范围的
    审批权限时才作数——包括他批自己发起的操作。

    成员自己的个人空间里：只有他本人批自己发起的操作作数（他就是资源的主人，设计 7.6 第 1 条）；
    所有者和别的成员都不作数——个人空间对其他人不可见（7.6 第 2 条）。系统不能批准任何东西。
    """
    if space != OWNER_SPACE:
        same = approver.kind == initiator.kind and approver.id == initiator.id
        return same and owns_space(approver, space)
    if approver.is_owner:
        return True
    return approver.is_member and holds_approval
