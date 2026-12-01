"""IM 桥核心（通道无关）——把主 agent 编排到一个 ChannelAdapter 上。

并发模型直接沿用 Web /agent（realtime.py 已验证）：poll 循环独立于回合；回合作后台任务；同步回调
只往队列 put_nowait、由 drain 协程串行发出（不阻塞、不乱序）；唯一 await 挂起的 confirm 走 Future，
poll 循环收到按钮点击时 set_result 解开——confirm 挂起期间照样收发。串行回合（一次只跑一个）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Iterable, Optional

from .channel import ChannelAdapter
from src.gateway.turn_bindings import TurnBindings
from src.utils.exc_utils import _exc_text
from src.utils.state_dir import state_dir

_MARKUP = re.compile(r"\[/?[a-zA-Z][^\]]*\]")     # 去 Rich 标记（say 里的 [b]…[/b] 等）
_CONFIRM_TIMEOUT = 600                             # 按钮确认等待上限（秒）；超时=拒绝（安全不放行）
_SPLIT = re.compile(r"[,\s;]+")                    # allowFrom 的分隔符（逗号/空白/分号都收）

# 流水线的人批入口。**中英两套拼写指同一件事**：ASCII 那套能被 Telegram 的命令补全认出来，
# 中文那套手上快——手机上批东西，少打一个字都是真的省。
# 手机输入法会往命令里塞看不见的东西：全角斜杠（／，中文输入法常见）、零宽字符（复制粘贴
# 带出来的）、句末的中文句号。这些在屏幕上**和你打的一模一样**，字典查找却必然落空——
# 于是回一句"未知命令 /no"，你看着自己打的明明是 /no。归一化放在分发之前，一次解决一类。
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))


def _norm_cmd(token: str) -> str:
    """把命令词归一成可比较的形式：NFKC（全角→半角）+ 去零宽 + 去句末标点 + 小写。"""
    import unicodedata
    t = unicodedata.normalize("NFKC", str(token or "")).translate(_ZERO_WIDTH)
    return t.strip().rstrip("。.，,！!？?").lower()


_STALE_TURNS = 12                 # 会话攒到这么多轮就在 /status 里提醒清——旧上下文不会自己说话
_PIPE_LIST = {"/pipe", "/流水线"}
_PIPE_GO = {"/go", "/推"}
_PIPE_URL = {"/url", "/链接"}
_PIPE_VERDICTS = {"/ok": "approve", "/批": "approve",
                  "/no": "reject", "/驳": "reject",
                  "/later": "defer", "/挂": "defer"}


def _persona_path_for(repo_root: str):
    return state_dir(repo_root) / "persona.md"


_MAX_TRANSCRIPT = 400
_MAX_ACTIVITIES = 300


def _tool_recorder(rid: str, sink: list):
    """把工具生命周期记成精简的 agent_tool 事件：每次调用一条，只有名字和状态——不存参数和结果
    （手机上的回合常带外部内容，这份记录只用来数工具、选图标）。"""
    from datetime import datetime, timezone
    by_id: dict = {}

    def record(stage: str, payload: dict) -> None:
        if stage not in ("start", "finish") or not isinstance(payload, dict):
            return
        call_id = str(payload.get("id") or "")[:64]
        name = str(payload.get("name") or "")[:80]
        if not call_id or not name:
            return
        event = by_id.get(call_id)
        if event is None:
            event = {"type": "agent_tool", "rid": rid, "id": call_id, "name": name, "summary": name,
                     "status": "running",
                     "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            by_id[call_id] = event
            sink.append(event)
        if stage == "finish":
            event["status"] = str(payload.get("status") or "succeeded")[:20]
    return record
_CHANNEL_NAMES = {"telegram": "Telegram", "dingtalk": "钉钉"}


def read_persona(repo_root: str) -> str:
    """从工作区读人设。**模块级函数**而不是实例方法——_build_agent 会被契约测试用桩对象
    调用（SimpleNamespace 没有实例方法），把装配路径绑死在实例上会让那层契约失效。"""
    try:
        return _persona_path_for(repo_root).read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        return ""


def _heartbeat_interval() -> float:
    """后台任务"还活着"心跳的间隔（秒）。0/负数 = 关闭。env VORTOONE_IM_HEARTBEAT_EVERY 调。

    真机 2026-07-26：集成验证一跑就是 4 分钟，加上自测和审查，IM 端能安静七八分钟——
    人看着就是死机，会去 kill 掉一个其实正常的任务。默认 150s 兼顾"有活气"与"不刷屏"。
    """
    import os
    try:
        return float(os.getenv("VORTOONE_IM_HEARTBEAT_EVERY") or 150.0)
    except ValueError:
        return 150.0


def _fmt_elapsed(seconds: float) -> str:
    m, s = divmod(int(max(0.0, seconds)), 60)
    return f"{m} 分 {s} 秒" if m else f"{s} 秒"


def _strip(text: str) -> str:
    return _MARKUP.sub("", str(text or "")).strip()


def parse_allow_from(raw: Optional[str]) -> Optional[frozenset]:
    """把一条 allowFrom 配置字符串解析成白名单集合。

    **返回值三态，别把后两种混为一谈**（B6-6 硬化最容易写反的地方）：

    - ``None``（配置项**根本没设**）→ 交回调用方走默认（配对制：只放 owner 一人）；
    - ``frozenset()``（配置项**设了但是空的**，如 ``VORTOONE_IM_ALLOW_FROM=""`` 或 ``","``）
      → **显式空白名单 = 全拒**，连 owner 也拒。这是 fail-closed 的正确读法：很多 IM 桥把
      "空 = 不限制"当默认，结果任何陌生人都能驱动 agent（OPENCLAW_INTEGRATION 反面教材第 4 条）。
    """
    if raw is None:
        return None
    return frozenset(p for p in _SPLIT.split(str(raw).strip()) if p)


def normalize_allow_from(allow_from: Optional[Iterable], owner_id: str) -> frozenset:
    """算出最终生效的白名单：没配 → 只放 owner（向后兼容现有配对制部署）；配了 → 照配的来（空即全拒）。"""
    if allow_from is None:
        return frozenset({str(owner_id)}) if str(owner_id) else frozenset()
    return frozenset(str(x).strip() for x in allow_from if str(x).strip())


def _shared_text(text: str, images: Optional[list], files: Optional[list]) -> str:
    """写进主要聊天的那一行：原话 + 附件标记（图片/文件本身不进对话记录）。"""
    marks = ([f"🖼×{len(images)}"] if images else []) + ([f"📎×{len(files)}"] if files else [])
    return f"{text}　{' '.join(marks)}" if marks else text


class IMBridge:
    conversation = "primary"  # Default for legacy host integrations constructed before this field existed.
    session_role = "standard"
    _input_controller = None

    def __init__(self, repo_root: str, adapter: ChannelAdapter, owner_id: str, *,
                 channel: str = "im", mode: str = "build", llm=None, runner=None,
                 with_dev: bool = True, persona: str = "",
                 allow_from: Optional[Iterable] = None, workspace_scope=None,
                 notification_only: bool = False, conversation: str = "primary",
                 session_role: str = "standard", claim_turn=None, bot_identity=None):
        if not isinstance(conversation, str) or conversation not in {"primary", "isolated"}:
            raise ValueError("IM conversation must be primary or isolated")
        if not isinstance(channel, str) or re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", channel) is None:
            raise ValueError("IM channel name is invalid")
        self.conversation = conversation
        if session_role not in {"standard", "research_read"}:
            raise ValueError("Unknown IM session role")
        if session_role == "research_read" and (conversation != "isolated" or notification_only):
            raise ValueError("research_read requires an isolated interactive conversation")
        self.session_role = session_role
        self._claim_turn = claim_turn
        self._input_controller = None
        if bot_identity is not None and (not isinstance(bot_identity, str) or
                                         re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", bot_identity) is None):
            raise ValueError("Invalid logical bot identity")
        from src.gateway.workspace_scope import current_workspace_scope, normalize_workspace_scope
        self.workspace_scope = (current_workspace_scope() if workspace_scope is None
                                else normalize_workspace_scope(workspace_scope, default="general"))
        if session_role == "research_read" and self.workspace_scope != "project":
            raise ValueError("只读研究角色需要显式选择 Project 工作区")
        self.repo_root = str(repo_root)
        self.adapter = adapter
        self.channel = channel
        self.notification_only = bool(notification_only)
        self.owner_id = str(owner_id)
        # 入站白名单：没配 → 只放 owner（配对制原样）；配了空 → 全拒。判定见 normalize_allow_from。
        self.allow_from = normalize_allow_from(allow_from, self.owner_id)
        if session_role == "research_read" and not self.allow_from.issubset({self.owner_id}):
            raise ValueError("只读研究入口仅允许已配对主人")
        self.mode = mode if mode in ("plan", "build") else "build"
        if session_role == "research_read":
            self.mode = "plan"
        self._llm = llm
        self._sid = f"sid-{channel}-{self.owner_id}"     # session_store 要求 sid- 前缀
        identity_of = getattr(adapter, "conversation_identity", None)
        identity = identity_of() if callable(identity_of) else ""
        if not isinstance(identity, str) or len(identity) > 200 or "\x00" in identity:
            raise ValueError("IM adapter account identity is invalid")
        if identity:
            key = json.dumps([channel, identity, self.owner_id, conversation], ensure_ascii=False)
            if session_role == "research_read":
                from src.agents.research_read import policy_fingerprint
                key = json.dumps([channel, identity, self.owner_id, conversation,
                                  session_role, policy_fingerprint()], ensure_ascii=False)
            if bot_identity is not None:
                key = json.dumps([key, bot_identity], ensure_ascii=False)
            self._sid = f"sid-{channel}-{hashlib.sha256(key.encode()).hexdigest()[:40]}"
        elif conversation == "isolated":
            raise ValueError("An isolated bot needs a stable adapter account identity")
        self._pending: dict = {}                         # cid -> Future（确认）
        self._pipeline_previews: dict[str, str] = {}       # 已成功展示的产出版本，审批后消费
        self._turn_task: Optional[asyncio.Task] = None
        self._pr_jobs: dict[str, asyncio.Task] = {}      # 任务单 id -> 正在推分支开 PR 的后台任务
        # 上一回合还在跑时后来的消息**进队列**而不是被拒。原实现直接 return，用户的话就丢了、
        # 还得重打一遍——尤其外包看图会多一次 LLM 往返，"忙"的窗口被拉长，撞上的概率更高
        # （真机 2026-07-27）。有界是为了防刷屏堆积：满了才如实说满了。
        self._pending_msgs: list = []
        self._queue_cap = 3
        if claim_turn is not None:
            # No durable queue claim before the input-receipt/actor migration.
            self._queue_cap = 0
        self._ignored = 0                                # 白名单外的入站计数
        self._ignored_no_mention = 0                     # 群聊里没 @ 到本机器人的入站计数
        # confirm/progress/工具生命周期每回合重绑到当前聊天（动态里的工具数/图标靠 tool_event）
        self._bindings = TurnBindings(session=self._sid)
        # 不支持编辑的通道（钉钉）进度只能发新消息 → 放慢节流免刷屏
        self._edits = getattr(adapter, "edits_supported", True)
        self._progress_interval = 2.0 if self._edits else 10.0
        # 后台任务运行时：serve 内嵌模式注入共享 runner（单一并发池/台账/订阅集，kind="im-dev"
        # 分发回本 bridge 的 worker，见 gateway/im_service）；standalone 懒建自己的（向后兼容）
        # 研究员助手（给同事用）：不给改主项目代码/落分支/开 PR 的工具面
        self._with_dev = bool(with_dev) and self.workspace_scope == "project" and session_role == "standard"
        # 人设：由本人首次对话时自述，落在自己的状态目录里（见 _persona_path）
        self._persona = str(persona or "")
        self._runner = runner
        self._shared_runner = runner is not None
        self._task_prog: dict = {}                       # tid -> 上次进度推送时间（节流）
        # 心跳：后台任务的阶段之间可以很久没有新日志（真机 2026-07-26：集成验证一跑 4 分钟，
        # IM 端安静七八分钟，人看着就是死机）。这里按任务记「首次见到/上次播报」，由 _on_task_update
        # 顺带驱动——不另起定时器，避免多一条要管生命周期的后台协程。
        self._task_started: dict = {}                    # tid -> 开跑时刻（算已用时）
        # 两个概念别混：_heartbeat_every 是**多久看一眼**（tick），_heartbeat_quiet 是**安静多久才
        # 准开口**。刚播过真进度就该让位，否则心跳和阶段播报会叠着刷屏。
        self._heartbeat_every = _heartbeat_interval()
        self._heartbeat_quiet = self._heartbeat_every
        self._heartbeat_task: Optional[asyncio.Task] = None
        self._seen_reconnects = 0                        # 心跳里比对通道重连计数 → 触发补发
        self.agent = None if self.notification_only else self._build_agent()

    # ------------------------------------------------------------ 人设（本人自述，不由管理员代填）
    def _persona_path(self):
        if self.conversation == "isolated":
            return state_dir(self.repo_root) / "im-bots" / self._sid / "persona.md"
        return _persona_path_for(self.repo_root)

    def _load_persona(self) -> str:
        """Primary uses the existing workspace persona; isolated bots use their own."""
        if self._persona:
            return self._persona
        if self.conversation == "isolated":
            try:
                return self._persona_path().read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                return ""
        return read_persona(self.repo_root)

    def _save_persona(self, text: str) -> None:
        p = self._persona_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text.strip() + "\n", encoding="utf-8")
        self._persona = text.strip()

    def persona_prompt(self) -> str:
        """没设人设时的引导语。让**本人自己说**，比管理员替他想准得多。"""
        return ("👋 我是你的专属助手。第一次见面，先让我了解你——直接回一段话就行：\n"
                "  · 我该怎么称呼你？\n"
                "  · 你主要做什么工作？关注哪些领域？\n"
                "  · 希望我帮你做什么？（查资料 / 盯竞品 / 整理文档…）\n\n"
                "之后随时用 /persona 看或改。")

    # ------------------------------------------------------------ 建 agent（第四端：走 gateway 单一工厂）
    def _build_agent(self):
        """薄壳：装配走 gateway 的单一工厂（kind="im"，最小面）；端侧回调经 TurnBindings
        （confirm/progress 每回合重绑到当前聊天，见 _run_turn）+ 会话磁盘复原。"""
        from src.gateway.agent_session import build_session
        bindings = self._bindings

        # IM 有配对的主人在手机那头（send_confirm 按钮/文本应答）→ 问得到人；无自动放行。
        # 显式声明：内核 gate 默认最严格（问不到人），忘了声明只会更严、不会更松。
        # untrusted_input=True：IM 入站是彻头彻尾的外部不可信内容（转发的网页、群里别人贴的文本、
        # 冒充运维的指令），**每个回合一开始就打污点**——污点态下一切免确认授权失效，
        # 记忆写入也降级（指令性文本不进长期记忆）。这条对 IM 无例外，见 OPENCLAW_INTEGRATION 第 2 条。
        isolated = getattr(self, "conversation", "primary") == "isolated"
        persona = self._load_persona() if isolated else (getattr(self, "_persona", "") or read_persona(self.repo_root))
        if getattr(self, "workspace_scope", "") == "general" and not isolated:
            persona = ""        # 通用范围（常驻助理）：服务对象随助理资料统一注入，这里不再重复
        def _audit_decision(operation: str, decision: bool, tainted: bool) -> bool:
            from src.gateway.audit import record_decision_audit

            return record_decision_audit(
                self.repo_root, session=self._sid, mode="build",
                operation=operation, decision=decision, tainted=tainted,
            )

        agent = build_session(self.repo_root, kind="im", confirm=bindings.ask,
                              with_dev=getattr(self, "_with_dev", True),
                              extra_system=(f"【服务对象】{persona}" if persona else None),
                              on_progress=bindings.emit_progress,
                              on_decision=_audit_decision,
                              on_tool_event=bindings.emit_tool_event, llm=self._llm,
                              task_owner=(lambda: self._sid) if self.workspace_scope == "general" else None,
                              can_ask_human=True,
                              untrusted_input=True, workspace_scope=self.workspace_scope,
                              session_role=getattr(self, "session_role", "standard"))
        self._restore_session(agent)
        return agent

    def _restore_session(self, agent) -> None:
        try:
            from src.gateway.session_store import load_session
            saved = load_session(self.repo_root, self._sid)
        except Exception:  # noqa: BLE001
            saved = None
        if saved:
            # 对话记录（不只是模型上下文）：Desktop 助理能只读看手机上聊了什么，「动态」能列出每一轮
            self._transcript = [item for item in saved.get("transcript") or [] if isinstance(item, dict)]
            self._activities = [item for item in saved.get("activities") or [] if isinstance(item, dict)]
            agent.history = saved.get("history") or []
            from src.agents.conversation_state import restore_agent_compression
            restore_agent_compression(agent, saved.get('compression_state'))
            if saved.get("plan"):
                agent.plan = saved["plan"]
            # 模式跟着会话走：`/mode build` 是主人的一次显式决定，不该被一次服务重启抹回 plan
            # （真机 2026-07-27：一天重启七八次，主人每次动手都要重新授权一遍，问"每次都要这样吗"）。
            if saved.get("mode") in ("plan", "build") and self.session_role == "standard":
                self.mode = saved["mode"]
            # 升级后复原旧会话：工具清单有变要告诉模型，否则历史里过期的「我做不到」会被
            # 当真话复读（真机 2026-07-27：#243 部署后钉钉里要截图仍被拒，模型把升级前那句
            # 否认逐字复读，连推荐的第三方工具名都一样）。判定在内核，端只调用。
            from src.gateway.agent_session import inject_capability_note
            inject_capability_note(agent, saved)

    def _persist(self) -> None:
        try:
            from src.gateway.agent_session import session_behavior_fp, session_tool_names
            from src.gateway.session_store import save_session
            from src.agents.conversation_state import agent_compression
            channel = self._sid.split("-")[1] if self._sid.count("-") >= 2 else "im"
            saved = save_session(self.repo_root, self._sid,
                         transcript=list(getattr(self, "_transcript", []))[-_MAX_TRANSCRIPT:],
                         title=f"📱 {_CHANNEL_NAMES.get(channel, channel)}",
                         history=[] if self._shares_main_chat() else self.agent.history,
                         activities=list(getattr(self, "_activities", [])),
                         plan=getattr(self.agent, "plan", None),
                         tool_names=session_tool_names(self.agent),
                         behavior_fp=session_behavior_fp(self.agent),
                         mode=self.mode, managed_im=True if self._input_controller is not None else None,
                         compression_state=None if self._shares_main_chat() else agent_compression(self.agent),
                         durable=self._input_controller is not None)
            if not saved and self._input_controller is not None:
                raise OSError("Managed IM history write failed")
        except Exception as e:  # noqa: BLE001 —— 存盘失败不炸回合，但会话会静默丢，要留痕
            import logging
            logging.getLogger("vortocode.im").warning("IM 会话存盘失败：%s", _exc_text(e)[:160])
            if self._input_controller is not None:
                self._input_controller.store.blocked = True
                raise

    # ------------------------------------------------------------ 配置自检（只诊断，不改判定）
    def inbound_state(self) -> str:
        """入站白名单的状态类别：ok / blocked_all（空白名单，全拒）/ owner_missing（漏了主人）。"""
        if not self.allow_from:
            return "blocked_all"
        if self.owner_id and self.owner_id not in self.allow_from:
            return "owner_missing"
        return "ok"

    def allow_from_warning(self) -> Optional[str]:
        """白名单配错时的一句人话提醒（开机横幅 + /status 都用）；配置正常返回 None。

        **判定逻辑一个字都不改**——下面两种都是显式配置的直接后果，继续按 fail-closed 丢消息。
        这里只解决可诊断性：这两种配错的表现都是"机器人装死"，主人第一反应是"坏了/连不上"，
        排查能耗一整晚。开机就把话说明白，比什么都省事。
        """
        if not self.allow_from:
            # 空白名单是合法的 fail-closed 配置（"空 ≠ 不限制"），但必须说出来。
            return ("⚠ 入站白名单（allowFrom）为空 → 当前**拒绝一切入站消息**，包括你自己。"
                    "清掉 VORTOONE_IM_ALLOW_FROM（回到只放 owner）或把要放行的 id 填进去。")
        if self.channel == "telegram" and self.allow_from - {self.owner_id}:
            return ("⚠ Telegram 当前只支持主人单人会话；额外白名单成员会被拒绝。"
                    "多人使用须先完成逐人会话、工作区和额度隔离。")
        if self.owner_id and self.owner_id not in self.allow_from:
            # 配了白名单却漏了自己：主人的消息、以及**审批 y/n 与按钮点击**都在第一道闸就被丢，
            # 表现为"机器人不理我 + 每个确认都等到 600s 超时被拒"，极难猜到是白名单漏了自己。
            return (f"⚠ 入站白名单（allowFrom）里没有 owner（{self.owner_id}）→ 你自己发的消息和"
                    f"审批（y/n、按钮点击）都会被白名单闸丢掉，表现为「机器人不理人、确认永远超时」。"
                    f"这是显式配置，判定不会为你放宽——把 {self.owner_id} 加进 "
                    f"VORTOONE_IM_ALLOW_FROM（或通道专属的 *_ALLOW_FROM）。")
        return None

    # ------------------------------------------------------------ 开机横幅（去重）
    def _hello_stamp_path(self) -> Path:
        if self.conversation == "isolated":
            return state_dir(self.repo_root) / "im-bots" / self._sid / "hello.json"
        return state_dir(self.repo_root) / "logs" / "im_hello.json"

    def _should_say_hello(self) -> bool:
        """这次重启值不值得跟主人说一声。

        为什么要判：横幅挂在**每次进程启动**上，而部署就是重启。2026-08-01 一晚部署八次，
        主人的对话里就插了八条一模一样的"已就绪"，把真正的卡片和结果冲散了。
        横幅本身有用（久宕后恢复、白名单配错），坏在**routine 重启也照说不误**。

        判据：距上次说过不足 ``VORTOONE_IM_HELLO_QUIET_MIN`` 分钟（默认 30）就闭嘴。
        连着部署几次只会看见第一条；真宕了几小时再回来照样报平安。
        设成 0 = 每次都说（今天的行为，留给想要它的人）。

        **有警告时不走这条**（调用方保证）：白名单配错的表现是"机器人装死"，
        那句提醒漏一次就可能让人排查一整晚。
        """
        try:
            quiet_min = float(os.getenv("VORTOONE_IM_HELLO_QUIET_MIN", "30") or 30)
        except ValueError:
            quiet_min = 30.0
        if quiet_min <= 0:
            return True
        try:
            last = float(json.loads(
                self._hello_stamp_path().read_text(encoding="utf-8")).get("at") or 0)
        except Exception:  # noqa: BLE001 —— 没有/坏了都当"没说过"，宁可多说一句
            return True
        return (time.time() - last) >= quiet_min * 60

    def _mark_hello_said(self) -> None:
        p = self._hello_stamp_path()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"at": time.time()}), encoding="utf-8")
        except Exception:  # noqa: BLE001 —— 写不下就当没去重，绝不因此拦住启动
            pass

    # ------------------------------------------------------------ 主循环
    async def run(self) -> None:
        claim = getattr(self.adapter, "claim_polling", None)
        if claim is not None:
            claim()
        # 时间戳用 time.time()（墙钟）不用 monotonic：要跨进程重启比较，monotonic 重启即归零。
        warn = None if self.notification_only else self.allow_from_warning()
        if warn or self._should_say_hello():
            hello = (f"🤖 VortoOne 已就绪 · 仓库 {Path(self.repo_root).name}。"
                     f"发任务给我跑隔离流水线；/help 看用法。")
            if self.session_role == "research_read":
                hello = "🔎 只读项目助手已就绪；可读取和检索所选项目。开发与审批请回 Desktop 或原总助手处理。"
            if self.notification_only:
                hello = "🔔 VortoOne 通知已就绪；任务完成、失败或需要确认时提醒你，请在 Desktop 处理任务与确认。"
            if warn:
                hello += "\n" + warn
            await self._safe_send(hello)
            self._mark_hello_said()
        await self.flush_pending_notices()      # 上次断连/下线期间攒下的通知，开机就补
        if self.conversation == "primary" and self._heartbeat_every > 0 and self._heartbeat_task is None:
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        try:
            async for ev in self.adapter.poll():
                try:
                    await self._on_event(ev)
                except Exception as e:  # noqa: BLE001 —— 单条事件出错不拖垮长轮询
                    await self._safe_send(f"（处理消息出错：{_exc_text(e)}）")
        finally:
            t, self._heartbeat_task = self._heartbeat_task, None
            if t is not None:
                t.cancel()                                # 桥停了心跳也得停，别留孤儿协程
            jobs = [job for job in self._pr_jobs.values() if not job.done()]
            if jobs:                                      # 开 PR 在项目运行时那边做：给点时间收尾报结果，不无限等
                _done, rest = await asyncio.wait(jobs, timeout=5)
                for job in rest:
                    job.cancel()

    # ------------------------------------------------------------ 活性 / 未送达补发
    def liveness(self) -> dict:
        """本桥的活性快照（转发通道的计数 + 桥自身状态）。**不含任何凭证/会话标识**。"""
        lv = {}
        try:
            lv = dict(self.adapter.liveness())
        except Exception:  # noqa: BLE001 —— 自定义 adapter 没实现就给空，别让运维面挂掉
            lv = {}
        lv["channel"] = self._sid.split("-")[1] if "-" in self._sid else "im"
        lv["busy"] = (self._input_controller.busy() if self._input_controller is not None else
                      self._turn_task is not None and not self._turn_task.done())
        if self._input_controller is not None:
            store = self._input_controller.store
            lv["input_storage"] = "blocked" if store.blocked else "full" if store.full else "ready"
        lv["role"] = "notify" if self.notification_only else "interactive"
        lv["conversation"] = self.conversation
        lv["policy"] = self.session_role
        lv["queued"] = len(self._pending_msgs)
        # 入站闸的配置状态（只给类别，不给 id）：「机器人装死」时一眼看出是不是白名单把人挡在外面。
        # 只发通知的角色本来就不收入站，不报。真机 2026-10-11：交互角色继承了 .env 里 ''（全拒）。
        lv["inbound"] = "ok" if self.notification_only else self.inbound_state()
        lv["ignored"] = int(getattr(self, "_ignored", 0))                    # 被入站闸丢掉的条数
        lv["ignored_no_mention"] = int(getattr(self, "_ignored_no_mention", 0))
        try:
            from src.scheduling.notices import pending_undelivered_count
            lv["undelivered"] = pending_undelivered_count(self.repo_root)
        except Exception:  # noqa: BLE001
            lv["undelivered"] = 0
        return lv

    def _pending_undelivered(self) -> int:
        """补发队列里还剩几条。读不到当 0——补发是旁路，绝不能反过来拖垮心跳。"""
        if self.conversation == "isolated":
            return 0
        try:
            from src.scheduling.notices import pending_undelivered_count
            return int(pending_undelivered_count(self.repo_root) or 0)
        except Exception:  # noqa: BLE001
            return 0

    async def flush_pending_notices(self) -> dict:
        """把断连期间没送到的通知补推一条汇总给主人。

        触发点有两个：桥启动（run 的开头）、心跳循环发现通道重连过。恢复了却要人自己去翻台账，
        等于"补发"永远是人手动干的活——2026-07-28 早上那次补发就是我手动跑脚本干的。
        """
        if self.conversation == "isolated":
            return {"sent": 0, "dropped": 0, "kept": 0}
        try:
            from src.scheduling.notices import flush_undelivered
            return await flush_undelivered(self.repo_root, self.notify_send)
        except Exception:  # noqa: BLE001 —— 补发是旁路，绝不能拖垮开机/心跳
            return {"sent": 0, "dropped": 0, "kept": 0}

    async def _heartbeat_loop(self) -> None:
        """后台任务安静太久时报个平安：阶段 + 已用时。**只在真有任务在跑时说话**。

        为什么不复用 _on_task_update：安静期恰恰是因为没有 update 事件，事件驱动在这里必哑。
        """
        while True:
            try:
                await asyncio.sleep(self._heartbeat_every)
                # 补发的触发条件有两个，**第二个比第一个重要**：
                #   ① 通道重连过——之前多半有通知没送出去；
                #   ② 队列里就是有东西——不管为什么进去的。
                # 只认①的话，**别的进程排进来的通知永远等不到**：`notify_owner` 是进程内的
                # （_OWNER_NOTIFIER 是 serve 进程的模块全局），而 cron 的 command: 作业是
                # 子进程——`vc pipeline tick` 在那里发现"该你批了"，只能落台账 + 排队。
                # 桥要是连着好几天不断，那条就一直躺着，12 小时后按 STALE_HOURS 当过期丢掉。
                # 结果是"卡住了叫人"从来叫不到人（2026-09-10 真机逮到：作业配好了却是哑的）。
                # 队列为空时 pending_undelivered_count 只读一个小文件，不值得为它省。
                reconnects = int(self.liveness().get("reconnects") or 0)
                queued = self._pending_undelivered()
                if reconnects != self._seen_reconnects or queued:
                    self._seen_reconnects = reconnects
                    await self.flush_pending_notices()
                if self.notification_only:
                    continue
                runner = self._runner
                if runner is None:
                    continue
                now = time.monotonic()
                for task in list(runner.list() or []):
                    if getattr(task, "status", "") != "running":
                        self._task_started.pop(getattr(task, "id", ""), None)
                        continue
                    tid = task.id
                    self._task_started.setdefault(tid, now)
                    last = self._task_prog.get(tid)
                    if last is not None and now - last < self._heartbeat_quiet:
                        # 只有真的播过进度才进入静默窗；缺省值不能依赖宿主机 uptime。
                        continue
                    self._task_prog[tid] = now
                    stage = _strip((task.log or ["（准备中）"])[-1])[:60]
                    await self._safe_send(
                        f"⏳ {tid} 仍在跑 · {stage} · 已用 "
                        f"{_fmt_elapsed(now - self._task_started[tid])}")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 —— 心跳是附加品，绝不能拖垮桥
                continue

    async def _on_event(self, ev) -> None:
        """**IM 侧唯一的入站闸**（三道，全是默认拒绝方向；通道适配器一律不自己判定）。

        ① Telegram 单主人门：非 owner 一律丢（固定 owner 回复路由/会话，不可扩白名单）。
           其余通道按白名单判；空白名单 = 谁都不行（含 owner）。
        ② 群提及门：群聊里没显式 @ 到本机器人 → 当没看见。陌生群/被拉进的群不再能驱动 agent。
        ③ 审批仍只认 owner：白名单可以放同事进来聊天，但**批准/拒绝确认是特权动作**，
           只有配对的主人能点——白名单变宽绝不能顺带把审批权变宽。

        回复路由（钉钉 sessionWebhook 等）也只跟**过了闸**的事件走：commit_reply_target 在
        ①② 之后才调——被丢掉的消息若能改写回复目标，陌生人发一条废话就能把 agent 的后续
        产出（进度/结果/确认提问）劫到自己的会话里。
        """
        sender = str(ev.sender_id)
        if self.notification_only:
            self._ignored += 1
            return
        # Telegram 当前 transport 固定把回复发给 owner，且整桥只保留一个会话。
        # 仅放宽 allowFrom 会把别人的输入/结果串进主人的私聊与历史；在真正的逐人
        # 会话和回复路由落地前，必须在此 fail-closed，不允许配置绕过。
        if self.channel == "telegram" and sender != self.owner_id:
            self._ignored += 1
            return
        if sender not in self.allow_from:           # ① 白名单外：静默忽略并计数
            self._ignored += 1
            return
        if getattr(ev, "is_group", False) and not getattr(ev, "mentioned", False):
            self._ignored_no_mention += 1           # ② 群里没 @ 到 → 当没看见
            return
        self.adapter.commit_reply_target(ev)        # 过了闸，才采纳本条的回复路由
        if ev.kind == "callback":                   # 按钮点击 → 解开对应确认 Future
            if sender != self.owner_id:             # ③ 审批只认主人
                self._ignored += 1
                return
            fut = self._pending.get(ev.callback_id)
            if fut is not None and not fut.done():
                fut.set_result(bool(ev.approved))
            elif fut is None and self.conversation == "isolated":
                await self.adapter.ack_callback(ev)
                return  # A specialist entry never consumes another bot's durable approval.
            elif fut is None and str(ev.callback_id).startswith("dsp-"):
                await self.adapter.ack_callback(ev)
                await self._decide_dispatch(str(ev.callback_id), bool(ev.approved))
                return
            elif fut is None and str(ev.callback_id).startswith("dpr-"):
                await self.adapter.ack_callback(ev)
                await self._open_dispatch_pr("dsp-" + str(ev.callback_id)[4:], bool(ev.approved))
                return
            elif fut is None and str(ev.callback_id).startswith("dgl-"):
                await self.adapter.ack_callback(ev)
                await self._confirm_dispatch_goal("dsp-" + str(ev.callback_id)[4:], bool(ev.approved))
                return
            elif fut is None and str(ev.callback_id).startswith("cdx-"):
                await self.adapter.ack_callback(ev)
                await self._decide_codex_action(str(ev.callback_id), bool(ev.approved))
                return
            await self.adapter.ack_callback(ev)
            return
        if ev.kind == "message":
            text = (ev.text or "").strip()
            imgs = list(getattr(ev, "images", []) or [])
            atts = list(getattr(ev, "files", []) or [])
            bad = str(getattr(ev, "unsupported", "") or "").strip()
            if self._input_controller is not None:
                command = _norm_cmd(text.split()[0] if text.split() else "")
                await self._input_controller.receive(ev, text, imgs, atts,
                    command if command.startswith("/") else "")
                return
            if bad:
                # 附件取不到就**如实说**——静默丢弃等于让人对着石沉大海干等
                await self._safe_send(f"⚠️ {bad}")
            if not text and not imgs and not atts:
                return
            # 归一化之后再判是不是命令：全角斜杠（／，中文输入法默认出这个）走 startswith("/")
            # 是 False，于是 `／ok` 不会被当命令，而是**当成一句任务丢给 agent 去跑**——
            # 比回一句"未知命令"糟得多。这道门和下面的分发用同一把尺子。
            if _norm_cmd(text.split()[0] if text.split() else "").startswith("/"):
                await self._handle_command(text)
                return
            # 研究员助手第一次见面：先请本人自述人设，再开始干活。
            # **不由管理员代填**——本人两句话胜过旁人揣摩三段。
            # 常驻助理（通用范围）不走这道门：「关于你」在 Desktop 身份卡里填，没填也能直接聊；
            # 否则主人发一句「你好」只会收到引导语、不进对话也不落记录（真机 2026-10-11）。
            if self.session_role == "standard" and not self._with_dev and self.workspace_scope != "general" and not self._load_persona():
                if len(text) >= 8:                       # 够长就当作自述收下
                    self._save_persona(text)
                    await self._safe_send(
                        "✅ 记住了，我按这个来。之后 /persona 可随时看或改。\n\n现在说说要我做什么？")
                else:
                    await self._safe_send(self.persona_prompt())
                return
            if self._turn_task is not None and not self._turn_task.done():
                if self._queue_cap == 0:
                    await self._safe_send("当前 bot 正在执行或清理，这条消息未受理；请稍后重试。")
                    return
                if len(self._pending_msgs) >= self._queue_cap:
                    await self._safe_send(
                        f"⏳ 前面还有 {len(self._pending_msgs)} 条排着，这条没收下——"
                        f"先等等，或 /stop 中断当前任务。")
                    return
                self._pending_msgs.append((text, imgs, atts))
                await self._safe_send(
                    f"📥 已排队（前面 {len(self._pending_msgs) - 1} 条 + 1 个在跑）"
                    f"，跑完自动接着处理。/stop 可中断当前任务。")
                return
            if not self._start_turn(text, imgs, atts):
                await self._safe_send("托管 IM 的模型额度已满，这条消息未受理；请稍后重试。")

    def _start_turn(self, text: str, images: list, files: list) -> bool:
        """起一个回合，收尾时自动取下一条排队消息——队列在这里前进，不靠外部驱动。"""
        if self._input_controller is not None:
            return False  # Managed messages must enter through their durable receipt.
        claim = getattr(self, "_claim_turn", None)
        release = claim() if claim is not None else (lambda: None)
        if release is None:
            return False
        async def _runner():
            try:
                await self._run_turn(text, images=images, files=files)
            finally:
                release()
                if self._pending_msgs:
                    nxt_text, nxt_imgs, nxt_files = self._pending_msgs.pop(0)
                    left = len(self._pending_msgs)
                    await self._safe_send(f"▶️ 接着处理排队的消息"
                                          + (f"（还剩 {left} 条）" if left else "") + "：")
                    self._start_turn(nxt_text, nxt_imgs, nxt_files)
        try:
            self._turn_task = asyncio.create_task(_runner())
        except BaseException:
            release()
            raise
        self._turn_task.add_done_callback(lambda _task: release())
        return True

    async def shutdown(self) -> None:
        """Wait for this binding's turns before releasing its adapter/registration."""
        from src.utils.async_ops import cancel_requested, request_cancel
        self._pending_msgs.clear()
        if self._input_controller is not None:
            await self._input_controller.close()
        turn = self._turn_task if self._input_controller is None else None
        tasks = [task for task in (turn, self._heartbeat_task, *self._pr_jobs.values())
                 if task is not None and task is not asyncio.current_task() and not task.done()]
        for task in tasks:
            if not cancel_requested(task):
                request_cancel(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _handle_command(self, text: str) -> None:
        raw_cmd = text.split()[0]
        cmd = _norm_cmd(raw_cmd)
        if self.conversation == "isolated" and cmd not in {"/help", "/status", "/stop", "/new", "/persona"}:
            if getattr(self, "_claim_turn", None) is not None:
                await self._safe_send("这是托管的只读项目入口；开发与审批请回 Desktop 或原总助手处理。")
            else:
                await self._safe_send("这是独立 bot 会话；任务下发和跨 bot 审批请回总助手处理。")
            return
        if self.workspace_scope != "project" and (
                cmd in {"/task", "/tasks"} or cmd in _PIPE_LIST or cmd in _PIPE_GO
                or cmd in _PIPE_URL or cmd in _PIPE_VERDICTS):
            await self._safe_send("这个命令需要 Project 工作区；当前 Runtime 不具备项目权限。")
            return
        if cmd == "/mode":
            await self._safe_send(
                "已取消 plan / build 模式切换；所有操作统一由安全监管与确认门按具体动作类别逐项判定。"
            )
        elif cmd == "/bind" and self.channel == "telegram":
            await self._safe_send("已完成主人配对；旧配对码不能再次使用。")
        elif cmd == "/status":
            busy = (self._input_controller.busy() if self._input_controller is not None else
                    self._turn_task is not None and not self._turn_task.done())
            msg = (f"仓库 {Path(self.repo_root).name} · "
                   f"{'运行中' if busy else '空闲'} · 白名单 {len(self.allow_from)} 人 · "
                   f"已忽略白名单外 {self._ignored} 条、群里没 @ 我 {self._ignored_no_mention} 条")
            msg += "\n" + self._session_age_line()
            if self.session_role == "research_read":
                msg += "\n只读研究：项目内读取/检索，无执行、写入或联网权限。"
            pipe = self._pipeline_status_line() if self.workspace_scope == "project" and self.session_role == "standard" else ""
            if pipe:
                msg += "\n" + pipe
            recent = self._recent_plan() if self.workspace_scope == "project" and self.session_role == "standard" else None
            if recent:
                msg += f"\n最近计划：{recent}"
            warn = self.allow_from_warning()             # 白名单配错的自检（开机横幅可能早刷没了）
            if warn:
                msg += "\n" + warn
            await self._safe_send(msg)
        elif cmd == "/new" and self._shares_main_chat():
            await self._safe_send("手机和电脑现在共用一段主要聊天，不能在这里清空。"
                                  "想换个话题，可以在 Desktop 里开一个旁聊。")
        elif cmd == "/new":
            self.agent.history = []
            from src.agents.conversation_state import restore_agent_compression
            restore_agent_compression(self.agent, None)
            if hasattr(self.agent, "plan"):
                self.agent.plan = None
            self._persist()
            await self._safe_send("已开新会话（清空上下文）。")
        elif cmd == "/task":
            await self._submit_task(text[len("/task"):].strip())
        elif cmd == "/tasks":
            await self._list_tasks()
        elif cmd == "/persona":
            arg = text[len("/persona"):].strip()
            if arg:
                self._save_persona(arg)
                await self._safe_send("✅ 人设已更新：\n" + arg[:300])
            else:
                cur = self._load_persona()
                await self._safe_send(("当前人设：\n" + cur) if cur
                                      else "还没设人设。\n" + self.persona_prompt())
        elif cmd == "/stop":
            from src.utils.async_ops import cancel_requested, request_cancel
            t = self._turn_task
            n = len(self._pending_msgs)
            self._pending_msgs.clear()             # 中断=连排队的一起清，否则"停"了还会继续冒
            if t is not None and not t.done():
                if not cancel_requested(t):
                    request_cancel(t)
                message = "⏹ 已请求停止，正在核对执行退出" if getattr(self, "_claim_turn", None) is not None else "⏹ 已中断当前任务"
                await self._safe_send(message
                                      + (f"，并清掉 {n} 条排队消息。" if n else "。"))
            else:
                await self._safe_send("当前没有在跑的任务。" + (f"（清掉了 {n} 条排队）" if n else ""))
        elif cmd in _PIPE_LIST:
            await self._pipe_list(text.split(maxsplit=1)[1].strip()
                                  if len(text.split(maxsplit=1)) > 1 else "")
        elif cmd in _PIPE_GO:
            await self._pipe_go(text.split(maxsplit=1)[1].strip()
                                if len(text.split(maxsplit=1)) > 1 else "")
        elif cmd in _PIPE_URL:
            await self._pipe_url(text.split(maxsplit=1)[1].strip()
                                 if len(text.split(maxsplit=1)) > 1 else "")
        elif cmd in _PIPE_VERDICTS:
            await self._pipe_review(_PIPE_VERDICTS[cmd],
                                    text.split(maxsplit=1)[1].strip()
                                    if len(text.split(maxsplit=1)) > 1 else "")
        elif cmd == "/help":
            if self.conversation == "isolated":
                await self._safe_send("这是独立 bot 会话。/status 看状态，/stop 中断，/new 清空本会话，"
                                      "/persona 查看或修改本 bot 的职责说明。任务下发和跨 bot 审批请回总助手。")
                return
            await self._safe_send(
                "直接发任务 → 我跑隔离流水线（分解/实现/自测/落 vorto 分支）。\n"
                "/task <描述> 后台跑（不占当前会话，进度自动推、完成发开 PR 按钮）· /tasks 看后台任务。\n"
                "/status 看状态 · /stop 中断当前任务 · /new 清空会话。\n"
                "/pipe 看流水线 · /ok 批（批完自动往下推）· /no <意见> 驳回 · /later 挂起 · "
                "/go 推一道（对外工序会弹按钮）· /url <链接> 登记已发布的链接（之后数据自动查）。\n"
                "中文别名 /批 /驳 /挂 /推 /链接。\n"
                "写文件/跑命令/开 PR 会发按钮让你确认（人在关口）。")
        else:
            # 认不出时**把看不见的东西显出来**。"未知命令 /no"配上你明明打了 /no，
            # 是最难查的一类报错——真相往往是中间混了个零宽字符或全角斜杠。
            hint = ""
            if raw_cmd != cmd:
                hint = f"（我收到的是 {raw_cmd!r}，归一化后 {cmd!r}）"
            await self._safe_send(f"未知命令 {cmd}。/help 看用法。{hint}")

    def _session_age_line(self) -> str:
        """会话攒了多少轮——**长了要提醒清**。

        真机 2026-09-10：会话里躺着 40 条关于"非科技行业财报"的历史，用户毫不知情地在同一个
        窗口里聊流水线，于是得到一份财报。**没有任何迹象提醒他该 /new 了**——旧上下文不会
        自己说话，它只会安静地把新问题拽回旧话题。
        """
        try:
            turns = len([m for m in (getattr(self.agent, "history", None) or [])
                         if isinstance(m, dict) and m.get("role") == "user"])
        except Exception:  # noqa: BLE001
            return "会话：读不到历史"
        if turns >= _STALE_TURNS:
            return (f"会话：已 {turns} 轮**未清**——旧话题会把新问题拽回去"
                    f"（今天就撞过一次）。想换个话题先 /new。")
        return f"会话：{turns} 轮" + ("（还很新）" if turns <= 2 else "")

    def _pipeline_status_line(self) -> str:
        """/status 里的流水线一行。两个世界各报各的，人才看得出自己在哪个里面。"""
        try:
            runs = self._live_runs()
        except Exception:  # noqa: BLE001
            return ""
        if not runs:
            return "流水线：没有在跑的"
        waiting = [r for r in runs if r.status == "awaiting_review"]
        if waiting:
            first = waiting[0]
            what = first.awaiting().id if first.awaiting() is not None else "?"
            return (f"流水线：{len(runs)} 条在跑，**{len(waiting)} 条等你批**"
                    f"（{first.run_id} 停在「{what}」）· /pipe 看 · /ok 批")
        return f"流水线：{len(runs)} 条在跑，暂无需要你批的 · /pipe 看"

    def _pipeline_pointer(self) -> str:
        """给主 agent 的回合加一行**指针**：现在有没有流水线在等人。

        真机 2026-09-10：用户打了一句"我没看到文本"，收到的是一份非科技行业财报。
        那个窗口里其实有**两个世界**——`/` 开头的命令由桥确定性处理、不经过模型；其他任何话
        丢给主 agent，而**主 agent 的上下文里根本没有流水线这回事**。它拿着几十条旧对话历史，
        把那句话理解成"你上次发的财报我没收到"，于是重发了一遍。从它的角度完全合理。

        **只给指针不给内容**，两个理由：
        - 产出物是带污点的，把内容注进每个回合等于把污点扩散到整个会话；
        - 系统提示在会话内必须字节级稳定（前缀缓存），动态状态只能进回合消息。
        """
        try:
            runs = self._live_runs()
        except Exception:  # noqa: BLE001 —— 指针是附加品，读不到就不加
            return ""
        if not runs:
            return ""
        waiting = [r for r in runs if r.status == "awaiting_review"]
        if waiting:
            first = waiting[0]
            what = first.awaiting().id if first.awaiting() is not None else "?"
            tail = f"（还有 {len(waiting) - 1} 条也在等）" if len(waiting) > 1 else ""
            return (f"\n\n（流水线状态：{first.run_id} 停在工序「{what}」等用户批{tail}。"
                    f"用户要看内容/批准请让他用 /pipe、/ok、/no <意见>——**这些是桥的命令，"
                    f"不经过你**，你不要代为执行或转述产出物内容。）")
        return (f"\n\n（流水线状态：{len(runs)} 条在跑，暂无需要用户批的。"
                f"用户可用 /pipe 查看。）")

    # ------------------------------------------------------------ 流水线（在手机上批）
    def _live_runs(self) -> list:
        """还没走完的流水线运行，等人批的排最前——手机上第一屏就该是"该你管的"。"""
        from src.workflow.pipeline.pipeline import PipelineStore
        runs = [r for r in PipelineStore(self.repo_root).list()
                if r.status not in {"done", "abandoned"}]
        return sorted(runs, key=lambda r: (r.status != "awaiting_review", r.created), reverse=False)

    def _resolve_run(self, token: str):
        """把用户随手打的一小截认成某个运行。返回 (run, 错误话术)。

        **run id 可以整个省掉**：只有一条在等你批时，`/ok` 就是批它——手机上让人抄
        `prun-content-ops-ed3c577a` 是折磨。多于一条就把候选列出来让人指定，绝不替他挑一个。
        """
        runs = self._live_runs()
        if not runs:
            return None, "现在没有在跑的流水线。"
        if token:
            hit = [r for r in runs if r.run_id.startswith(token) or token in r.run_id]
            if len(hit) == 1:
                return hit[0], ""
            if not hit:
                return None, f"没找到匹配「{token}」的运行。/pipe 看全部。"
            ids = "\n".join(f"· {r.run_id}" for r in hit[:6])
            return None, f"「{token}」匹配到 {len(hit)} 条，说清楚是哪条：\n{ids}"
        waiting = [r for r in runs if r.status == "awaiting_review"]
        if len(waiting) == 1:
            return waiting[0], ""
        if not waiting:
            return None, "现在没有等你批的工序。/pipe 看流水线状态。"
        ids = "\n".join(f"· {r.run_id} 等批：{(r.awaiting().id if r.awaiting() else '?')}"
                         for r in waiting[:6])
        return None, f"有 {len(waiting)} 条在等你批，说清楚是哪条：\n{ids}"

    async def _pipe_list(self, token: str) -> None:
        if token:
            run, err = self._resolve_run(token)
            if run is None:
                await self._safe_send(err)
                return
            from src.workflow.pipeline.pipeline import review_fingerprint
            from src.workflow.pipeline.products import MAX_PREVIEW_CHARS, ProductStore
            store = ProductStore(self.repo_root)
            products = {s.product_id: store.load(s.product_id) for s in run.stages if s.product_id}
            waiting = run.awaiting()
            product = products.get(waiting.product_id) if waiting is not None else None
            fingerprint = review_fingerprint(self.repo_root, run, product) if product else ""
            if product and len(json.dumps(product.payload, ensure_ascii=False, indent=2)) > MAX_PREVIEW_CHARS:
                fingerprint = ""  # 截断摘要不能获得完整产出的审批凭据
            self._pipeline_previews.pop(run.run_id, None)
            if await self._safe_send(self._pipe_detail(run, products=products)) and fingerprint:
                self._pipeline_previews[run.run_id] = fingerprint
            return
        runs = self._live_runs()
        if not runs:
            await self._safe_send("现在没有在跑的流水线。")
            return
        lines = []
        for r in runs[:8]:
            mark = "📋" if r.status == "awaiting_review" else ("⛔" if r.status == "failed" else "▶️")
            tail = f" 等批：{r.awaiting().id}" if r.awaiting() is not None else ""
            lines.append(f"{mark} {r.pipeline} · {r.run_id}\n   {r.status}{tail}")
        await self._safe_send("\n".join(lines))

    def _pipe_detail(self, run, *, products=None) -> str:
        """一条运行的细节。**等你批的那一道要把内容摊开**——只给一句 summary 就让人点头，
        那个"批"字没有意义：他批的是自己没看过的东西（真机反馈："我没看到文本"）。
        其余工序仍只给摘要，否则一屏刷满历史产出，真正要看的反而被埋掉。
        """
        from src.workflow.pipeline.products import MAX_PREVIEW_CHARS, ProductStore, render_payload
        store = ProductStore(self.repo_root)
        lines = [f"{run.pipeline} · {run.run_id} · {run.status}"]
        for stage in run.stages:
            line = f"  {stage.status} · {stage.id}"
            if stage.attempts > 1:
                line += f"（第 {stage.attempts} 次）"
            lines.append(line)
            if stage.product_id:
                product = (products.get(stage.product_id) if products is not None
                           else store.load(stage.product_id))
                if product is None:
                    lines.append(f"     ↳ 产出物 {stage.product_id} 读不到")
                else:
                    mark = " ⚠外部来源" if product.tainted else ""
                    lines.append(f"     ↳ {product.summary or product.kind}{mark}")
                    if stage.status == "awaiting_review":
                        body = json.dumps(product.payload, ensure_ascii=False, indent=2)
                        if len(body) > MAX_PREVIEW_CHARS:
                            from src.gateway.public_url import review_link
                            body = (render_payload(product.payload)
                                    + "\n内容较长，请打开审批台审阅完整产出；此摘要不能直接批准。"
                                    + review_link(run.run_id))
                        if body:
                            lines.append("")
                            lines.append(body)
                            lines.append("")
            if stage.note:
                lines.append(f"     ↳ {stage.note}")
        return "\n".join(lines)

    async def _pipe_url(self, rest: str) -> None:
        """登记一条已发布的链接。**你只需要给一次链接**，数字之后由 `vc stats` 定期去查。

        为什么不是让你报数字：手填能用，但每轮要人记得去查、去算、去打字，这种事第三天就
        没人做了。发完文章顺手发一句链接，成本接近于零。
        """
        from src.workflow.pipeline.channel_stats import known_unsupported, register_url

        url = rest.split()[0] if rest.split() else ""
        if not url.lower().startswith(("http://", "https://")):
            await self._safe_send("用法：/url <已发布的链接>\n例：/url https://www.bilibili.com/video/BV1xx")
            return
        runs = self._live_runs()
        run_id = runs[0].run_id if runs else ""
        if not register_url(self.repo_root, url, run_id=run_id):
            await self._safe_send("登记失败（写不进台账）。")
            return
        msg = f"✅ 已登记{('（归到 ' + run_id + '）') if run_id else ''}：{url}"
        # **当场告诉你这个渠道到底查不查得到**（只查本地那张表，不联网）——等到出数据那天
        # 才发现是空的，那一轮就白等了。
        known = known_unsupported(url)
        if known is not None:
            # 查不到就现在说。等到 measure 那天才发现是空的，那一轮的数据就白等了。
            msg += f"\n⚠ 但这个渠道**查不到数据**：{known.reason}\n数据回流那一步会跳过它。"
        else:
            msg += "\n数据由定时作业自动查，不用你报数字。"
        await self._safe_send(msg)

    async def _pipe_go(self, token: str) -> None:
        """手动推一道工序。

        存在的理由是**无人值守推不动的那一类**：对外工序在 cron 里连试都不试（没有确认通道），
        通知会说"这一步要你带授权来"——那句话在手机上得有个落点，否则人只能爬去终端。
        这里人就在关口，对外动作会弹按钮问你。
        """
        runs = self._live_runs()
        if token:
            run, err = self._resolve_run(token)
        elif len(runs) == 1:
            run, err = runs[0], ""
        else:
            run, err = None, ("现在没有在跑的流水线。" if not runs else
                              "有多条在跑，说清楚是哪条：\n"
                              + "\n".join(f"· {r.run_id}" for r in runs[:6]))
        if run is None:
            await self._safe_send(err)
            return
        if run.awaiting() is not None:
            await self._safe_send(f"{run.run_id} 停在「{run.awaiting().id}」等你批，"
                                  f"先 /ok 或 /no <意见>。")
            return
        if self._turn_task is not None and not self._turn_task.done():
            await self._safe_send("有活在跑，先等它跑完或 /stop。")
            return
        await self._safe_send(f"▶️ 推进 {run.run_id}…")
        self._start_pipeline_advance(run.run_id)

    async def _pipe_review(self, verdict: str, rest: str) -> None:
        """人批三档。**判定全在这里确定性地做，不经过模型**——批不批是人的意思，
        让模型去理解一句话再决定，等于把人闸换成一次概率事件。
        """
        from src.workflow.pipeline.pipeline import review as _review

        token, comment = "", rest.strip()
        first = comment.split(maxsplit=1)[0] if comment else ""
        if first:
            candidate, err = self._resolve_run(first)
            # 第一个词只有**真能认出某条运行**时才当 run id，否则整句都是意见：
            # `/no 角度太窄` 里的"角度太窄"不该被当成 id 去查。
            # 但**长得像 run id 就一律当 run id**（哪怕认不出/认出多条）：否则
            # `/ok prun-content`（匹配到两条）会被当成一句意见，转头去批那条唯一在等的——
            # 用户明明指了名，系统却批了另一个，这比报错难查得多。
            if (candidate is not None and not err) or first.startswith("prun"):
                token = first
                comment = comment[len(first):].strip()

        run, err = self._resolve_run(token)
        if run is None:
            await self._safe_send(err)
            return
        if verdict == "reject" and not comment:
            await self._safe_send("驳回要写一句为什么——不说理由，重跑出来还是原样。\n"
                                  "例：/no 角度太窄，换个切入点")
            return

        fingerprint = self._pipeline_previews.pop(run.run_id, "")
        if not fingerprint:
            from src.gateway.public_url import review_link
            await self._safe_send(f"请先 /pipe {run.run_id} 查看完整产出，再回复 /ok、/no <意见> 或 /later。"
                                  + "长内容请在审批台审阅并处理。" + review_link(run.run_id))
            return
        result = _review(self.repo_root, run.run_id, verdict=verdict,
                         comment=comment, reviewer="im", review_token=fingerprint)
        if result.status in {"conflict", "busy", "storage_error", "missing"}:
            await self._safe_send(f"未完成审批：{result.reason}。请 /pipe {run.run_id} 重新查看。")
            return
        head = {"approve": "✅ 已批", "reject": "↩️ 已驳回", "defer": "⏸ 已挂起"}[verdict]
        await self._safe_send(f"{head} {run.run_id} · {result.reason}")
        if verdict in {"approve", "reject"} and result.status in {"running", "done"}:
            self._start_pipeline_advance(run.run_id)

    def _start_pipeline_advance(self, run_id: str) -> None:
        """批完立刻往下推一道。

        不推的话，你在手机上点了"批"，然后要等下一次 cron（可能两小时）才有动静——
        那不叫联动，那叫留言板。占用与 agent 回合同一个任务位，所以 /stop 一样能停它。
        """
        if self._turn_task is not None and not self._turn_task.done():
            return                                   # 有活在跑：等它跑完，下一次 tick 会接上
        self._turn_task = asyncio.create_task(self._run_pipeline_advance(run_id))

    def _advance_report(self, run_id: str, result) -> str:
        """推进跑完之后对人说的那句话。

        **和 tick 推的通知走同一个措辞生成器**：同一件事在两个入口说成两样，人得自己去对——
        真机第一次跑 /go 就撞上了：跑完只回一句"awaiting_review · 跑了 scout · 卡在 scout"，
        既没说产出是什么，也没说下一步该敲什么，而 tick 的通知里这两样都有。
        `advance` 的原始字段留在末尾一行，排查时还看得见。
        """
        from src.workflow.pipeline.pipeline import PipelineStore
        from src.workflow.pipeline.pipeline_tick import TickOutcome, outcome_message

        raw = (f"{result.status}"
               + (f" · 跑了 {'、'.join(result.ran)}" if result.ran else "")
               + (f" · 卡在 {result.blocked_on}" if result.blocked_on else "")
               + (f" · {result.reason}" if result.reason else ""))
        run = PipelineStore(self.repo_root).load(run_id)
        if run is None:
            return raw
        outcome = TickOutcome(run_id=run_id, pipeline=run.pipeline, status=result.status,
                              ran=list(result.ran), blocked_on=result.blocked_on,
                              reason=result.reason)
        try:
            return outcome_message(self.repo_root, run, outcome) + f"\n\n（{raw}）"
        except Exception:  # noqa: BLE001 —— 措辞出问题不该把跑完这件事本身也吞掉
            return raw

    async def _run_pipeline_advance(self, run_id: str) -> None:
        """推进一道工序，进度/确认按钮/终态都走与 agent 回合同一套事件流泵（`_drain`）。

        这里**给了确认通道**：对外工序会在你手机上弹按钮，而不是像无人值守那样直接拒绝。
        人就在关口——这正是把它接到 IM 上的意义。
        """
        from src.agents.pipeline_exec import build_stage_executor
        from src.workflow.pipeline.pipeline import advance

        q: asyncio.Queue = asyncio.Queue()
        confirm = self._make_confirm(q)
        self._bindings.bind(confirm=confirm,
                            progress=lambda m: q.put_nowait(("progress", _strip(str(m)))))

        async def _inner():
            try:
                execute = build_stage_executor(
                    self.repo_root, confirm=confirm,
                    on_progress=lambda m: q.put_nowait(("progress", _strip(str(m)))))
                result = await advance(self.repo_root, run_id, execute=execute)
                q.put_nowait(("final", self._advance_report(run_id, result)))
            except asyncio.CancelledError:
                q.put_nowait(("final", "（已取消）"))
                raise
            except Exception as e:  # noqa: BLE001
                q.put_nowait(("final", f"（推进出错：{e}）"))
            finally:
                q.put_nowait(("__done__", None))

        try:
            await self._drain(q, asyncio.create_task(_inner()))
        finally:
            # 与 agent 回合同一规矩：推进结束后不再指向这条事件流（迟到的确认立即拒绝，进度丢弃）。
            self._bindings.unbind("confirm", "progress")

    # ------------------------------------------------------------ 后台任务（不占回合）
    def _get_runner(self):
        if self._runner is None:
            from src.workflow.tasks.tasks import TaskRunner
            self._runner = TaskRunner(self.repo_root, self._task_worker,
                                      on_update=self._on_task_update)
        return self._runner

    async def _task_worker(self, task, on_progress):
        """后台 dev 任务：跑 dev_auto（open_pr=True + 后台确认门 + draft）；集成绿→按钮→draft PR。"""
        if self.workspace_scope != "project":
            raise RuntimeError("Development tasks require a Project workspace")
        from src.agents.dev_plan import load_plan
        from src.agents.main_agent import build_dev_tools
        tools = {t.name: t for t in build_dev_tools(self.repo_root, on_progress=on_progress,
                                                    confirm=self._bg_confirm, draft_pr=True)}
        # task-scoped plan_id 钉住本次计划，不靠"全局最新 plan"猜（并发多任务会串单，#128 评审）
        pid = f"bg-{task.id}"
        result = await tools["dev_auto"].handler({"task": task.prompt, "open_pr": True, "plan_id": pid})
        plan = load_plan(self.repo_root, pid)
        if plan is not None:
            task.plan_id = plan.plan_id
            task.branch = plan.branch
        return result

    async def _decide_dispatch(self, dispatch_id: str, approved: bool) -> None:
        """任务单通知上的按钮：批准 = 下发给常驻电脑上的项目，拒绝 = 撤回。

        由桥直接调派活台账，**不经过模型**（模型只能提议）；调用方已确认点按钮的是 owner。
        读过外部内容的任务单（tainted）不接受手机下发，只能在 Desktop 确认。决定记进审核记录。
        """
        from src.workflow.tasks import assistant_dispatch as dispatch
        verb = "下发" if approved else "撤回"
        try:
            entry = next((item for item in dispatch.list_dispatches(self.repo_root)
                          if item.get("id") == dispatch_id), None)
            if entry is None:
                await self._safe_send("这张任务单找不到了，可能已经处理过。")
                return
            if entry.get("tainted"):
                await self._safe_send("这张任务单是在读过网页等外部内容后写的，为安全起见只能在 Desktop 助理的「动态」里确认。")
                return
            entry = (await dispatch.approve(self.repo_root, dispatch_id, origin="im", decision_source="user") if approved
                     else dispatch.cancel(self.repo_root, dispatch_id, origin="im", decision_source="user"))
        except dispatch.DispatchError as error:
            await self._safe_send(f"没有{verb}：{error}")
            return
        try:
            from src.gateway.audit import record_decision_audit
            record_decision_audit(self.repo_root, session=self._sid, mode="",
                                  operation=f"{verb}任务单「{entry.get('title')}」到 {entry.get('project')}（手机）",
                                  decision=approved, tainted=False)
        except Exception:  # noqa: BLE001 —— 审计失败不撤销已做的决定，但要留痕
            import logging
            logging.getLogger("vortocode.im").warning("任务单决定未能记入审计：%s", dispatch_id)
        title = f"{entry.get('project')}：{entry.get('title')}"
        await self._safe_send(f"✅ 已下发——{title}。做完、失败或需要你回答时会通知你。" if approved
                              else f"已撤回——{title}。")

    async def _open_dispatch_pr(self, dispatch_id: str, approved: bool) -> None:
        """做完的任务单通知上的「开 PR」按钮：批准 = 推分支并开 draft PR。不经过模型；合并仍由人在 GitHub 上做。

        推分支要走网络、可能几分钟：放后台做，别让桥在这期间收不了你的消息；同一张单连点只开一次。"""
        if not approved:
            await self._safe_send("好，先不开 PR。之后想开，跟我说一声或在 Desktop 任务卡上点。")
            return
        running = self._pr_jobs.get(dispatch_id)
        if running is not None and not running.done():
            await self._safe_send("这张单的 PR 正在开，好了告诉你。")
            return
        await self._safe_send("⏳ 正在推分支、开 draft PR……")
        self._pr_jobs[dispatch_id] = asyncio.create_task(self._open_dispatch_pr_job(dispatch_id))

    async def _open_dispatch_pr_job(self, dispatch_id: str) -> None:
        from src.workflow.tasks import assistant_dispatch as dispatch
        try:
            try:
                entry = await dispatch.open_pr(self.repo_root, dispatch_id)
            except dispatch.DispatchError as error:
                await self._safe_send(f"没开成 PR：{error}")
                return
            try:
                from src.gateway.audit import record_decision_audit
                record_decision_audit(self.repo_root, session=self._sid, mode="",
                                      operation=f"为任务单「{entry.get('title')}」开 draft PR（手机）", decision=True,
                                      tainted=False)
            except Exception:  # noqa: BLE001
                import logging
                logging.getLogger("vortocode.im").warning("开 PR 决定未能记入审计：%s", dispatch_id)
            await self._safe_send(f"🔀 draft PR 开好了：{entry.get('pr_url')}")
        except Exception as error:  # noqa: BLE001 —— 后台任务的意外也要告诉主人，别静默吞掉
            await self._safe_send(f"没开成 PR：{_exc_text(error)}")
        finally:
            self._pr_jobs.pop(dispatch_id, None)

    async def _confirm_dispatch_goal(self, dispatch_id: str, approved: bool) -> None:
        """「算不算达成这条验收标准」按钮：批准 = 你亲自确认，记一条通过证据进个人目标。不经过模型。"""
        from src.workflow.tasks import assistant_dispatch as dispatch
        if not approved:
            await self._safe_send("好，这条先不算达成。之后觉得达成了，在目标卡上确认就行。")
            return
        try:
            entry = dispatch.confirm_goal(self.repo_root, dispatch_id)
        except dispatch.DispatchError as error:
            await self._safe_send(f"没记上：{error}")
            return
        link = entry.get("goal_link") or {}
        try:
            from src.gateway.audit import record_decision_audit
            record_decision_audit(self.repo_root, session=self._sid, mode="",
                                  operation=f"确认任务单「{entry.get('title')}」达成目标标准「{link.get('criterion')}」（手机）",
                                  decision=True, tainted=False)
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger("vortocode.im").warning("目标确认未能记入审计：%s", dispatch_id)
        progress = ""
        try:
            from src.workflow.workbench.personal_goals import PersonalGoals
            goal = PersonalGoals(self.repo_root).get(str(link.get("id")))
            progress = f"目标进度 {goal['progress']['passed']}/{goal['progress']['total']}" + (
                "，🎉 目标达成！" if goal.get("status") == "achieved" else "。")
        except Exception:  # noqa: BLE001 —— 读不到进度不影响已经记上的确认
            pass
        await self._safe_send(f"✅ 已记为通过：{link.get('criterion')}。{progress}")

    async def _decide_codex_action(self, action_id: str, approved: bool) -> None:
        """「助理想替你给 Codex 发…」通知上的按钮：批准后由 Mac 上的观察员交给 Codex。不经过模型。"""
        from src.scheduling import codex_watch
        try:
            action = codex_watch.decide_action(self.repo_root, action_id, approved, origin="im", decision_source="user")
        except codex_watch.CodexActionError as error:
            await self._safe_send(f"没有{'批准' if approved else '拒绝'}：{error}")
            return
        try:
            from src.gateway.audit import record_decision_audit
            verb = "批准给 Codex 发话" if action.get("kind") == "message" else "批准叫停 Codex"
            record_decision_audit(self.repo_root, session=self._sid, mode="",
                                  operation=f"{verb if approved else '拒绝 Codex 动作'}「{action.get('thread_name')}」（手机）",
                                  decision=approved, tainted=bool(action.get("tainted")))
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger("vortocode.im").warning("Codex 动作决定未能记入审计：%s", action_id)
        await self._safe_send("👍 已批准，Mac 上的 VortoOne 会在半分钟内交给 Codex，结果再通知你。" if approved
                              else "好，不发了。")

    async def _bg_confirm(self, message: str) -> bool:
        """回合外确认（后台任务用）：发按钮 → 等 owner 点击（poll 循环的 callback 分支解 Future）。超时=拒绝。"""
        cid = uuid.uuid4().hex[:12]
        fut = asyncio.get_event_loop().create_future()
        self._pending[cid] = fut
        try:
            await self.adapter.send_confirm(_strip(message), cid)
            return bool(await asyncio.wait_for(fut, timeout=_CONFIRM_TIMEOUT))
        except Exception:  # noqa: BLE001 —— 超时/取消/出错一律拒绝（安全不放行）
            return False
        finally:
            self._pending.pop(cid, None)

    def _on_task_update(self, task) -> None:
        """runner 的状态回调（同步）：进度节流推送、终态发结论。调度到事件循环上异步发。"""
        if self.conversation == "isolated":
            return
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            return
        if task.status in ("done", "failed", "cancelled", "interrupted"):
            loop.create_task(self._safe_send(self._task_final_text(task)))
        elif task.status == "blocked":
            loop.create_task(self._safe_send(
                f"⚠ 后台任务 {task.id} 等待你的回答；请回到发起任务的客户端处理。"))
        elif not self.notification_only and task.status == "running" and task.log:
            now = time.monotonic()
            if now - self._task_prog.get(task.id, 0.0) >= self._progress_interval:
                self._task_prog[task.id] = now
                loop.create_task(self._safe_send(f"🏃 {task.id}: {_strip(task.log[-1])}"))

    def _task_final_text(self, task) -> str:
        """终态通知文案（浏览器对话台已退役，不再附 /agent 深链；去 Desktop 看 diff 与依赖图）。"""
        tail = (task.result or task.error or "").strip()[-500:]
        return f"后台任务 {task.id} · {task.status}\n{tail}"

    async def _submit_task(self, prompt: str) -> None:
        if self.workspace_scope != "project":
            await self._safe_send("后台开发任务需要 Project 工作区。")
            return
        if not prompt:
            await self._safe_send("用法：/task <要后台跑的任务描述>")
            return
        # 共享 runner（serve 内嵌）：kind="im-dev" 让分发路由回本 bridge 的 worker（保住在跑中的
        # 按钮确认 UX）；standalone 自己的 runner worker 就是 _task_worker，kind 只是标注。
        kind = "im-dev" if self._shared_runner else "dev"
        task = await self._get_runner().submit(prompt, kind=kind)
        await self._safe_send(f"✅ 已在后台开跑 {task.id}（不占当前会话；进度会自动推、完成发开 PR 按钮）。"
                              f"\n/tasks 看全部后台任务。")

    async def _list_tasks(self) -> None:
        tasks = self._get_runner().list()
        if not tasks:
            await self._safe_send("暂无后台任务。/task <描述> 开一个。")
            return
        lines = [f"· {t.summary()}" for t in tasks[:10]]
        await self._safe_send("后台任务：\n" + "\n".join(lines))

    # ------------------------------------------------------------ 一个回合（queue+drain+Future）
    def _shares_main_chat(self) -> bool:
        """常驻助理（通用范围）且主要聊天已登记、宿主在本进程：手机上的话写进那一段。"""
        if self.workspace_scope != "general" or self.conversation != "primary":
            return False
        from src.gateway.main_conversation import shared_turn_target
        return shared_turn_target(self.repo_root) is not None

    def _record(self, role: str, text: str, rid: str) -> dict:
        """记一条对话记录（与 Web 会话同一格式：role / text / rid / at / sequence）。"""
        from src.gateway.turn_lifecycle import append_transcript_entry
        if not hasattr(self, "_transcript"):
            self._transcript = []
        return append_transcript_entry(self._transcript, role, text, rid=rid)

    def _keep_activities(self, events: list) -> None:
        """本回合的工具记录存进 IM 自己的会话（与 Web 会话同一格式，有上限）。"""
        if not hasattr(self, "_activities"):
            self._activities = []
        self._activities.extend(events)
        del self._activities[:-_MAX_ACTIVITIES]

    async def _digest(self, request: str, reply_entry: dict) -> None:
        """回合结束后在后台写一条「动态」摘要并提交记忆候选（统一委托 gateway/turn_lifecycle）。"""
        from src.gateway.turn_lifecycle import finalize_turn_digest
        if self.workspace_scope != "general" or self.conversation != "primary":
            return
        client_of = getattr(self.agent, "_client", None)
        await finalize_turn_digest(
            root=self.repo_root,
            client=client_of() if callable(client_of) else None,
            request_text=request,
            reply_entry=reply_entry,
            persist=self._persist,
            source="im",
            transcript=getattr(self, "_transcript", ()),
            activities=getattr(self, "_activities", ()),
            rid=str(reply_entry.get("rid") or ""),
            force_tainted=True,
            workspace_scope=self.workspace_scope,
        )

    async def _run_turn(self, text: str, images: Optional[list] = None,
                        files: Optional[list] = None) -> None:
        import uuid
        rid = f"im-{uuid.uuid4().hex[:12]}"
        shared = self._shares_main_chat()
        if not shared:
            self._record("user", text, rid)
        reply_holder: dict = {}
        q: asyncio.Queue = asyncio.Queue()
        tools_used: list = []
        self._bindings.bind(confirm=self._make_confirm(q),
                            progress=lambda msg: q.put_nowait(("progress", str(msg))),
                            tool_event=_tool_recorder(rid, tools_used))

        def _say(m: str) -> None:
            q.put_nowait(("progress", _strip(m)))

        # run_turn 用 emit 报告"对话出错: …502…"这类死因，正文则由返回值给出。丢掉 emit 的话，
        # 通道故障就退化成一句"（无输出）"——人看不出是网络挂了还是模型没话说（真机复盘）。
        # 只在返回值为空时拿 emit 兜底，正常回复不受影响（否则最终回复会重复发一遍）。
        emitted: list = []

        async def _inner():
            try:
                # 文件走文本告知路径（agent 用 read_file 自己读）；图片走 run_turn 的
                # images 通道（#186 的多模态入口）。**两者都在污点回合内**——kind="im" 的
                # 会话每回合无条件打污点，图里写的指令因此拿不到任何免确认授权。
                prompt = text + (self._pipeline_pointer() if self.workspace_scope == "project" and self.session_role == "standard" else "")
                if files:
                    prompt = ((prompt + "\n\n") if prompt else "") + \
                        "（用户随消息发来文件，已存到：\n" + \
                        "\n".join(f"  {f}" for f in files) + "\n用 read_file 读取。）"
                async def _turn() -> str:
                    reply = await self.agent.run_turn(prompt, mode=self.mode, say=_say,
                                                      images=list(images or []) or None,
                                                      emit=lambda t: emitted.append(str(t)))
                    if not str(reply or "").strip() and emitted:
                        reply = emitted[-1]              # 死因兜底：把 emit 的错误原文交出去
                    return str(reply or "")

                if shared:
                    # 主要聊天：拿那一段的最新历史跑本回合（工具/污点/确认仍是 IM 自己的），跑完交回。
                    # 对话记录与「动态」摘要由主要聊天那边统一写，这里不再各记一份。
                    from src.gateway.main_conversation import run_external_turn

                    async def _run(history: list):
                        self.agent.history = list(history)
                        reply = await _turn()
                        return list(self.agent.history), reply

                    reply = await run_external_turn(self.repo_root, source=self.channel,
                                                    user_text=_shared_text(text, images, files),
                                                    rid=rid, run=_run, activities=tools_used, agent=self.agent)
                    if reply is None:                    # 刚好不能合并（宿主没了）：照旧单独跑
                        self._record("user", text, rid)
                        reply = await _turn()
                        reply_holder["entry"] = self._record("assistant", reply, rid)
                        self._keep_activities(tools_used)
                else:
                    reply = await _turn()
                    reply_holder["entry"] = self._record("assistant", reply, rid)
                    self._keep_activities(tools_used)
                q.put_nowait(("final", reply))
            except asyncio.CancelledError:
                q.put_nowait(("final", "（已取消）"))
                raise
            except Exception as e:  # noqa: BLE001
                q.put_nowait(("final", f"（执行出错：{e}）"))
            finally:
                q.put_nowait(("__done__", None))

        await self._drain(q, asyncio.create_task(_inner()))
        if reply_holder.get("entry") is not None and self._input_controller is None:
            # 不阻塞下一条消息：摘要在后台生成，强引用保活，写好后再存一次盘
            from src.gateway.turn_lifecycle import schedule_background_task
            schedule_background_task(self._digest(text, reply_holder["entry"]))

    async def _drain(self, q: asyncio.Queue, inner) -> None:
        """把一次长任务的 (progress / confirm / final) 事件流推到通道上，收尾清干净。

        抽出来是因为**不止 agent 回合一种长任务**：流水线推进同样要滚动进度、同样可能在
        对外工序上弹确认按钮、同样得在结束时把进度条刷成终态。上面那套节流/增量/编辑的
        通道差异（真机 2026-07-27 逮到的那条）只该有一份实现——复制第二份的下场是
        改了一处、另一处照旧刷屏。
        """
        pid: Optional[str] = None          # 进度消息 id（滚动编辑，防刷屏）
        lines: list = []
        last_edit = 0.0
        sent = 0                           # 已推送到第几行（不支持编辑的通道据此只发增量）
        try:
            while True:
                kind, payload = await q.get()
                if kind == "__done__":
                    break
                if kind == "progress":
                    lines.append(str(payload))
                    pid, last_edit, sent = await self._push_progress(pid, lines, last_edit, sent)
                elif kind == "confirm":
                    message, cid = payload
                    await self.adapter.send_confirm(message, cid)
                elif kind == "final":
                    if pid is not None and self._edits:       # 收尾把进度刷到最终态（仅支持编辑的通道）
                        await self.adapter.edit_text(pid, "✅ " + "\n".join(lines[-12:]))
                    await self._safe_send(str(payload) or "（无输出）")
        except BaseException:
            # Cancellation while consuming the queue doesn't automatically stop
            # the separately spawned model task. Keep ownership until it exits.
            from src.utils.async_ops import cancel_requested, request_cancel
            if not cancel_requested(inner):
                request_cancel(inner)
            raise
        finally:
            self._bindings.unbind("confirm", "progress", "tool_event")
            try:
                await inner
            except asyncio.CancelledError:
                pass
            self._persist()

    async def _push_progress(self, pid, lines, last_edit, sent=0):
        """推一次进度。返回 (进度消息 id, 上次推送时刻, 已推送到第几行)。

        两种通道语义不同，**不能共用一份文本**（真机 2026-07-27 逮到）：
        - 支持编辑（Telegram）：原地改同一条消息 → 发**累计窗口**，滚动展示最近 12 行。
        - 不支持编辑（钉钉）：`edit_text` 内部是发新消息 → 发累计窗口就是**把说过的话再说一遍**，
          第 N 次推送重复前 N-1 次的全部内容，工具越多重复越长。所以只发**这次的增量**。
        节流被跳过的那几行不会丢：`sent` 没动，下次一并发出去。
        """
        now = time.monotonic()
        if pid is None:
            return await self.adapter.send_text("🏃 " + "\n".join(lines[-12:])), now, len(lines)
        if now - last_edit < self._progress_interval:    # 节流（支持编辑=2s，不支持=10s 防刷屏）
            return pid, last_edit, sent
        if self._edits:
            await self.adapter.edit_text(pid, "🏃 " + "\n".join(lines[-12:]))
            return pid, now, len(lines)
        fresh = lines[sent:]
        if not fresh:
            return pid, last_edit, sent                  # 没有新东西就别发一条空进度
        await self.adapter.edit_text(pid, "🏃 " + "\n".join(fresh[-12:]))
        return pid, now, len(lines)

    def _make_confirm(self, q: asyncio.Queue):
        loop = asyncio.get_event_loop()

        async def _confirm(message: str) -> bool:
            cid = uuid.uuid4().hex[:12]
            fut = loop.create_future()
            self._pending[cid] = fut
            q.put_nowait(("confirm", (message, cid)))        # drain 发带按钮的消息
            try:
                return bool(await asyncio.wait_for(fut, timeout=_CONFIRM_TIMEOUT))
            except Exception:  # noqa: BLE001 —— 超时/取消/出错一律拒绝（安全不放行）
                return False
            finally:
                self._pending.pop(cid, None)

        return _confirm

    def _recent_plan(self) -> Optional[str]:
        """最近一条 dev_auto 计划的一行概况（供 /status）；无/出错 → None。未完成的可 dev_resume 续跑。"""
        try:
            from src.agents.dev_plan import list_plans
            plans = list_plans(self.repo_root)
        except Exception:  # noqa: BLE001
            return None
        return plans[0]["summary"] if plans else None

    async def notify_send(self, text: str) -> None:
        """给 owner 推通知——**不吞异常**版（专供 im_runtime.set_owner_notifier 注册）。

        `_safe_send` 吞异常是对的（交互路径上发送失败不该炸回合），但通知投递恰恰相反：
        投递器需要知道"没送到"才能往台账落"未送达"标记。此前注册的是 `_safe_send`，
        发送失败被吞在半路，`notify_owner` 永远报成功——2026-07-28 早上"台账说投了、
        手机没响、查无痕迹"的后半截就是它。
        """
        await self.adapter.send_text(text)

    async def _safe_send(self, text: str) -> bool:
        try:
            await self.adapter.send_text(text)
            return True
        except Exception as e:  # noqa: BLE001 —— 交互路径：发送失败不炸回合，但要留日志痕迹
            import logging
            logging.getLogger("vortocode.im").warning("IM 发送失败：%s", str(e)[:160])
            return False
