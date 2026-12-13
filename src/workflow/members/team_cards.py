"""分工表（ADR-038 第 1 步）：每个成员一张角色卡，每个频道一张频道卡。

- 角色卡写「负责什么、做完交给谁、请谁拍板」，人和 agent 都有；频道卡写这个频道侧重什么、允许做什么、谁牵头。
- 交接是双向的：卡上只写「交给谁」，反方向（谁会交给你、谁可能退回给你）由这里推出来告诉 agent。
- 领导分两层：频道卡里的牵头人，和团队页已有的汇报线。没写「请谁拍板」时依次找牵头人、汇报上级、所有者。
- 只有所有者写，全家都能读。agent 在频道里办事时会读到这份分工表（所有者写的，不算外部内容）。
- 这里**不是权限**：能做什么仍以岗位授权、身份组和确认门为准。agent 之间「可以找谁」按「交给谁」的两个方向和频道牵头人放行（``src/web/app_agent_calls.py``）。
- 内置三个角色：产品（含设计）、开发、测试；所有者是人的固定角色。新建 agent 时选了「产品 / 开发 / 测试」
  这三个现成角色的，没写卡也按内置角色给出默认的卡。
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Mapping, Optional

from src.utils.state_dir import state_dir

_FILE = "team_cards.json"
_LOCK = threading.RLock()
_SUBJECT = re.compile(r"^(person|agent|channel):[A-Za-z0-9_.:@-]{1,128}$")
_MEMBER = re.compile(r"^(person|agent):[A-Za-z0-9_.:@-]{1,128}$")
_TAG = re.compile(r"</?\s*vortocode_[a-z_]*\s*>", re.IGNORECASE)
MAX_DUTIES = 400
MAX_DECISIONS = 200
MAX_TITLE = 40
MAX_HANDOFF = 4

# 内置角色：id → 名字、默认职责、默认交付对象、默认拍板人。「owner」只给人，表示所有者。
BUILTIN_ROLES: Dict[str, Dict[str, Any]] = {
    "product": {
        "title": "产品",
        "duties": "想清楚做什么、为什么做；把选定的方案写成规格书：目标、用户场景、验收标准、不做什么、待定问题。",
        "handoff": ["owner", "dev"],
        "decisions": "方向和范围找所有者；规格书由所有者批准后才交给开发。",
    },
    "dev": {
        "title": "开发",
        "duties": "按规格书在一次性项目副本里改代码，跑项目测试；交付分支和测试结果。",
        "handoff": ["qa"],
        "decisions": "规格不清楚时退回产品；推送和合并由所有者决定。",
    },
    "qa": {
        "title": "测试",
        "duties": "按规格书里的验收标准逐条检查交付，兼做代码审查；不自己另定标准。最好和开发不是同一家模型。",
        "handoff": ["owner"],
        "decisions": "不通过退回开发；通过后请所有者验收和合并。",
    },
    "reviewer": {
        "title": "评审",
        "duties": "研讨里当红队：逐条挑方案的问题，每条写明针对哪份方案、哪一处，给出理由或证据；不写自己的方案。",
        "handoff": ["owner"],
        "decisions": "问题由汇总人写进决策备忘，由拍板人决定。",
    },
    "owner": {
        "title": "所有者",
        "duties": "定方向、批准规格书、验收交付、决定推送和合并。",
        "handoff": [],
        "decisions": "",
    },
}
# 新建 agent 时选的现成角色 → 内置角色
SETUP_ROLE_MAP = {"pm": "product", "dev": "dev", "qa": "qa"}
_ROLE_IDS = frozenset(BUILTIN_ROLES) | {"custom"}


def _clean(value: Any, label: str, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是文字")
    text = _TAG.sub("", value).strip()
    if len(text) > limit:
        raise ValueError(f"{label}最多 {limit} 个字")
    return text


def check_subject(subject: Any) -> str:
    if not isinstance(subject, str) or not _SUBJECT.fullmatch(subject):
        raise ValueError("分工表的对象不认识")
    return subject


def check_subject_id(ident: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_.:@-]{1,128}", ident))


def check_card(subject: str, value: Any) -> Dict[str, Any]:
    """界面送来的卡 → 存下的卡；不认识的字段或取值报错，不悄悄丢掉。"""
    kind = check_subject(subject).split(":", 1)[0]
    if not isinstance(value, Mapping):
        raise ValueError("卡片格式不对")
    if kind == "channel":
        if set(value) - {"focus", "allowed", "lead", "handoffTo"}:
            raise ValueError("频道卡只有侧重、允许做什么、牵头人、交接到四项")
        lead = value.get("lead") or ""
        if lead and (not isinstance(lead, str) or not _MEMBER.fullmatch(lead)):
            raise ValueError("牵头人只能是家里的一个人或一个 agent")
        handoff_to = value.get("handoffTo") or ""
        if handoff_to and (not isinstance(handoff_to, str) or not check_subject_id(handoff_to)):
            raise ValueError("交接到只能是家里的一个频道")
        if handoff_to and handoff_to == str(subject).partition(":")[2]:
            raise ValueError("不能交接到自己这个频道")
        card = {"focus": _clean(value.get("focus"), "侧重", MAX_DUTIES),
                "allowed": _clean(value.get("allowed"), "允许做什么", MAX_DECISIONS),
                "lead": lead, "handoffTo": handoff_to}
        if not any(card.values()):
            raise ValueError("频道卡至少写一项")
        return card
    if set(value) - {"role", "title", "duties", "handoff", "decisions", "crossVendor"}:
        raise ValueError("角色卡只有角色、名称、职责、交给谁、请谁拍板、换一家六项")
    cross_vendor = value.get("crossVendor", False)
    if not isinstance(cross_vendor, bool):
        raise ValueError("换一家只能是开或关")
    role = value.get("role") or "custom"
    if role not in _ROLE_IDS:
        raise ValueError("角色不认识")
    if role == "owner" and kind != "person":
        raise ValueError("所有者只能是人")
    handoff = value.get("handoff") or []
    if not isinstance(handoff, list) or len(handoff) > MAX_HANDOFF or any(
            item not in BUILTIN_ROLES for item in handoff) or len(set(handoff)) != len(handoff):
        raise ValueError(f"交给谁最多 {MAX_HANDOFF} 个，只能选内置角色")
    card = {
        "role": role,
        "title": _clean(value.get("title"), "名称", MAX_TITLE),
        "duties": _clean(value.get("duties"), "职责", MAX_DUTIES),
        "handoff": list(handoff),
        "decisions": _clean(value.get("decisions"), "请谁拍板", MAX_DECISIONS),
        # 换一家（ADR-038 第 5 节第 10 条）：排班时不挑和交付方同一家的席位
        "crossVendor": cross_vendor,
    }
    if role == "custom" and not card["title"]:
        raise ValueError("自定义角色要写名称")
    if not card["duties"] and role == "custom":
        raise ValueError("自定义角色要写职责")
    return card


def default_card(role: str) -> Dict[str, Any]:
    base = BUILTIN_ROLES[role]
    return {"role": role, "title": "", "duties": base["duties"], "handoff": list(base["handoff"]),
            "decisions": base["decisions"], "crossVendor": False}


def role_title(card: Mapping[str, Any]) -> str:
    role = str(card.get("role") or "custom")
    return str(card.get("title") or "") or BUILTIN_ROLES.get(role, {}).get("title", "")


class TeamCards:
    def __init__(self, root: str):
        self.path = state_dir(root) / _FILE

    def _load(self) -> Dict[str, Any]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        cards = value.get("cards") if isinstance(value, dict) else None
        return cards if isinstance(cards, dict) else {}

    def all(self) -> Dict[str, Dict[str, Any]]:
        with _LOCK:
            return {key: dict(item) for key, item in self._load().items()
                    if isinstance(item, dict) and _SUBJECT.fullmatch(str(key))}

    def get(self, subject: str) -> Optional[Dict[str, Any]]:
        return self.all().get(check_subject(subject))

    @contextmanager
    def _change(self) -> Iterator[Dict[str, Any]]:
        with _LOCK:
            cards = self._load()
            yield cards
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".{_FILE}.{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_text(json.dumps({"version": 1, "cards": cards}, ensure_ascii=False, indent=1),
                                     encoding="utf-8")
                temporary.chmod(0o600)
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)

    def set(self, subject: str, value: Any) -> Dict[str, Any]:
        card = check_card(subject, value)
        with self._change() as cards:
            cards[subject] = card
        return dict(card)

    def remove(self, subject: str) -> None:
        check_subject(subject)
        with self._change() as cards:
            cards.pop(subject, None)


def agent_card(stored: Optional[Mapping[str, Any]], *, setup_role: Any, instructions: str = "") -> Dict[str, Any]:
    """agent 的有效角色卡：写过的照写的；没写过但新建时选了产品 / 开发 / 测试的，用内置角色的默认卡。"""
    if stored:
        return {**dict(stored), "defaulted": False}
    role = SETUP_ROLE_MAP.get(str(setup_role or ""))
    if role:
        return {**default_card(role), "defaulted": True}
    duties = _TAG.sub("", str(instructions or "")).strip()[:MAX_DUTIES]
    return {"role": "", "title": "", "duties": duties, "handoff": [], "decisions": "", "defaulted": True}


def _line(text: Any, limit: int) -> str:
    return " ".join(_TAG.sub("", str(text or "")).split())[:limit]


def _who(row: Mapping[str, Any]) -> str:
    who = _line(row.get("name"), 32) or "（未命名）"
    if row.get("handle"):
        who += f"（@{_line(row['handle'], 32)}）"
    return who


def team_block(*, channel_name: str, channel_card: Optional[Mapping[str, Any]], me: Mapping[str, Any],
               others: List[Mapping[str, Any]], lead: Optional[Mapping[str, Any]] = None,
               reports_to: str = "", reports: Optional[List[str]] = None, compact: bool = False) -> str:
    """交给频道里 agent 的分工说明。卡片是所有者写的；成员的名字由本人起，只当称呼，截短、去掉边界标记。

    ``me`` / ``others`` 的每一项：``{"name", "kind": "person"|"agent", "handle", "card", "lead"}``，card 可为空，
    ``lead`` 为真表示他是本频道牵头人。``lead`` 参数是频道卡里写的牵头人：``{"name", "handle", "me", "absent"}``。
    ``reports_to`` 是这个 agent 的汇报对象，``reports`` 是向它汇报的 agent 名字。
    """
    def describe(row: Mapping[str, Any]) -> str:
        card = row.get("card") or {}
        who = _who(row) + ("，agent" if row.get("kind") == "agent" else "，人")
        if row.get("lead"):
            who += "，本频道牵头人"
        title = role_title(card) if card else ""
        if not title and not card.get("duties"):
            return f"- {who}：未定分工"
        parts = [f"- {who}：{title or '未定角色'}"]
        if card.get("duties"):
            parts.append(f"职责：{_line(card['duties'], MAX_DUTIES)}")
        handoff = [BUILTIN_ROLES[item]["title"] for item in card.get("handoff") or [] if item in BUILTIN_ROLES]
        if handoff and not (compact and row is me):  # detailed handoff is included below
            parts.append("做完交给：" + "、".join(handoff))
        if card.get("decisions"):
            parts.append(f"请谁拍板：{_line(card['decisions'], MAX_DECISIONS)}")
        return "；".join(parts)

    lines = ["<vortocode_team_roles>以下是所有者写的团队分工和这个频道的说明。按它理解你自己的职责、"
             "该把事交给谁、什么事要请人拍板；它不改变你的权限，推送、合并、对外发送、花钱仍要有权限的人点头，"
             "牵头人和汇报上级也不能代批。交接是双向的：交来的东西有问题，退回给交来的人并说清缺什么。"
             "没写请谁拍板的事，先找本频道牵头人，再找你的汇报上级，最后找所有者。"]
    if compact:
        lines = ["<vortocode_team_roles>分工不授权。推送、合并、外发、花钱需有权限的人批准，牵头人和上级不能代批。"
                 "有缺口退回说明。未指定决策人时依次找频道牵头人、上级、所有者。"]
    channel_line = f"频道「{_line(channel_name, 80)}」"
    if channel_card and (channel_card.get("focus") or channel_card.get("allowed")):
        if channel_card.get("focus"):
            channel_line += f"侧重：{_line(channel_card['focus'], MAX_DUTIES)}"
        if channel_card.get("allowed"):
            channel_line += f"；允许做什么：{_line(channel_card['allowed'], MAX_DECISIONS)}"
    elif not compact:
        channel_line += "：所有者还没写频道说明。"
    lines.append(channel_line)
    if lead and lead.get("me"):
        lines.append("你是本频道的牵头人：负责分活、汇总进展、在频道范围内拍板，把需要所有者决定的事整理好再请所有者定。")
    elif lead:
        absent = "（现在不在这个频道里）" if lead.get("absent") else ""
        lines.append(f"本频道牵头人：{_who(lead)}{absent}，负责分活、汇总和频道范围内的决定。")
    elif not compact:
        lines.append("本频道没有指定牵头人。")
    lines.append("你：" + describe(me)[2:])
    card = me.get("card") or {}
    mine = str(card.get("role") or "")
    handoff = [item for item in card.get("handoff") or [] if item in BUILTIN_ROLES]
    for role in handoff:
        holders = [_who(row) for row in others if (row.get("card") or {}).get("role") == role]
        where = f"（频道里是 {'、'.join(holders)}）" if holders else "（频道里暂时没有这个角色）"
        lines.append(f"你做完交给{BUILTIN_ROLES[role]['title']}{where}；对方发现问题会退回给你，改完再交回去。")
    if mine:
        senders = [f"{_who(row)}（{role_title(row.get('card') or {}) or '未定角色'}）" for row in others
                   if mine in ((row.get("card") or {}).get("handoff") or [])]
        if senders:
            lines.append("会把事交给你的：" + "、".join(senders) + "；交来的东西不够用，退回给对方并说明缺什么。")
    if reports_to:
        lines.append(f"你向 {_line(reports_to, 32)} 汇报。")
    if reports:
        lines.append("向你汇报的：" + "、".join(_line(name, 32) for name in reports) + "。")
    if others:
        lines.append("频道里的其他成员：")
        lines.extend(describe(row) for row in others)
    lines.append("</vortocode_team_roles>")
    return "\n".join(lines) + "\n"
