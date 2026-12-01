"""确认门内核——「要不要问人、能不能免确认」的**唯一判定处**。

**为什么单独成模块**（2026-07-13）：这套判定是整个安全模型的心脏，却长期埋在 3.5k 行的
main_agent.py 里。后果有二：① 它进不了 mypy 的类型门禁圈（pyproject `[tool.mypy] files` 圈住了
write_policy / permissions / capabilities，唯独圈不进 gate 自己）；② gateway 只能惰性导入
main_agent 来躲导入重量。抽出来之后，安全判定是一个可被类型钉死、无重依赖的叶子模块。

**判定只有一处：`decide()`。** 三个前端（CLI / Web / IM）+ 跨进程 attach + 富 UI 的 TUI 全部消费它，
谁都不许在自己那头重写一遍这个排序——那正是"加一端漏一端"的历史病根（污点检查一度只写在 TUI 里，
CLI 的 `--yes` 和 Web 的确认门完全不查；attach 又自己手搓了一份）。端只负责**如实申报输入**
（问得到人吗？这次预授权了吗？本回合污点吗？）和**执行输出**（怎么问人、怎么如实交代）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Optional

from src.agents.scoped_approval import ApprovalDecision

logger = logging.getLogger(__name__)

# 判定三态。
ALLOW = "allow"          # 免确认放行（但调用方**必须留痕**，见 on_decision）
ASK = "ask"              # 必须问真人
DENY = "deny"            # 拒绝：问不到人，且没有（或已失效的）授权

TAINT_WARNING = ("⚠ 本回合已摄入不可信外部内容（本机文件/网页/搜索/MCP）。下面这个操作是模型在读过这些内容之后"
                 "提出的——请人工核对是否确是你的本意（防提示注入）：\n")
# 端入口不可信（IM 消息）但本回合并没真去读网页时的措辞。**判定完全相同**，只是别把
# 「你自己打了句话」说成「模型读过被投毒的网页」——那句狼来了每回合都喊，喊到第一百次时，
# 真正那一次和前面九十九次长得一模一样（真机 2026-07-27）。
CHANNEL_TAINT_NOTE = "（经 IM 入口，需你确认）"
# 本回合没读外部内容，但对话里还留着之前读进来的（共享主要聊天后的历史污点，ADR-012）。
CONTEXT_TAINT_NOTE = "（对话里还有之前读进来的外部内容，需你确认）"

# 污点否决掉自动放行时给用户的**统一说法**。此前 CLI 的 attach 与 headless 各写了一份几乎相同的
# 文案，改一处漏一处——正是这套收敛要根除的抄贴漂移。
# （attach 另有一种"对端根本报不了污点状态"的情形，那是另一回事、另有文案，别混用。）
TAINT_REFUSED_REASON = "本回合摄入过外部内容，--yes 不放行（防提示注入）"

# 高风险动作（对外发送、不可撤回）在审计台账写不进去时必须拒绝执行（Framework Review 8.13）。
AUDIT_FAILED_REASON = "审计日志写入失败，已拒绝执行对外发送或不可撤回操作。"


def taint_prefix() -> str:
    """污点态下给确认文案加的警示前缀（D0 防提示注入）；未污点返回空串。

    **按来源分措辞**：真摄入过 web/搜索/MCP 才喊那句重话；只是"入口不可信"（IM 消息）时给
    一句轻提示。判定不受影响（`decide()` 只看 `is_tainted()`），变的只是跟人怎么说——
    永远亮着的红灯等于没有红灯。

    注：前缀只是"让人看见"。**真正的拦截是 `decide()`**——只加前缀拦不住自动放行
    （`--yes` 压根不看 message 内容长什么样）。
    """
    from src.agents.taint import taint_source
    src = taint_source()
    if src == "external":
        return TAINT_WARNING
    if src == "context":
        return f"{CONTEXT_TAINT_NOTE} "
    return f"{CHANNEL_TAINT_NOTE} " if src else ""


def decide(*, tainted: bool, pre_authorized: bool, can_ask_human: bool) -> str:
    """**整个安全模型的唯一判定**：这次操作该放行、该问人，还是该拒？

    三个输入全部由端如实申报：

    - ``tainted``：本回合是否摄入过不可信外部内容（网页 / 搜索 / MCP）。进程内直接读 contextvar；
      跨进程 attach 由协议的结构化字段下发（读不到就按"可能有污点"兜底，绝不能靠猜文案）。
    - ``pre_authorized``：这一次是否已被授权免确认。**所有免确认授权都归到这一维**——CLI 的
      ``--yes``、TUI 的项目 allow 规则、TUI 的"始终允许"作用域，本质是同一件事。
      （TUI 的 ``force_prompt``——sandbox 降级执行——就是把这一维强制按回 False。）
    - ``can_ask_human``：这个端**问得到活人**吗（headless 非 TTY、无人值守 cron/heartbeat = 问不到）。

    规矩本身只有一句：

        **污点回合 → 一切预授权失效。** 能问到人就强制真人拍板；问不到人就拒。

    因为污点态下的"自动放行"正是提示注入最想要的落点：外部内容诱导出一个操作，再借用户早先给的
    免确认授权静默落地。那份授权在这一回合必须作废——哪怕端信誓旦旦说"放行"。

    未污点时才谈授权：授权过就放行（调用方仍要留痕），没授权就问人，问不到人 → 拒。

    **默认全是最严的**（见 `make_confirm_gate` 的默认参数）：新端忘了申报只会更严，不会更松。
    """
    if tainted:
        return ASK if can_ask_human else DENY      # 污点：pre_authorized 一律不作数
    if pre_authorized:
        return ALLOW
    return ASK if can_ask_human else DENY


def make_confirm_gate(
    ask_human: Optional[Callable[..., Awaitable[bool | ApprovalDecision]]] = None,
    *,
    auto_approve: bool = False,
    can_ask_human: bool = False,
    on_decision: Optional[Callable[[str, bool, bool], Any]] = None,
    trust_level: Any = None,
    capability_profile: Optional[str] = None,
    enable_turn_scope: bool = False,
) -> Callable[..., Awaitable[bool]]:
    """把 `decide()` 包成工具直接可用的 ``async (message) -> bool`` 确认门。

    端申报两件事（**默认都是最严的**）：``can_ask_human``（问得到人吗）与 ``auto_approve``
    （是否已授权自动放行，如 CLI 的 ``--yes``）。要不要问、能不能免，由 `decide()` 说了算。

    ``on_decision(operation, decision, tainted)``：**每个决定**都回调一次（含自动放行与自动拒绝），
    端拿它打印 / 审计——否则自动放行会静默发生、自动拒绝会不说原因。注意它拿到的是
    **operation（不含警示横幅的原始操作文案）**：端要如实说清"被拒的是哪条命令"就靠它，
    若去取带横幅那份的首行，用户只会看到一大段警示、看不见被拒的究竟是什么。

    **fail-closed 的保证就在这里**（别处不再另设兜底）：
      - `decide()` 在"问不到人"时直接返回 ``DENY``，**压根不会去调 ``ask_human``**——所以端即便
        申报了 ``can_ask_human=False`` 却仍传了个会说 yes 的回调，那个回调的返回值也一律不作数；
      - 万一端申报了 ``can_ask_human=True`` 却没给 ``ask_human``（配置错误），同样拒。

    （历史：这里曾靠一个 ``deny_all`` 哨兵"兜底"，可它的函数体**永远执行不到**——gate 早就返回了，
    docstring 却宣称它是 fail-closed 的兜底。那是个绕着安全机制的维护陷阱，已随本次抽取删除。）

    ``trust_level`` / ``capability_profile``：用户选的授权档位与会话的能力档案（见 trust.py）。
    档位只影响 ``pre_authorized`` 这一维，且**先被能力档案夹一次**（无人值守永远 ASK、外部会话
    最高 READS）。``auto_approve=True``（CLI 的 ``--yes``）按当前 FULL 类别表判定：
    写与执行可免确认；DELIVER、IRREVERSIBLE、INTERACT 始终需主人确认，无人可问则拒绝。
    工具用 ``gate(message, kind=...)`` 申报操作类别；不申报按最重的"写"算。
    ``enable_turn_scope`` 只由可信宿主开启；仍需当前真实回合、允许档案和类别，回调的范围选择
    必须经内核核对才可建立临时授权。旧布尔回调只批准一次。
    """
    from src.agents.taint import is_tainted
    from src.agents.trust import DELIVER, FULL, IRREVERSIBLE, pre_authorized, resolve
    from src.agents.wait_clock import waiting
    audit_required_kinds = (DELIVER, IRREVERSIBLE)

    # 能力档案的上限**只夹新的用户档位**。``auto_approve`` 是端自己申报的既有授权
    # （CLI `--yes`、TUI allow 规则），同样按当前 FULL 类别表逐项判定，不能免除外发/不可逆/交互确认。
    # 两者的共同天花板仍是污点规则：`decide()` 里污点一票否决，与档位无关。
    def _level() -> str:
        # trust_level 可以是"当前档位"的**读取函数**：用户在 Desktop 里改了档位，正在跑的会话
        # 下一次判定就按新档位走，不必重建 agent（重建会丢对话历史）。
        raw = trust_level() if callable(trust_level) else trust_level
        return FULL if auto_approve else resolve(raw, capability_profile)

    def _tell(operation: str, decision: bool, tainted: bool) -> bool:
        """回报决定给审计回调；返回 False 表示持久化失败（None 视为非持久化回调，保持兼容）。"""
        if on_decision is None:
            return True
        try:
            result = on_decision(operation, decision, tainted)
        except Exception:  # noqa: BLE001 —— 交代/审计失败时记日志，高风险类别由调用点按 False 拦截
            logger.warning("确认决定的审计回调失败：%s", operation[:200], exc_info=True)
            return False
        if result is False:
            logger.warning("确认决定的审计写入返回失败：%s", operation[:200])
            return False
        return True

    async def gated(message: str, kind: Optional[str] = None, *, force_prompt: bool = False,
                    _task_authorized: bool = False, _protective_authorized: bool = False) -> bool:
        operation = str(message)                   # 原始操作文案（端展示"拒了什么"用这个）
        tainted = is_tainted()
        from src.agents.principal import (current_member_allowance, current_principal, current_space,
                                          pre_authorized_for)
        from src.agents.scoped_approval import consume_scope, make_offer, offering
        principal = current_principal()
        may_use_host_scope = not principal.is_member
        offer = make_offer(kind, enabled=enable_turn_scope and may_use_host_scope, profile=capability_profile,
                           can_ask=can_ask_human and ask_human is not None)
        scoped = not force_prompt and not tainted and consume_scope(offer)
        task_authorized = may_use_host_scope and _task_authorized and kind in {"write", "execute"}
        protective = (may_use_host_scope and _protective_authorized and can_ask_human and capability_profile != "unattended"
                      and kind in {"write", "execute"})
        # ADR-019：成员不继承所有者的授权档位、任务授权或回合授权。
        # ADR-032：成员在自己的个人空间里用他自己的档位（宿主装配时传入的 trust_level 就是他的）。
        standing = pre_authorized_for(principal, kind or "write", owner_pre_authorized=pre_authorized(_level(), kind),
                                      member_allowed=current_member_allowance(), tainted=tainted,
                                      space=current_space())
        verdict = decide(tainted=tainted, pre_authorized=not force_prompt and (protective or task_authorized or scoped or standing),
                         can_ask_human=can_ask_human)
        from src.agents.confirmation_context import approval_context, presenting_approval, record_approval_outcome
        source = "preauthorized" if verdict == ALLOW else "system" if verdict == DENY or ask_human is None else "user"
        scope = "protective" if protective and verdict == ALLOW else "task_workspace" if task_authorized and verdict == ALLOW else "turn" if scoped else "existing_trust" if verdict == ALLOW else "none" if source == "system" else "once"
        with presenting_approval(kind, source=source, scope=scope), offering(offer if not tainted else None):
            if verdict == ALLOW:
                audited = _tell(operation, True, tainted)        # 自动放行也要留痕，不能静默
                if not audited and kind in audit_required_kinds:
                    record_approval_outcome("denied", "system", audit_failed=True)
                    return False
                return True
            if verdict == DENY or ask_human is None:   # 问不到人（或端没给问法）→ 拒
                _tell(operation, False, tainted)
                return False
            # 走 taint_prefix() 而不是直接拼 TAINT_WARNING：措辞按污点**来源**分档的逻辑只此一份。
            # （真机 2026-07-27：分档函数改好了，可这里绕过它自己拼常量，于是 IM 每次确认照旧顶着
            #  "模型读过被投毒的网页"那句重话——**改了定义、漏了唯一的调用点**。）
            prompt = taint_prefix() + operation
            # 这里是全仓唯一一处"真的停下来等人"的 await。计进等待时钟，好让报耗时的地方把它扣掉
            # ——否则「运行 xxx · 2 分 13 秒」里那两分钟其实是用户在倒水（见 agents/wait_clock.py）。
            try:
                async with waiting():
                    answer = await request_raw(ask_human, prompt, kind)
                    ok = bool(answer)
                    if isinstance(answer, ApprovalDecision) and answer.scope != "once":
                        ok = answer.approved is True and answer.scope == "turn" and offer is not None
                        if ok:
                            from src.agents.confirmation_context import record_approval_scope
                            granted = not is_tainted() and offer.grant()
                            # 用户明确批准过此操作；范围失效只降为本次，不补充或恢复范围。
                            record_approval_scope("turn" if granted else "once")
                        else:
                            record_approval_outcome("denied", "system")
            except asyncio.CancelledError:
                record_approval_outcome("cancelled", "cancelled")
                _tell(operation, False, tainted)
                raise
            if "approval_outcome" not in (approval_context() or {}):
                record_approval_outcome("approved" if ok else "denied")
            audited = _tell(operation, ok, tainted)
            if ok and not audited and kind in audit_required_kinds:
                # 8.13：对外发送和不可撤回动作在审计无法落盘时必须拒绝执行，不放行无记录的高风险操作。
                record_approval_outcome("denied", "system", audit_failed=True)
                return False
            return ok

    setattr(gated, _KERNEL_GATE, True)
    return gated


_KERNEL_GATE = "__vortocode_kernel_gate__"


def is_kernel_gate(confirm: Any) -> bool:
    """是否已是 make_confirm_gate 产出的内核门。再包一层会叠两遍污点横幅，
    且内层审计拿到的是带横幅的文本而不是原始操作——下游执行层据此决定直接用还是包裹。"""
    return getattr(confirm, _KERNEL_GATE, False) is True


async def request(confirm: Optional[Callable[..., Awaitable[bool]]],
                  message: str, kind: Optional[str] = None) -> bool:
    """工具侧消费原有布尔结果；宿主到内核之间用 request_raw 保留范围选择。"""
    return bool(await request_raw(confirm, message, kind))


async def request_raw(confirm: Optional[Callable[..., Awaitable[Any]]],
                      message: str, kind: Optional[str] = None) -> Any:
    """调用确认门并申报操作类别，同时容得下"只收一个参数"的老式 confirm。

    工具侧不该关心对面是内核 gate（``(message, kind)``）还是端自己传的裸回调（``(message)``，
    如 TUI 的 ConfirmScreen、测试里的 ``async def _yes(m)``）。这里用签名判定而不是
    try/except TypeError——后者会把**处理函数内部**抛出的 TypeError 误当成"签名不匹配"
    而悄悄重试一次，等于把一次真实失败变成两次执行。
    """
    import inspect

    if confirm is None:
        return False
    take_kind = True
    try:
        inspect.signature(confirm).bind("message", "kind")
    except (TypeError, ValueError):
        take_kind = False
    return await (confirm(message, kind) if take_kind else confirm(message))
