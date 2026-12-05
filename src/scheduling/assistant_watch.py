"""常驻助理的巡检与汇报：Desktop 关着也照常巡检，有事推到手机，早晚各报一次。

- 每分钟跑一轮登记的巡检（``PATROLS``：运维心跳、目标提醒、Codex、用量、日程与邮件等）。
  派活台账（任务单）已按 ADR-034 第 3 批删除，不再刷新、推送或催办任务单。
- 早报 / 晚报（默认 09:00、21:00，本机时区）：今天聊了几件事、哪些等你处理。
  模型整理台账素材，不可用时发数据版；投递失败复用已保存正文。
- 推送：本进程持有 IM 桥就直接发；否则交给 ``VORTOONE_OWNER_NOTIFY_URL`` 指向的同机服务。
  两者都没有就不启动——Desktop 本机的通用会话（IM 固定关、不配转发）不会冒出推送。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from src.scheduling.patrols import Patrol, PatrolContext, overview as patrol_overview, run_patrols
from src.utils.state_dir import state_dir

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 60
_REPORT_GRACE = timedelta(hours=2)          # 错过整点（重启、断网）两小时内补发，再晚就不补

# True = 发送或入补发队列已受理；不代表用户已读。
Notify = Callable[[str], Awaitable[bool]]


def notify_url() -> str:
    return os.getenv("VORTOONE_OWNER_NOTIFY_URL", "").strip().rstrip("/")


def watch_enabled() -> bool:
    """本进程自己持有 IM，或配了转发地址，才有地方汇报。Desktop 的本机 sidecar 两者都固定关掉。"""
    return bool(notify_url() or os.getenv("VORTOONE_IM", "").strip())


def report_times() -> List[str]:
    raw = os.getenv("VORTOONE_ASSISTANT_REPORT_TIMES", "09:00,21:00")
    times = []
    for part in raw.split(","):
        part = part.strip()
        try:
            datetime.strptime(part, "%H:%M")
        except ValueError:
            continue
        times.append(part)
    return times


def owner_reporter(root: str) -> Notify:
    """汇报给主人：记通知台账，本进程有 IM 桥就直接推，没有就交给同机持有 IM 的服务。"""
    from src.scheduling.notices import make_notifier

    deliver = make_notifier(root, source="assistant")

    async def report(text: str, confirm_id: str = "", timed: bool = False) -> bool:
        try:
            return bool(await deliver(text, confirm_id=confirm_id, timed=timed))
        except Exception as error:  # noqa: BLE001 —— 推送是旁路
            logger.warning("助理汇报失败：%s", type(error).__name__)
            return False
    report.accepts_confirm = True  # type: ignore[attr-defined]  # 通知可带「批准 / 拒绝」按钮（如 Codex 动作）
    report.accepts_timed = True  # type: ignore[attr-defined]    # 主人定时的提醒不受安静时段影响
    return report


def _state_path(root: str) -> Path:
    return state_dir(root) / "dispatches" / "watch.json"


def _load_state(root: str) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(_state_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save_state(root: str, state: Dict[str, Any]) -> None:
    from src.utils.state_dir import ensure_state_gitignore

    ensure_state_gitignore(root)
    path = _state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # 早晚报草稿可能含私人摘要；临时文件和最终文件均仅当前用户可读写。
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix="watch-", suffix=".tmp", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(state, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


_SENTENCE_ENDS = "。！？；\n"


def _clip_head(text: str, limit: int) -> str:
    """从头截到 limit 以内，尽量停在句末，不切半句；截了就补「…」。"""
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = max(head.rfind(ch) for ch in _SENTENCE_ENDS)
    return (head[:cut + 1] if cut >= limit // 3 else head).rstrip() + "…"


def report_material(root: str, now: datetime):
    """今天的对话、等你处理的事（attention_items，按紧急程度排好）。"""
    from src.gateway.turn_digest import recent_turns

    today = now.date()

    def local_day(value: str) -> Optional[Any]:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(now.tzinfo).date()
        except (TypeError, ValueError):
            return None

    turns = [turn for turn in recent_turns(root, 200) if local_day(turn.get("at", "")) == today]
    # 「等你处理」用全入口共用的那一份（决策队列）
    from src.workflow.tasks.attention import attention_items
    waiting = attention_items(root)
    return turns, waiting


_CODEX_ACTION_ID = re.compile(r"(?<![0-9A-Za-z-])cdx-[0-9a-f]{6,}(?![0-9a-f])")   # 紧贴汉字时 \b 不算边界


def _codex_now_status(root: str) -> Callable[[str], str]:
    """对话结局是当时写的（「拟好了，待批准」），到晚报时早就发出或过时了。
    真机 2026-10-29 晚报：把白天三条「待批准」当成现在还在等，其实都已发出。
    这里按编号补上现在的状态；编号随后被 _scrub_ids 去掉，留下的是状态。"""
    from src.scheduling.codex_watch import ACTION_STATUS_TEXT, load_actions
    status = {str(item.get("id")): str(item.get("status") or "") for item in load_actions(root)}

    def describe(text: str) -> str:
        found = [ACTION_STATUS_TEXT.get(status[action_id], status[action_id])
                 for action_id in dict.fromkeys(_CODEX_ACTION_ID.findall(text)) if action_id in status]
        return f"（现在：{'；'.join(found)}）" if found else ""
    return describe


def build_report(root: str, now: datetime, label: str) -> str:
    """早报 / 晚报正文：今天的对话、等你处理的。"""
    turns, waiting = report_material(root, now)
    lines = [f"🗒 {label}（{now:%m月%d日 %H:%M}）"]
    if turns:
        lines.append(f"今天聊了 {len(turns)} 件事。")
    now_status = _codex_now_status(root)
    for turn in turns[:5]:
        title, outcome = turn.get("title"), str(turn.get("outcome") or "—")
        lines.append(f"· {title}：{outcome}{now_status(f'{title} {outcome}')}")
    lines.append("")
    lines.append(f"等你处理：{len(waiting)} 件。" if waiting else "没有等你处理的事。")
    for item in waiting[:5]:
        lines.append(f"· {item.get('title')}")
    return "\n".join(lines)


def quiet_report(root: str, now: datetime, label: str) -> Optional[str]:
    """今天什么都没发生时的报告：早报一行（顺带说明助理还在），晚报不发（空串）。有事返回 None。"""
    turns, waiting = report_material(root, now)
    if turns or waiting:
        return None
    return f"🗒 {label}：今天没有需要你处理的事。" if label == "早报" else ""


_REPORT_SYSTEM = (
    "你是用户的私人助理「{name}」。{soul}下面是今天的工作素材（对话摘要、等用户处理的事）。"
    "写一份给用户手机上扫一眼的{label}：第一句先说要用户处理的事（没有就说没有），再用一两句讲今天做成了什么、"
    "还在进行什么。最多 5 行，每行不超过 40 个字；素材里没有的类别直接不提，不写「暂无」；"
    "不用标题、表情符号和加粗。口语、具体；只依据素材，不要编造素材里没有的结果。"
    "同一件事在素材里可能出现好几次（聊过、等你处理），只说一次；不写内部编号。"
    "对话结局是当时写的，后来可能变了：括号里「现在：」和「等你处理」才是现在的状态，以它们为准。"
    "直接对用户说事，不要提「素材」这个词，也不要写「没有别的可说」这类话（没有就不写）。"
)


def _drop_meta_lines(text: str) -> str:
    """模型偶尔把内部用词说出来（真机 2026-10-22 早报：「素材里没有别的进展可说」）：这种行整行去掉。"""
    return "\n".join(line for line in text.splitlines() if "素材" not in line).strip()

# 任务单 / 后台任务 / 目标的内部编号：对手机上的人没有意义，写进早晚报只是噪音（真机 2026-10-20 晚报）
_INTERNAL_ID = re.compile(r"[ \t]*[（(]?\b(?:dsp|bg-task|task|personal|cdx|dpr|dgl|run|plan)-[0-9a-f]{6,}\b[）)]?")


def _scrub_ids(text: str) -> str:
    return re.sub(r"[ \t]{2,}", " ", _INTERNAL_ID.sub("", text))


NEWS_ENV = "VORTOONE_ASSISTANT_NEWS_ROOT"      # 有 signals 采集产出的项目目录；不设 = 早报不带新闻
_NEWS_MAX_AGE = timedelta(hours=24)
_NEWS_LIMIT = 6


def news_section(now: datetime) -> str:
    """早报末尾的新闻：最新一份 signals（24 小时内），确定性渲染、零模型调用。没有或过期就不带。"""
    root = os.getenv(NEWS_ENV, "").strip()
    if not root:
        return ""
    try:
        from src.workflow.pipeline.collect_cli import render_digest
        from src.workflow.pipeline.products import ProductStore

        product = ProductStore(root).latest("signals")
        if product is None:
            return ""
        created = datetime.fromisoformat(str(product.created).replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.astimezone()
        if now - created > _NEWS_MAX_AGE:
            return ""
        return render_digest(product, limit=_NEWS_LIMIT)
    except Exception as error:  # noqa: BLE001 —— 新闻是附带的，读不到不影响早报
        logger.warning("早报新闻读取失败：%s", type(error).__name__)
        return ""


def owner_changes_today(root: str, now: datetime) -> str:
    """晚报的「今天我替你做了什么」：助理按 OWN_DATA 免确认做的改动（ADR-011）。

    免确认的前提就是事后看得见、撤得掉，所以每一条都列出来，已撤销的照实标出。确定性文字，不进模型上下文。"""
    from src.agents import undo_log
    moment = now if now.tzinfo else now.astimezone()
    start = moment.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    try:
        ops = undo_log.recent(root, limit=30, since=start)
    except OSError:
        return "🧾 今天替你做的改动暂时读不到，请在 Desktop 目标页核对。"
    if not ops:
        return ""
    marks = {"undone": "（已撤销）", "failed": "（撤销没成功，请核对）", "undoing": "（正在撤销）"}
    lines = [f"· {op['summary']}{marks.get(op.get('status'), '')}" for op in ops]
    return "🧾 今天我替你做了什么（Desktop 目标页可逐条撤销）：\n" + "\n".join(lines)


async def compose_report(root: str, now: datetime, label: str, *, llm: Any = None) -> str:
    """早报 / 晚报正文；早报末尾附上运维摘要（有运维心跳时）和新闻。

    新闻标题是外部内容：只原样附在模型写完的正文后面，**不进模型上下文**，免得被当成指令。
    """
    body = await _compose_body(root, now, label, llm=llm)
    if label == "晚报":
        # 今天 Codex 各会话做成了什么（确定性数字和 Codex 自己的话，不进模型上下文）；
        # 别的都没发生、但 Codex 干了一天活的日子，晚报也发这一段
        from src.scheduling.codex_watch import day_summary
        codex_day = day_summary(root, now)
        if codex_day:
            body = f"{body or '🗒 晚报'}\n\n{codex_day}"
        changes = owner_changes_today(root, now)
        if changes:
            body = f"{body or '🗒 晚报'}\n\n{changes}"
    if not body or label != "早报":
        return body
    from src.scheduling.ops_heartbeats import brief_line
    # 运维摘要只在配了运维心跳的常驻机器上有（没有报到记录就是空串）；同样不进模型上下文
    from src.scheduling.codex_watch import brief as codex_brief
    # 插件的今日段落（如日历）：外部内容，同样只附在正文后面
    from src.plugins import morning_briefs
    calendar = await morning_briefs(now)
    # 昨天的模型用量（只在早报带一行；数字来自本机台账，不进模型上下文）
    from src.llm.usage_ledger import summary_line
    usage = summary_line(now) if label == "早报" else ""
    extras = [part for part in (*calendar, codex_brief(root, now), brief_line(root, now), usage, news_section(now))
              if part]
    return "\n\n".join([body, *extras])


async def _compose_body(root: str, now: datetime, label: str, *, llm: Any = None) -> str:
    """早报 / 晚报：数据由台账给，话由模型说（像助理在汇报，而不是一张统计表）。模型不可用就发数据版。

    什么都没发生的日子不调模型：早报一行，晚报不发（返回空串，调用方当作已发）。
    """
    quiet = quiet_report(root, now, label)
    if quiet is not None:
        return quiet
    facts = _scrub_ids(build_report(root, now, label))
    try:
        from src.memory.assistant_profile import load_profile

        profile = load_profile(root)
        if llm is None:
            from src.llm.client import LLMClient
            llm = LLMClient()
        system = _REPORT_SYSTEM.format(name=profile["name"], label=label,
                                       soul=f"你的说话方式：{profile['soul']}。" if profile["soul"] else "")
        from src.llm.usage_ledger import usage_source
        with usage_source("早晚报"):
            response = await asyncio.wait_for(
                llm.chat([{"role": "system", "content": system}, {"role": "user", "content": facts}],
                         temperature=0.4, max_tokens=1500), 90)
        text = _drop_meta_lines(str((response or {}).get("content") or ""))
    except Exception as error:  # noqa: BLE001 —— 写不出来就发数据版，汇报不能断
        logger.warning("早晚报改写失败，发数据版：%s", error)
        return facts
    return f"🗒 {label}\n{_scrub_ids(text)}" if text else facts


async def _notify_accepted(notify: Notify, text: str, confirm_id: str = "") -> bool:
    try:
        if confirm_id and getattr(notify, "accepts_confirm", False):
            accepted = bool(await notify(text, confirm_id=confirm_id))  # type: ignore[call-arg]
        else:
            accepted = bool(await notify(text))
    except Exception as error:  # noqa: BLE001 —— 一条失败不能挡住其它任务；取消继续向外传播
        logger.warning("助理通知未受理：%s", type(error).__name__)
        return False
    if not accepted:
        logger.warning("助理通知未受理，留待下轮巡检")
    return accepted


_REMINDED_KEEP = timedelta(days=2)
_UNTIMED_PER_ROUND = 3


async def _usage_runaway(now: datetime, state: Dict[str, Any], notify: Notify) -> None:
    """模型用量当天暴涨（后台任务可能在反复调用）：一天只提醒一次；没推出去下一轮再试。"""
    from src.llm.usage_ledger import runaway
    day = now.date().isoformat()
    if state.get("usage_alerted") == day:
        return
    try:
        text = runaway(now)
    except Exception as error:  # noqa: BLE001 —— 台账读不了不挡巡检
        logger.warning("用量检查失败：%s", type(error).__name__)
        return
    if text and await _notify_accepted(notify, text):
        state["usage_alerted"] = day


async def _plugin_reminders(now: datetime, state: Dict[str, Any], notify: Notify) -> None:
    """插件的提醒（日程快开始了、新邮件）：同一件只推一次；日程是主人自己定的时间，不受安静时段影响。"""
    from src.plugins import due_reminders
    reminded: Dict[str, str] = {}
    for key, value in (state.get("reminded") or {}).items():
        when = _when(value)
        if when is not None and now - when < _REMINDED_KEEP:
            reminded[key] = value
    state["reminded"] = reminded
    untimed = 0
    for key, text, timed in await due_reminders(now):
        if key in reminded:
            continue
        if not timed:                    # 新邮件这类：一轮最多推几条，多出来的下一轮再推
            if untimed >= _UNTIMED_PER_ROUND:
                continue
            untimed += 1
        try:
            if timed and getattr(notify, "accepts_timed", False):
                accepted = bool(await notify(text, timed=True))  # type: ignore[call-arg]
            else:
                accepted = bool(await notify(text))
        except Exception as error:  # noqa: BLE001
            logger.warning("插件提醒未受理：%s", type(error).__name__)
            continue
        if accepted:
            reminded[key] = now.isoformat()


# —— 巡检登记表：每一项各自计时、各自失败；新提醒在这里登记一项即可（见 patrols.py） ——

async def _patrol_ops(ctx: PatrolContext) -> None:
    """家里其它机器的定时活（备份同步、恢复演练）该报没报：每次断档推一次。"""
    from src.scheduling.ops_heartbeats import overdue
    for message in overdue(ctx.root, ctx.now):
        await _notify_accepted(ctx.notify, message)


async def _patrol_goals(ctx: PatrolContext) -> None:
    from src.workflow.workbench.goal_followup import poll_goal_followups
    await poll_goal_followups(ctx.root, ctx.now, notify=ctx.notify)


async def _patrol_codex(ctx: PatrolContext) -> None:
    """定时监管 Mac 上的 Codex：卡住 / 连续失败 / 做完后判断下一步 / 定时进度（节奏由它自己的配置管）。"""
    from src.scheduling.codex_supervisor import supervise_once
    await supervise_once(ctx.root, ctx.now, notify=ctx.notify)


async def _patrol_usage(ctx: PatrolContext) -> None:
    await _usage_runaway(ctx.now, ctx.state, ctx.notify)


async def _patrol_plugins(ctx: PatrolContext) -> None:
    await _plugin_reminders(ctx.now, ctx.state, ctx.notify)


async def _patrol_phone_keys(ctx: PatrolContext) -> None:
    """手机写入钥匙：有新手机申请、或有手机刚获得写入权限，各告诉你一次（不是你操作的就去 Desktop 处理）。"""
    from src.gateway.mobile_devices import MobileDevices
    requests = await asyncio.to_thread(MobileDevices(ctx.root).key_requests)
    told: Dict[str, List[str]] = ctx.state.setdefault("phone_keys", {"pending": [], "trusted": []})
    for item in requests["pending"]:
        if item["device_id"] in told["pending"]:
            continue
        text = (f"📱 有一台手机申请手机写入权限（核对码 {item['code']}）。是你本人在登录，就在 Desktop 的「设置 › 通知 › 手机」里"
                "对一下核对码再批准；不是你，请拒绝，并尽快修改 VortoOne 账号密码。")
        if await _notify_accepted(ctx.notify, text):
            told["pending"] = (told["pending"] + [item["device_id"]])[-50:]
    for entry in requests["trusted"]:
        if entry["code"] in told["trusted"]:
            continue
        text = (f"📱 一台手机已获得手机写入权限（核对码 {entry['code']}）：可以在手机上批准、随手记和撤销。"
                "不是你操作的，请在 Desktop 的「设置 › 通知 › 手机」里移除它。")
        if await _notify_accepted(ctx.notify, text):
            told["trusted"] = (told["trusted"] + [entry["code"]])[-50:]


def _has_ops(root: str) -> bool:
    from src.scheduling.ops_heartbeats import sources
    return bool(sources(root))


def _has_codex(root: str) -> bool:
    from src.scheduling.codex_watch import load_state
    return bool(load_state(root).get("received_at"))


def _codex_schedule(root: str) -> str:
    from src.scheduling.codex_supervisor import load_config
    return f"每 {load_config(root)['interval_minutes']} 分钟"


def _has_reminder_plugins(_root: str) -> bool:
    from src.plugins import enabled_plugins
    return any(plugin.reminders is not None for plugin in enabled_plugins())


async def _patrol_member_briefs(ctx: PatrolContext) -> None:
    from src.scheduling.member_briefs import patrol
    await patrol(ctx)


async def _patrol_member_push(ctx: PatrolContext) -> None:
    from src.scheduling.member_push import patrol
    await patrol(ctx)


PATROLS: List[Patrol] = [
    Patrol("ops", "运维心跳", "家里其它机器的定时活（备份、恢复演练）报失败或该报没报时推一条",
           _patrol_ops, visible=_has_ops),
    Patrol("goals", "个人目标提醒", "到点推你批准过的目标提醒", _patrol_goals, visible=lambda _root: False),
    Patrol("codex", "监管 Codex", "看着 Mac 上的 Codex：卡住、出错、要你定方向时找你，定时汇报进度",
           _patrol_codex, visible=_has_codex, schedule=_codex_schedule, timeout_seconds=120),
    Patrol("usage", "模型用量报警", "当天用量超过 200 万 token 且是前 7 天日均的 3 倍时提醒一次", _patrol_usage),
    Patrol("phone_keys", "手机写入权限", "有手机申请或获得写入权限时告诉你", _patrol_phone_keys,
           visible=lambda _root: False),
    Patrol("plugins", "日程与新邮件提醒", "日程开始前、刚收到的私人邮件，推到手机",
           _patrol_plugins, visible=_has_reminder_plugins, timeout_seconds=60),
    Patrol("member_briefs", "成员的早晚报", "和你的早晚报同一时间，给每个成员整理一份放进他自己的收件箱（不推手机）",
           _patrol_member_briefs, visible=lambda _root: False, timeout_seconds=600),
    Patrol("member_push", "成员的手机推送", "成员登记了手机时，把他收件箱里新的几条按他自己的设置推到他的手机",
           _patrol_member_push, visible=lambda _root: False, timeout_seconds=60),
]


async def watch_once(root: str, now: datetime, *, notify: Notify, times: Optional[List[str]] = None,
                     writer=None) -> None:
    """巡检一轮：先跑登记的各项巡检，再到点发报告。"""
    state = _load_state(root) or {"reports": []}
    for retired in ("seen", "nudged"):          # 派活台账删掉前留下的任务单进度（ADR-034 第 3 批）
        state.pop(retired, None)
    await run_patrols(PATROLS, PatrolContext(root=root, now=now, notify=notify, state=state))
    _save_state(root, state)
    sent: List[str] = state.setdefault("reports", [])
    due_reports = {}
    for hhmm in times if times is not None else report_times():
        hour, minute = map(int, hhmm.split(":"))
        due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        key = f"{due:%Y-%m-%d} {hhmm}"
        if due <= now < due + _REPORT_GRACE and key not in sent:
            due_reports[key] = "早报" if hour < 12 else "晚报"
    # 只缓存当前补发窗口内的正文，重试不再次付费生成；过期/取消配置后删除。
    drafts: Dict[str, str] = {key: text for key, text in state.get("report_drafts", {}).items()
                              if key in due_reports and isinstance(text, str)}
    state["report_drafts"] = drafts
    _save_state(root, state)
    for key, label in due_reports.items():
        if key not in drafts:
            try:
                drafts[key] = await (writer or compose_report)(root, now, label)
            except Exception as error:  # noqa: BLE001 —— 一份报告失败不挡住其它时间槽
                logger.warning("助理报告生成失败：%s", type(error).__name__)
                continue
            _save_state(root, state)
        text = drafts[key]
        if not text or await _notify_accepted(notify, text):   # 空串：今天不必报
            sent.append(key)
            del drafts[key]
            state["reports"] = sent[-20:]
            _save_state(root, state)
    state["reports"] = sent[-20:]
    _save_state(root, state)


def _when(value: Any) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.astimezone()


async def watch_loop(root: str, stop: asyncio.Event, *, notify: Optional[Notify] = None,
                     interval: float = INTERVAL_SECONDS) -> None:
    notify = notify or owner_reporter(root)
    while not stop.is_set():
        try:
            await watch_once(root, datetime.now().astimezone(), notify=notify)
        except Exception as error:  # noqa: BLE001 —— 巡检失败不拖垮服务，下一轮再来
            logger.warning("助理巡检失败：%s", error)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


def schedule_overview(root: str) -> List[Dict[str, Any]]:
    """右侧「定时」页：助理名下按时间自己会做的事。只读配置，不触发任何作业。"""
    items: List[Dict[str, Any]] = []
    if watch_enabled():
        for hhmm in report_times():
            label = "早报" if int(hhmm.split(":")[0]) < 12 else "晚报"
            items.append({"id": f"report-{hhmm}", "kind": "report", "title": label,
                          "schedule": f"每天 {hhmm}", "detail": "今天聊过的事、等你处理的", "enabled": True})
        items.append({"id": "follow-up", "kind": "watch", "title": "跟进派出去的活",
                      "schedule": f"每 {INTERVAL_SECONDS // 60} 分钟", "detail": "状态有变化就推到手机", "enabled": True})
        items += patrol_overview(PATROLS, root)
        for item in items:
            if item["id"] == "patrol-codex":       # 监管 Codex 的说明按它当前的配置写
                from src.scheduling.codex_supervisor import describe_config, load_config
                item["detail"] = describe_config(load_config(root))
    try:
        from src.gateway.workspace_scope import GENERAL, current_workspace_scope
        from src.workflow.workbench.personal_goals import PersonalGoals
        configured = current_workspace_scope() == GENERAL and watch_enabled()
        for goal in PersonalGoals(root).list():
            reminder = goal["follow_up"]
            if reminder.get("status") == "scheduled":
                items.append({"id": goal["id"], "kind": "goal", "title": f"目标提醒：{goal['objective'][:100]}",
                              "schedule": f"一次 · {reminder['due_at']}", "enabled": True,
                              "detail": "已批准的目标提醒；在目标卡中核对正文、暂停和通知结果。",
                              "scheduler_enabled": configured,
                              "next": reminder.get("next_attempt_at") or reminder["due_at"]})
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("个人目标提醒概览暂不可用")
    if os.getenv("VORTOONE_HEARTBEAT", "").strip().lower() in ("1", "true", "yes", "on"):
        every = (os.getenv("VORTOONE_HEARTBEAT_EVERY", "30m") or "30m").strip()
        items.append({"id": "heartbeat", "kind": "heartbeat", "title": "Heartbeat",
                      "schedule": f"每 {every}", "detail": "按 HEARTBEAT.md 检查单巡视，有情况才告诉你", "enabled": True})
    try:
        from src.scheduling.cron import CronState, next_due
        from src.scheduling.schedule_cards import config_snapshot

        now = datetime.now()
        state = CronState(root)
        jobs, revision = config_snapshot(root)
        scheduler_enabled = os.getenv("VORTOONE_CRON", "").strip().lower() in ("1", "true", "yes", "on")
        for job in jobs:
            from src.workflow.staff.routine_migration import legacy_owner
            if legacy_owner(root, job.name):
                continue
            last = state.last_run(job.name)
            due = next_due(job.schedule, last, now) if job.enabled else None
            items.append({"id": f"cron-{job.name}", "kind": "cron", "title": job.name,
                          "schedule": job.schedule.raw, "detail": (job.prompt or job.command or "")[:200],
                          "enabled": bool(job.enabled), "revision": revision,
                          "scheduler_enabled": scheduler_enabled, "failures": state.failures(job.name),
                          "next": due.isoformat(timespec="minutes") if due else None,
                          "last": last.isoformat(timespec="minutes") if last else None})
    except Exception:  # noqa: BLE001 —— 作业表坏了不影响其余几项
        pass
    try:
        from src.workflow.staff.routines import Routines
        from src.scheduling.routine_schedule import RoutineSchedule
        from src.workflow.tasks.tasks import TaskLedger
        now = datetime.now().astimezone()
        scheduler_enabled = os.getenv('VORTOONE_CRON', '').lower() in {'1', 'true', 'yes', 'on'}
        for item in Routines(root).list():
            if item['retired']:
                continue
            following = RoutineSchedule(item['schedule'], item['timezone']).next(now, item['state']['cursor'])
            previous = TaskLedger(root).load(item['state']['last_task']) if item['state'].get('last_task') else None
            items.append({'id': item['id'], 'kind': 'cron', 'title': item['name'],
                'routine_id': item['id'], 'routine_revision': item['revision'], 'revision': str(item['revision']),
                'schedule': item['schedule'] + ' · ' + item['timezone'], 'enabled': item['enabled'],
                'detail': '例行工作 · ' + item['binding']['member']['name'] + (' · ' + item['state']['error'] if item['state'].get('error') else ''),
                'scheduler_enabled': scheduler_enabled, 'next': following.isoformat() if following and item['enabled'] and not item['state'].get('error') else None,
                'last': previous.created if previous else None})
    except (ValueError, OSError, KeyError):
        logger.warning('例行工作概览暂不可核对')
    return items


def build_status_tools(root: str) -> list:
    """不联网的定时事项可用的只读状态工具：今天的动态、定时作业列表。

    全部只读、只读本机台账，没有任何出站通道——
    与「不联网的作业可以带关于你与记忆」同一条边界。联网作业不给。"""
    from src.agents.tool import Tool
    from src.gateway.turn_digest import recent_turns

    async def _today(_args: dict) -> str:
        now = datetime.now().astimezone()
        rows = []
        for turn in recent_turns(root, 100):
            try:
                at = datetime.fromisoformat(str(turn.get("at")).replace("Z", "+00:00")).astimezone(now.tzinfo)
            except (TypeError, ValueError):
                continue
            if at.date() == now.date():
                rows.append(f"- {at:%H:%M} {turn.get('title')}：{turn.get('outcome') or '—'}")
        return "今天聊过的事：\n" + "\n".join(rows) if rows else "今天还没有聊过什么。"

    async def _cron(_args: dict) -> str:
        items = schedule_overview(root)
        if not items:
            return "没有定时事项。"
        return "\n".join(f"- {item['title']}：{item['schedule']}{'' if item['enabled'] else '（已停用）'}"
                         + (("；未配置助理通知，提醒不会自动触发" if item.get("kind") == "goal" else "；调度总开关未开启，不会自动执行")
                            if item.get("scheduler_enabled") is False else "")
                         + (f"，上次定时执行 {item['last']}" if item.get("last") else "") for item in items)

    async def _history(args: dict) -> str:
        from src.scheduling.cron import load_jobs
        from src.scheduling.schedule_cards import recent_runs

        name = str(args.get("name") or "").strip()
        if name not in {job.name for job in load_jobs(root)}:
            return "没有这个定时作业；先用 schedule_list 查看名称。"
        rows = recent_runs(root, name)
        if not rows:
            return f"{name}：没有找到保留的执行记录，不能据此判断从未执行。"
        return json.dumps({"job": name, "retained_only": True, "runs": rows}, ensure_ascii=False)

    async def _notices(args: dict) -> str:
        from src.scheduling.notices import load_notices
        try:
            limit = max(1, min(20, int(args.get("limit") or 8)))
        except (TypeError, ValueError):
            limit = 8
        rows = []
        for notice in load_notices(root, limit):
            try:
                at = datetime.fromisoformat(str(notice.get("ts"))).astimezone()
                when = f"{at:%m-%d %H:%M}"
            except (TypeError, ValueError):
                when = "?"
            rows.append(f"[{when}]\n{str(notice.get('text') or '')[:800]}")
        return "最近推给用户的通知（新的在前）：\n\n" + "\n\n".join(rows) if rows else "最近没有推过通知。"

    tools = [Tool("recent_notices",
                  "你最近主动推给用户手机的通知（Codex 巡视汇报、提醒、早晚报），新的在前。"
                  "用户的话像是在回复一条通知（「就按这个做」「让它补测试」「第二个怎么回事」）时先查它，弄清在回哪条。",
                  {"limit": "条数，可选，默认 8，最多 20"}, _notices, untrusted_source=True, operation_kind='read'),
             Tool("today_activity", "今天和用户聊过的事（每件一行：时间、标题、结果）。", {}, _today, untrusted_source=True, operation_kind='read'),
             Tool("schedule_list", "列出定时事项（早晚报、跟进、你交代的作业）与上次运行时间。", {}, _cron, untrusted_source=True, operation_kind='read'),
             Tool("schedule_history", "读取指定定时作业最近保留的执行记录、成功/失败及错误；空记录不代表从未执行。",
                  {"name": "定时作业的精确名称"}, _history, untrusted_source=True, operation_kind='read')]
    return tools
