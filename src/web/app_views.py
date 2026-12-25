"""新版 Desktop 界面读取的数据：把一个家的现有记录整理成界面要的「空间 / 角色 / 私聊 / 消息」。

这里只读、只整理，不做任何判定：确认、权限、污点和预算仍由各自的内核与领域服务决定。
一个家目前只对应一个空间、一位主人；多人和多空间的归属见 docs/HOME_AND_MEMBERS_DESIGN.md，尚未实现。

标识都由现有记录确定地推出（uuid5），不另存一份对照表：同一个家、同一个专员每次得到相同的 id。
"""

from __future__ import annotations

import hashlib
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlsplit

from src.agents.tools.artifacts import EDITABLE_ARTIFACT_KINDS
from src.utils.ids import app_id as _id, workspace_owner_id
from src.web.app_artifact_upload import TEXT_CONTENT_TYPES, FileUpload
from src.workflow.tasks.tasks import ACTIVE_TASK

# 一位主人在自己家里拥有的全部界面权限（界面按这些键决定显示哪些入口；真正的放行仍在内核）。
OWNER_PERMISSIONS = [
    "read", "manage_owners", "administrator", "approve_actions", "manage_agents", "control_computers",
    "control_browsers", "manage_connectors", "manage_credentials", "manage_members", "manage_roles",
    "view_usage", "configure", "view_audit", "manage_billing", "create_agents", "manage_channels",
    "mention_everyone", "manage_routines", "review_memory", "invite_people", "pair_computers",
    "own_computers", "own_browsers", "talk_to_agents", "view_all_agents", "assign_work", "post",
    "create_channels", "edit_wiki", "upload_files", "act_for_members",
]


MAIN_AGENT_HANDLE = "assistant"
OWNER_NAME = "我"
CHAT_MESSAGE_MAX_LENGTH = 20_000
STAFF_DM_MESSAGE_MAX_LENGTH = 4_000


def _iso(value: Any = None) -> str:
    """界面要带毫秒的 UTC 时间；读不出来的记录用纪元起点，不拿「现在」冒充。"""
    moment: Optional[datetime] = None
    if isinstance(value, (int, float)):
        moment = datetime.fromtimestamp(float(value), timezone.utc)
    elif isinstance(value, str) and value:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            moment = None
    if moment is None:
        moment = datetime.fromtimestamp(0, timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def now_iso() -> str:
    return _iso(datetime.now(timezone.utc).timestamp())


def home_id(root: str) -> str:
    return _id("home", os.path.realpath(root))


def owner_id(root: str) -> str:
    return workspace_owner_id(root)


def main_agent_id(root: str) -> str:
    return _id("agent", "main", os.path.realpath(root))


def member_agent_id(root: str, member_id: str) -> str:
    return _id("agent", "member", os.path.realpath(root), member_id)


def dm_channel_id(agent_id: str) -> str:
    return _id("dm", agent_id)


def staff_dm_channel_id(agent_id: str, session_id: str | None = None) -> str:
    from src.workflow.staff.personal_codex_sessions import DEFAULT_CODEX_SESSION

    if session_id in (None, DEFAULT_CODEX_SESSION):
        return dm_channel_id(agent_id)
    return f"codexdm_{agent_id}_{session_id}"


def _profile(root: str) -> Dict[str, str]:
    from src.memory import assistant_profile
    return assistant_profile.load_profile(root)


def workspace_identity(root: str) -> tuple[str, str | None]:
    from src.workflow import desktop_setup
    settings = desktop_setup.preferences(root)
    return settings.get("name") or _profile(root)["name"], settings.get("mode")


def _home_created(root: str) -> str:
    try:
        return _iso(os.stat(root).st_birthtime)  # type: ignore[attr-defined]
    except (OSError, AttributeError):
        try:
            return _iso(os.stat(root).st_ctime)
        except OSError:
            return _iso()


def model_connected() -> bool:
    from src.llm.providers import default_chat_ready
    return default_chat_ready()


def _staff(root: str) -> Dict[str, Any]:
    from src.workflow.staff.service import staff_directory
    try:
        return staff_directory(root)
    except (OSError, ValueError):
        # 名册读不出来时只显示主助理；不把读取失败说成「没有专员」之外的任何状态。
        return {"roles": [], "members": []}


def agents(root: str) -> List[Dict[str, Any]]:
    """主助理加未退役的专员。暂停中的专员不能对话。"""
    from src.gateway.main_conversation import main_model_available
    from src.memory.assistant_profile import appearance, harness_override, model_override
    from src.workflow.staff.initiators import member_policy_supported
    from src.workflow.staff.roles import harness_specialist_role, local_subscription, personal_codex_role

    profile = _profile(root)
    owner = owner_id(root)
    created = _home_created(root)
    active_harness = harness_override(root)
    rows: List[Dict[str, Any]] = [{
        "id": main_agent_id(root), "name": profile["name"], "handle": MAIN_AGENT_HANDLE, "role": "主助理", "assistantKind": "main",
        "instructions": profile.get("soul", ""), "model": model_override(root), "ownerUserId": owner,
        "appearance": appearance(root),
        "hasCredential": model_connected() or main_model_available(root) or bool(active_harness),
        "createdAt": created,
        "audienceMode": "everyone",
        "canTalk": True, "seesDetails": True, "channelJoinable": True,
        **({"harnessId": active_harness} if active_harness else {}),
    }]
    staff = _staff(root)
    titles = {str(role.get("id")): str(role.get("title") or role.get("id")) for role in staff.get("roles") or []}
    briefs = {str(role.get("id")): str(role.get("brief") or "") for role in staff.get("roles") or []}
    roles_by_id = {role["id"]: role for role in staff.get("roles") or []}
    profiles, audiences, shared_plans = _agent_extras(root)
    can_manage_levels = owner_connection()
    for member in staff.get("members") or []:
        if member.get("status") == "retired":
            continue
        member_id = str(member.get("id") or "")
        if not member_id:
            continue
        extra = profiles.get(member_id) or {}
        if extra.get("archived") or extra.get("deleted"):
            continue                                    # 归档的、删掉的不在团队里（former-agents 里还有它）
        audience = audiences.get(member_id) or {"mode": "everyone", "userIds": [], "roleIds": []}
        role = roles_by_id.get(member.get("role"))
        supports_member_policy = role is not None and member_policy_supported(role, member)
        harness = role is not None and harness_specialist_role(role)
        # 固定项目的开发 agent（ADR-038 第 3 步）：能进频道，在所有者电脑上的项目副本里改代码，只有所有者能叫
        personal_codex = role is not None and member.get("engine") == "codex" and personal_codex_role(role)
        writes_code = (role is not None and bool(role.get("project_binding"))
                       and (member.get("engine") != "codex" or personal_codex))
        row = {
            "id": member_agent_id(root, member_id), "name": str(member.get("name") or member_id),
            "handle": member_id, "role": titles.get(str(member.get("role")), str(member.get("role") or "")),
            "messageMaxLength": STAFF_DM_MESSAGE_MAX_LENGTH,
            "instructions": briefs.get(str(member.get("role")), ""),    # 岗位登记的职责说明
            "model": str(member.get("model") or ""), "ownerUserId": owner,
            "hasCredential": model_connected(), "createdAt": str(extra.get("created") or created),
            "audience": {**audience, "consultable": False}, "audienceMode": audience["mode"],
            "canManageMemberActionLevels": can_manage_levels,
            "supportsMemberPolicy": supports_member_policy, "canManageMemberPolicy": can_manage_levels and supports_member_policy,
            "canTalk": member.get("status", "active") == "active", "seesDetails": True,
            # 本机外部引擎跑在所有者的个人订阅上（ADR-038）：所有者能在频道里叫它，成员不能
            "localSubscription": local_subscription(member, role),
            **({"harnessSpecialist": True} if harness else {}),
            # 所有者能不能把这份个人订阅标成共享，让成员也能叫它（ADR-038 第 10 条）。个人 Codex 只给所有者，
            # 写代码的 agent 在所有者电脑的项目里改代码，频道里也只有所有者能叫：这两种都不给开关
            **({"planShared": member_id in shared_plans,
                "canManagePlanSharing": can_manage_levels and not writes_code and member.get("engine") != "codex"}
               if local_subscription(member, role) else {}),
            # 能不能被所有者拉进团队频道：原有能进的，加上外部 harness 专员（界面的频道成员选择器读它）
            # 个人 Codex 也能进（ADR-038，主人 2026-12-10 定）：只有所有者能叫，读写由它的权限配置限在临时目录或项目副本
            "joinsTeamChannels": member.get("status", "active") == "active" and (
                supports_member_policy or harness or writes_code or personal_codex),
            **({"writesCode": True} if writes_code else {}),
        }
        if member.get("engine") == "codex":
            private = {"mode": "owner", "userIds": [], "roleIds": []}
            row.update(brain={"kind": "codex", "model": row["model"] or None},
                       personalCodex=True, hasCredential=False,
                       audience={**private, "consultable": False}, audienceMode=private["mode"])
            if role and role.get("project"):
                row["personalCodexProject"] = role["project"]
                row["boundProject"] = role["project"]
        elif member.get("engine") and member.get("engine") != "vortocode":
            row["harnessId"] = str(member["engine"])
            row["hasCredential"] = True
            if role and role.get("project"):
                row["boundProject"] = role["project"]
        row["appearance"] = dict(extra["appearance"]) if extra.get("appearance") else None
        setup = extra.get("setup")
        if isinstance(setup, dict):
            row["setup"] = {"role": setup.get("role"), "done": list(setup.get("confirmed") or []),
                            **{key: setup[key] for key in ("hello", "starter", "apps") if key in setup}}
        rows.append(row)
    return rows


def _agent_extras(root: str):
    """agent 的样子（AgentProfiles）和谁能和它对话（成员登记处）。读不出来就当没有：样子缺了只是显示默认，
    受众缺了这里显示「所有人」——真正放不放行由内核按登记处判定，读不出登记处时成员一律进不来。"""
    from src.workflow.members.registry import MemberRegistry
    from src.workflow.staff.agent_profiles import AgentProfiles
    try:
        profiles = AgentProfiles(root).all()
    except (OSError, ValueError):
        profiles = {}
    try:
        state = MemberRegistry(root).snapshot()
    except (OSError, ValueError):
        state = {}
    return profiles, state.get("agent_audiences") or {}, frozenset(state.get("plans_shared") or ())


def former_agents(root: str) -> List[Dict[str, Any]]:
    """不在团队里的 agent：归档的（还能恢复）和删掉的。只给名字、角色和样子，留给它们留下的消息显示用。"""
    staff = _staff(root)
    titles = {str(role.get("id")): str(role.get("title") or role.get("id")) for role in staff.get("roles") or []}
    profiles, _, _ = _agent_extras(root)
    rows = []
    for member in staff.get("members") or []:
        member_id = str(member.get("id") or "")
        extra = profiles.get(member_id) or {}
        deleted = member.get("status") == "retired" or bool(extra.get("deleted"))
        if not member_id or not (deleted or extra.get("archived")):
            continue
        rows.append({"id": member_agent_id(root, member_id), "name": str(member.get("name") or member_id),
                     "role": titles.get(str(member.get("role")), str(member.get("role") or "")),
                     "appearance": dict(extra["appearance"]) if extra.get("appearance") else None,
                     "deleted": deleted})
    return rows


def agent_statuses(root: str) -> List[Dict[str, Any]]:
    staff = {member_agent_id(root, str(m.get("id"))): m for m in _staff(root).get("members") or []}
    now = now_iso()
    rows = []
    for agent in agents(root):
        member = staff.get(agent["id"])
        online = member is None or member.get("status", "active") == "active"
        rows.append({"agentId": agent["id"], "presence": "online" if online else "offline",
                     "status": None, "activeAt": now if online else None})
    return rows


def ai_status(root: str, shown: Optional[set[str]] = None) -> Dict[str, Any]:
    ready = model_connected()
    state = {"state": "ready"} if ready else {"state": "no_ai", "reason": "no_key"}
    rows = [row for row in agents(root) if shown is None or row["id"] in shown]
    codex_state = state
    codex_agents = {row["id"] for row in rows if row.get("brain", {}).get("kind") == "codex"}
    if codex_agents:
        from src.agents.external_workers import personal_codex_status
        status = personal_codex_status()
        reasons = {"missing": "cli_missing", "signed_out": "not_signed_in", "unsupported": "cli_failed"}
        codex_state = {"state": "ready"} if status == "ready" else {
            "state": "no_ai", "reason": reasons.get(status, "cli_failed")}
    main = main_agent_id(root)
    states = []
    for row in rows:
        agent_id = row["id"]
        agent_state = state
        if agent_id in codex_agents:
            agent_state = codex_state
        elif agent_id == main and row["hasCredential"]:
            agent_state = {"state": "ready"}
        states.append({"agentId": agent_id, **agent_state})
    return {"any": any(item["state"] == "ready" for item in states), "apiKey": ready, "agents": states}


def _owner_card(root: str) -> Dict[str, str]:
    """已认领账号优先。用令牌的本机所有者可显示安装时填写的姓名。"""
    from src.workflow import desktop_setup
    from src.workflow.members.owner_account import OwnerAccount
    found = OwnerAccount(root).profile()
    if found is not None:
        return {"name": found["name"] or OWNER_NAME, "email": found["email"]}
    return {"name": desktop_setup.initial_owner_name(root) or OWNER_NAME, "email": ""}


def me(root: str) -> Dict[str, Any]:
    from src.agents.principal import OWNER, Principal
    from src.web import app_prefs, app_profile_avatar
    from src.workflow import desktop_setup

    card = _owner_card(root)
    name, mode = workspace_identity(root)
    user_id = owner_id(root)
    display = workspace_display(root, Principal(OWNER, user_id, root))
    requires_auth = owner_connection()
    preferences = ui_account_preferences(root, user_id)
    avatar = app_profile_avatar.current(root, home_id(root), user_id) if requires_auth else None
    if not requires_auth:
        # 未配置令牌的开发服务也可读 /me，个人引导答案在这种模式下不可见。
        preferences["workArea"] = None
    elif preferences["workArea"] is None:
        area = desktop_setup.preferences(root).get("workArea")
        if area in app_prefs.WORK_AREAS:
            preferences["workArea"] = area
    return {
        "user": {"id": user_id, "name": card["name"], "email": card["email"], "image": avatar,
                 "canCreateWorkspace": False, **preferences},
        "organizations": [{"id": home_id(root), "name": name, "role": "owner",
                           **({"mode": mode} if mode else {}),
                           **display, "permissions": list(OWNER_PERMISSIONS),
                           "routineProposalReview": requires_auth, "teamChannels": requires_auth,
                           "initialChannelAgents": requires_auth, "localModelChannels": requires_auth,
                           "channelCategories": requires_auth}],
    }


def workspace_display(root: str, actor) -> Dict[str, Any]:
    from src.web import app_channels, app_prefs
    try:
        display = app_prefs.workspace_display(root, actor.id)
        start = display["start"]
        if start["page"] == "channel" and not app_channels.channels(root).can_read(actor, start["channelId"]):
            display["start"] = {"page": "home", "channelId": None}
        return display
    except (ValueError, OSError):
        return {"showActivity": True, "chatPrefs": {}, "start": {"page": "home", "channelId": None}}


def ui_account_preferences(root: str, account_key: str) -> Dict[str, Any]:
    from src.web import app_prefs
    try:
        return app_prefs.account_preferences(root, account_key)
    except ValueError:
        # 偏好文件坏了不挡登录，改的时候再如实报错。
        return {"locale": app_prefs.DEFAULT_LOCALE, "localeAuto": False, "workArea": None}


def person(root: str) -> Dict[str, Any]:
    from src.web import app_profile_avatar

    card = _owner_card(root)
    avatar = app_profile_avatar.current(root, home_id(root), owner_id(root)) if owner_connection() else None
    return {"userId": owner_id(root), "name": card["name"], "email": card["email"], "image": None, "role": "owner",
            "avatarUrl": avatar,
            "joinedAt": _home_created(root), "handle": "owner", "timezone": _timezone(root)}


def _timezone(root: str) -> str:
    return str(_staff(root).get("routine_timezone") or "")


def overview(root: str) -> Dict[str, Any]:
    from src.workflow.members.registry import MemberRegistry

    # The local owner is not in the registry. Pending invitations do not count.
    try:
        people = 1 + len(MemberRegistry(root).snapshot()["members"])
    except (OSError, ValueError):
        people = 1  # Keep the owner's overview available if the directory cannot be read.
    return {"name": workspace_identity(root)[0], "role": "owner", "people": people, "agents": len(agents(root)),
            "budgetUsedPercent": 0, "approvalsWaitingForMe": 0, "proposalsWaitingForMe": 0}


def _home_switches(root: str) -> Dict[str, Any]:
    from src.web import app_prefs
    try:
        return app_prefs.home_settings(root)
    except ValueError:
        return dict(app_prefs.HOME_DEFAULTS)


def settings(root: str) -> Dict[str, Any]:
    from src.web import app_gifs, app_voice
    switches = _home_switches(root)
    from src.memory.assistant_profile import channel_context_shared, load_home_context
    name, mode = workspace_identity(root)
    return {"name": name, "context": load_home_context(root), "defaultCredentialId": None,
            "shareChannelContext": channel_context_shared(root),
            "routerModel": None,
            "summaryModel": None, "timezone": _timezone(root), "actionCheck": True,
            "actionCheckEditable": False, "autoModels": {},
            "teamWatch": False, "welcomePeople": False, "gifs": switches["gifs"], "gifRating": switches["gifRating"],
            "agentStickers": False, "agentMedia": "never", "voiceMessages": switches["voiceMessages"],
            "voiceAvailable": app_voice.available(root), "gifsAvailable": app_gifs.available(root), "agentMediaAvailable": False, "mode": mode or "personal",
            "defaultAgentBudgetUsd": None}


# ── 私聊与消息 ────────────────────────────────────────────────────────────────

def main_chat_key(root: str) -> Optional[str]:
    from src.gateway.main_conversation import main_chat_key as registered
    return registered(root)


def _main_view(root: str, *, include_activities: bool = False) -> Dict[str, Any]:
    """主要聊天的记录与排队中的输入。会话在内存里就读内存（回合进行中存盘会落后），否则读存盘。"""
    key = main_chat_key(root)
    if not key:
        return {"transcript": [], "queued": []}
    from src.web.routers.realtime import live_session_view
    live = live_session_view(key, include_activities=True) if include_activities else live_session_view(key)
    if live is not None:
        return live
    return _saved_main_view(root, key, include_activities=include_activities)


def _saved_main_view(root: str, key: str, *, include_activities: bool = False) -> Dict[str, Any]:
    from src.gateway.session_store import load_session
    data = load_session(root, key) or {}
    view = {"transcript": [item for item in data.get("transcript") or [] if isinstance(item, dict)],
            "queued": [item for item in data.get("prompt_queue") or [] if isinstance(item, dict)],
            "active": data.get("active_main_prompt")}
    if include_activities:
        view["activities"] = [item for item in data.get("activities") or [] if isinstance(item, dict)]
    return view


def message_id(rid: str, role: str, ordinal: int = 0) -> str:
    """带回合号的消息：id 只由回合、角色和回合内序号决定，发消息时就能给出，之后读到的还是它。"""
    return _id("message", "turn", rid, role, str(ordinal))


def _message_ids(items: List[Dict[str, Any]]) -> List[str]:
    """对话记录本身没有消息标识，这里推出一个。有回合号的按回合推；
    更早没有回合号的记录按角色、时间、内容和同组序号推。记录从前面裁剪时留下的消息 id 不变
    （除非被裁的正好是同一回合的前一条）。服务端存储给每条消息真正的标识后应改用那个。"""
    seen: Dict[tuple, int] = {}
    ids = []
    for item in items:
        rid, role = str(item.get("rid") or ""), str(item.get("role") or "")
        if rid:
            group: tuple = (rid, role)
            ordinal = seen.get(group, 0)
            ids.append(message_id(rid, role, ordinal))
        else:
            text = hashlib.sha256(str(item.get("text") or "").encode("utf-8", "surrogatepass")).hexdigest()[:16]
            group = (role, str(item.get("at") or ""), text)
            ordinal = seen.get(group, 0)
            ids.append(_id("message", *group, str(ordinal)))
        seen[group] = ordinal + 1
    return ids


def _message(root: str, message_id_value: str, *, from_owner: bool, body: str, created: str,
             run_id: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
    agent = main_agent_id(root)
    return {"id": message_id_value, "channelId": dm_channel_id(agent), "threadId": None,
            "author": {"type": "person" if from_owner else "agent", "id": owner_id(root) if from_owner else agent},
            "body": body, "mentionedAgentIds": [], "agentRunId": None if from_owner else run_id,
            "createdAt": created, **extra}


def owner_message(root: str, rid: str, body: str, *, client_id: Optional[str] = None) -> Dict[str, Any]:
    """主人刚发出的一条：回合还没开始记录时先用它应答，id 与之后记录里读到的一致。"""
    extra = {"clientId": client_id} if client_id else {}
    row = _message(root, message_id(rid, "user"), from_owner=True, body=body, created=now_iso(), **extra)
    from src.web import app_voice
    return app_voice.attach_main_voices(root, [row])[0]


def main_user_message_exists(root: str, target: str) -> bool:
    view = _main_view(root)
    if (running := view.get("runningRid")) and message_id(str(running), "user") == target:
        return True
    if any(item.get("role") == "user" and mid == target
           for item, mid in zip(view["transcript"], _message_ids(view["transcript"]))):
        return True
    return any(
        (rid := item.get("rid") or item.get("id")) and message_id(str(rid), "user") == target
        for item in view.get("queued") or [])


def main_messages(root: str, *, before: str = "", limit: int = 100) -> List[Dict[str, Any]]:
    """主要聊天的记录，按时间从早到晚；排在队列里还没开始的输入接在最后。before 是界面翻页用的时间。"""
    rows = _main_message_rows(root, _main_view(root))
    if before:
        cutoff = _iso(before)
        rows = [row for row in rows if row["createdAt"] < cutoff]
    from src.web import app_voice
    return app_voice.attach_main_voices(root, rows[-max(1, min(int(limit), 400)):])


def main_saved_message(root: str, target: str) -> Optional[Dict[str, Any]]:
    """A runtime reservation alone is never a send receipt."""
    key = main_chat_key(root)
    if not key:
        return None
    row = next((row for row in _main_message_rows(root, _saved_main_view(root, key))
                if row["id"] == target and row["author"]["type"] == "person"), None)
    if row is None:
        return None
    from src.web import app_voice
    return app_voice.attach_main_voices(root, [row])[0]


def assistant_receipts(agent: str, items: List[Dict[str, Any]],
                       current: Dict[str, str]) -> Dict[str, Dict[str, Any]]:
    """Rebuild private receipts from this conversation only, never by adjacency or timestamp."""
    answered = {item.get("rid") for item in items if item.get("role") == "assistant"
                and str(item.get("text") or "").strip() and isinstance(item.get("rid"), str)}
    states = dict(current)
    for item in items:
        rid = item.get("rid")
        if item.get("role") != "user" or not isinstance(rid, str) or not rid:
            continue
        outcome = item.get("outcome")
        status = outcome.get("status") if isinstance(outcome, dict) else None
        if status in ("failed", "canceled"):
            states[rid] = status
        elif rid in answered and (status == "done" or (status is None and rid not in current)):
            states[rid] = "done"
        elif status == "done":
            # An empty turn is not evidence of a reply.
            states[rid] = "failed"
    return {message_id(rid, "user"): {
        "seenBy": [agent], "pickedBy": [agent],
        "handled": [{"agentId": agent, "runId": rid, "status": status}],
    } for rid, status in states.items() if rid}


def assistant_view(item: dict) -> dict:
    """A trusted workspace destination is separate from the generated Markdown."""
    view = item.get("personal_view")
    if item.get("role") == "assistant" and view in ("waiting", "team", "board"):
        return {"meta": {"personalView": view}}
    return {}


def _main_message_rows(root: str, view: Dict[str, Any]) -> List[Dict[str, Any]]:
    items = view["transcript"]
    from src.gateway.transcript_order import transcript_sequences
    sequences = transcript_sequences(items)
    rows = [_message(root, mid, from_owner=item.get("role") == "user", body=str(item.get("text") or ""),
                     created=_iso(item.get("at")), run_id=str(item.get("rid") or "") or None, sequence=sequence,
                     **assistant_view(item))
            for item, mid, sequence in zip(items, _message_ids(items), sequences)]
    known = {row["id"] for row in rows}
    active = view.get("active")
    pending = ([active] if isinstance(active, dict) else []) + (view.get("queued") or [])
    current = {}
    for queued in pending:
        rid = str(queued.get("rid") or queued.get("id") or "")
        current[rid] = "running" if queued is active else "queued"
        mid = message_id(rid, "user")
        if rid and mid not in known:
            known.add(mid)
            rows.append(_message(root, mid, from_owner=True,
                                 body=str(queued.get("text") or ""), created=_iso(queued.get("created_at")),
                                 sequence=(rows[-1]["sequence"] + 1 if rows else 1)))
    if view.get("runningRid"):
        current[str(view["runningRid"])] = "running"
    receipts = assistant_receipts(main_agent_id(root), items, current)
    for row in rows:
        if row["id"] in receipts:
            row["receipts"] = receipts[row["id"]]
    return rows


# ── 确认 → 审批 ───────────────────────────────────────────────────────────────

def approval_card_id(confirm_id: str) -> str:
    return _id("approval-card", confirm_id)


def approval_card(root: str, pending: Dict[str, Any]) -> Dict[str, Any]:
    """对话里承载这次审批的那条消息：正文为空，界面按 meta.approvalId 画卡片。只在等待期间存在。"""
    return _message(root, approval_card_id(str(pending["id"])), from_owner=False, body="",
                    created=_iso(pending.get("created")), run_id=pending.get("rid"),
                    meta={"approvalId": str(pending["id"])})


CONFIRM_SECONDS = 300  # 与 routers/realtime._make_ws_confirm 的等待上限一致


def _website_login(pending: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Project the original tool's site identity for an approval tied to a run."""
    website = pending.get("website")
    if (not pending.get("rid") or pending.get("operation_kind") != "interact"
            or not isinstance(website, dict)
            or set(website) != {"version", "action", "origin", "account_label", "device_mode"}
            or type(website["version"]) is not int or website["version"] != 1 or website["action"] != "login"):
        return None
    origin, label, mode = website["origin"], website["account_label"], website["device_mode"]
    if (mode not in ("desktop", "mobile") or not isinstance(origin, str) or not 1 <= len(origin) <= 512
            or "\\" in origin or any(ord(char) <= 32 or ord(char) == 127 for char in origin)
            or not isinstance(label, str) or not label.strip() or len(label) > 80
            or any(ord(char) < 32 or ord(char) == 127 for char in label)):
        return None
    try:
        url = urlsplit(origin)
        if (url.scheme not in ("http", "https") or origin != f"{url.scheme}://{url.netloc}"
                or not url.hostname or url.username is not None or url.password is not None or url.port == 0):
            return None
    except ValueError:
        return None
    return {"origin": origin, "accountLabel": label, "deviceMode": mode,
            **({"pairedBrowser": True} if pending.get("paired_browser") is True else {}),
            **({"canPreview": True, "livePreview": True} if pending.get("website_preview") is True else {})}


def approval(root: str, pending: Dict[str, Any], *, status: str = "pending",
             decided: bool = False) -> Dict[str, Any]:
    """内核发出的一次确认，整理成界面的审批。外部内容的警示放进正文，不只藏在标记里。"""
    from datetime import timedelta
    text = str(pending.get("text") or "")
    created = _iso(pending.get("created"))
    expires = datetime.fromisoformat(created.replace("Z", "+00:00")) + timedelta(seconds=CONFIRM_SECONDS)
    detail = text
    if pending.get("tainted"):
        detail = "⚠️ 本回合读取过外部内容（网页、搜索或外部工具），请确认这是你自己要做的事。\n\n" + text
    website = _website_login(pending)
    website_title = "配对电脑网页核对" if website and website.get("pairedBrowser") else "专用浏览器登录核对"
    if pending.get("handoff_name"):
        title = f"交给 {pending['handoff_name']}"
    else:
        title = website_title if website else next(
            (line.strip() for line in text.splitlines() if line.strip()), "需要你确认")[:120]
    return {"id": str(pending["id"]), "runId": pending.get("rid"), "agentId": main_agent_id(root),
            "channelId": dm_channel_id(main_agent_id(root)), "threadId": None,
            "messageId": approval_card_id(str(pending["id"])),
            "tool": str(pending.get("operation_kind") or ""), "scope": str(pending.get("operation_kind") or ""),
            "title": title, "detail": detail, "params": {}, "status": status,
            "expiresAt": _iso(expires.timestamp()), "createdAt": created,
            "decidedByUserId": owner_id(root) if decided else None,
            "decidedAt": now_iso() if status != "pending" else None, "reason": None,
            "canDecide": status == "pending",
            **({"requiresLocalOwner": True} if pending.get("local_owner_confirmation") else {}),
            **({"websiteLogin": website} if website else {})}


def local_approval_allowed(connection) -> bool:
    from src.web.routers.computers import direct_local_request, has_computer_owner_proof

    return direct_local_request(connection) and has_computer_owner_proof(connection)


def approval_controls(row: Dict[str, Any], *, local_owner: bool) -> Dict[str, Any]:
    if row.get("requiresLocalOwner") and not local_owner and row.get("canDecide"):
        return {**row, "canDecide": False}
    return row


def approval_controls_for_request(rows: List[Dict[str, Any]], request) -> List[Dict[str, Any]]:
    if not any(row.get("requiresLocalOwner") for row in rows):
        return rows
    allowed = local_approval_allowed(request)
    return [approval_controls(row, local_owner=allowed) for row in rows]


STAFF_PROPOSAL_PREFIX = "staff-proposal-"
_PROPOSAL_KINDS = {"member": "新建 agent", "role": "岗位", "routine": "例行工作", "department": "部门",
                   "bundle": "开通单", "routine_migration": "例行工作迁移"}
_OPERATION_WORDS = {"read": "读", "own_data": "改主人自己的资料", "draft": "起草", "write": "写",
                    "execute": "执行命令", "interact": "操作界面", "deliver": "对外发送", "irreversible": "做不可撤销的事"}
STAFF_ACTION_PREFIX = "staff-action-"


def staff_action_approval(root: str, task: Any, card: Dict[str, Any], *, status: str = "pending") -> Dict[str, Any]:
    """agent 在后台干活时停下来等批准的那一步，整理成界面的审批。
    id 带着摘要前缀：卡片内容变了（比如换成下一步），旧 id 就批不了。"""
    p = card["payload"]
    agent = member_agent_id(root, str(p.get("member") or ""))
    kind = str(p.get("kind") or "")
    detail = str(p.get("message") or "")
    if p.get("tainted"):
        detail = "⚠️ 这件事读取过外部内容（网页、搜索或外部工具），请确认这一步确实是你要它做的。\n\n" + detail
    detail += f"\n\n这件事：{str(task.prompt or '')[:300]}"
    name, tool = p.get("member_name") or "agent", str(p.get("tool") or "")
    from src.agents.tools.custom_connectors import PREFIX
    title = f"{name} 要{_OPERATION_WORDS.get(kind, kind)}：{tool}"
    if tool.startswith(PREFIX):         # 连接器工具给模型的名字带哈希，人看不懂：用确认文案里的连接器名和工具名
        title = f"{name}：{str(p.get('message') or '').strip().splitlines()[0] if p.get('message') else tool}"
    where = ((getattr(task, "collaboration", None) or {}).get("dispatch") or {}).get("channel")  # 频道里的事：审批卡指回那个话题
    return {"id": f"{p['id']}~{card['digest'][:16]}", "runId": task.id, "agentId": agent,
            "channelId": where["id"] if where else dm_channel_id(agent),
            "threadId": where["thread"] if where else message_id(task.id, "user"), "messageId": None,
            "tool": str(p.get("tool") or ""), "scope": kind,
            "title": title[:120],
            "detail": detail, "params": {}, "status": status,
            "expiresAt": _iso(p.get("expires_at")), "createdAt": _iso(p.get("created")),
            "decidedByUserId": owner_id(root) if status != "pending" else None,
            "decidedAt": now_iso() if status != "pending" else None, "reason": None,
            "canDecide": status == "pending", "routine": False}


def _grants_text(grants: Dict[str, Any]) -> str:
    grants = grants if isinstance(grants, dict) else {}
    if grants.get("full") is True:
        return "能做：和主助理一样的全部能力（危险操作按你的授权规则自动放行或等你批准）"
    operations = "、".join(_OPERATION_WORDS.get(str(op), str(op)) for op in grants.get("operations") or []) or "无"
    tools = "、".join(str(tool) for tool in grants.get("tools") or []) or "无"
    return (f"能做：{operations}；工具：{tools}；联网：{'是' if grants.get('web') else '否'}；"
            f"看主人的私人资料：{'是' if grants.get('sees') else '否'}")


def _proposal_text(snapshot: Dict[str, Any]) -> tuple[str, str]:
    """（标题，正文）。正文列出批准后会登记的全部要点；完整内容仍以摘要核对为准。"""
    import json as _json
    kind, data = snapshot.get("kind"), snapshot.get("data") or {}
    previous = snapshot.get("previous")
    if kind == "member":
        role = snapshot.get("role_snapshot") or {}
        title = f"新建 agent「{data.get('name') or data.get('id')}」" if not previous else \
            f"修改 agent「{data.get('name') or data.get('id')}」"
        body = (f"岗位：{role.get('title') or data.get('role')}\n执行框架：{data.get('engine') or '默认'}"
                f"\n模型：{data.get('model') or '默认'}\n{_grants_text(role.get('grants'))}")
    elif kind == "role":
        title = f"{'修改' if previous else '新建'}岗位「{data.get('title') or data.get('id')}」"
        body = _grants_text(data.get("grants"))
        if previous:
            body = f"改成：{body}\n原来：{_grants_text((previous.get('data') or previous).get('grants'))}"
        if data.get("brief"):
            body += f"\n岗位说明：{str(data['brief'])[:600]}"
    elif kind == "routine":
        title = f"{'修改' if previous else '新建'}例行工作「{data.get('name') or data.get('id')}」"
        body = (f"交给：{data.get('member')}\n时间：{data.get('schedule')}（{data.get('timezone') or ''}）"
                f"\n要做的事：{str(data.get('prompt') or '')[:1200]}")
    else:
        title = _PROPOSAL_KINDS.get(str(kind), "提议")
        body = _json.dumps(data, ensure_ascii=False)[:1500]
    return title, body


def staff_proposal_approval(root: str, item: Dict[str, Any]) -> Dict[str, Any]:
    """一条待批的专员提议，整理成界面的审批。id 带着摘要前缀：内容变了，旧 id 就批不了。"""
    from datetime import timedelta
    title, body = _proposal_text(item["snapshot"])
    origin = "助理在主要聊天里提的。" if item.get("origin") == "assistant" else ""
    detail = (f"{origin}{body}\n\n理由：{item.get('reason') or ''}"
              "\n\n批准后才会登记；按这里列出的内容核对，有不对的地方就拒绝。")
    created = _iso(item.get("created_at"))
    expires = datetime.fromisoformat(created.replace("Z", "+00:00")) + timedelta(days=30)
    agent = main_agent_id(root)
    return {"id": f"{item['id']}~{item['digest'][:16]}", "runId": None, "agentId": agent,
            "channelId": dm_channel_id(agent), "threadId": None, "messageId": None,
            "tool": "staff_propose", "scope": str(item["snapshot"].get("kind") or ""),
            "title": ("助理提议：" if origin else "待批准：") + title, "detail": detail, "params": {},
            "status": "pending", "expiresAt": _iso(expires.timestamp()), "createdAt": created,
            "decidedByUserId": None, "decidedAt": None, "reason": None, "canDecide": True, "routine": False}


_CARD_STATE = {"pending": "pending", "applying": "creating", "approved": "created", "rejected": "denied"}
PROPOSAL_CARD_DAYS = 30


def agent_proposal_card_id(proposal_id: str) -> str:
    return _id("agent-proposal-card", proposal_id)


def _assistant_member_proposals(root: str) -> List[Dict[str, Any]]:
    """助理在主要聊天里提的、会出卡片的：新建 agent（kind=member、没有前一版），
    和带新 agent 的开通单（kind=bundle、含 member）。"""
    from src.workflow.staff.approvals import StaffApprovals
    rows = []
    for item in StaffApprovals(root).list():
        snapshot = item["snapshot"]
        if item.get("origin") != "assistant" or item.get("status") not in _CARD_STATE:
            continue
        if (snapshot.get("kind") == "member" and not snapshot.get("previous")) or \
                (snapshot.get("kind") == "bundle" and (snapshot.get("data") or {}).get("member")):
            rows.append(item)
    return rows


def team_proposal_card_id(proposal_id: str) -> str:
    return _id("team-proposal-card", proposal_id)


def _proposed_routine(row: Dict[str, Any]) -> Dict[str, Any]:
    schedule = str(row.get("schedule") or "")
    return {"name": str(row.get("name") or row.get("id") or ""), "prompt": str(row.get("prompt") or ""),
            "schedule": schedule, "rule": None, "cron": schedule if len(schedule.split()) == 5 else "",
            "timezone": str(row.get("timezone") or ""), "description": schedule, "report": "always",
            "access": "read", "reportsIn": None}


def team_proposal(root: str, item: Dict[str, Any]) -> Dict[str, Any]:
    """界面的 TeamProposalCard：开通单里的新 agent、它的岗位和例行工作。「创建」就是按这一版批准整张开通单。"""
    from datetime import timedelta
    data = item["snapshot"]["data"]
    member, role = data["member"], data.get("role") or {}
    created = _iso(item.get("created_at"))
    expires = datetime.fromisoformat(created.replace("Z", "+00:00")) + timedelta(days=PROPOSAL_CARD_DAYS)
    state = _CARD_STATE[item["status"]]
    agent = {"name": member.get("name") or member["id"], "handle": member["id"],
             "role": role.get("title") or member.get("role") or "", "line": str(role.get("brief") or "")[:120],
             "instructions": str(role.get("brief") or ""), "appearance": None, "channel": "",
             "routines": [_proposed_routine(row) for row in data.get("routines") or []], "firstTask": None}
    card = {"kind": "team_proposal", "forUserId": owner_id(root),
            "params": {"lead": member["id"], "agents": [agent], "newChannels": [], "skills": [], "weekly": None,
                       "approvals": "", "invite": []},
            "state": state, "decidedByUserId": owner_id(root) if state in {"created", "denied"} else None,
            "decidedAt": None, "expiresAt": _iso(expires.timestamp()), "error": None}
    if state == "created":
        card["created"] = {"agentIds": [member_agent_id(root, member["id"])], "channelIds": [],
                           "routineIds": [str(row.get("id")) for row in data.get("routines") or []],
                           "skillIds": [], "skipped": [], "noAi": []}
    return card


def proposal_expired(item: Dict[str, Any]) -> bool:
    from datetime import timedelta
    created = _iso(item.get("created_at"))
    expires = datetime.fromisoformat(created.replace("Z", "+00:00")) + timedelta(days=PROPOSAL_CARD_DAYS)
    return item.get("status") == "pending" and expires <= datetime.now(timezone.utc)


def agent_proposal(root: str, item: Dict[str, Any], *, can_decide: bool) -> Dict[str, Any]:
    """界面的 AgentProposal：聊天卡片上的新建 agent 提议。「创建」就是按这一版批准，「不要」就是拒绝。"""
    from datetime import timedelta
    snapshot = item["snapshot"]
    data, role = snapshot["data"], snapshot.get("role_snapshot") or {}
    created = _iso(item.get("created_at"))
    expires = datetime.fromisoformat(created.replace("Z", "+00:00")) + timedelta(days=PROPOSAL_CARD_DAYS)
    state = _CARD_STATE[item["status"]]
    expired = state == "pending" and expires <= datetime.now(timezone.utc)
    agent = main_agent_id(root)
    return {"kind": "agent_proposal", "forUserId": owner_id(root),
            "params": {"draft": {"name": data.get("name") or data["id"], "handle": data["id"],
                                 "role": role.get("title") or data.get("role") or "",
                                 "instructions": str(role.get("brief") or ""), "appearance": None,
                                 "channelIds": [], "access": [], "routine": None, "ai": {"kind": "model"}},
                       "why": item.get("reason") or ""},
            "state": state, "agentId": member_agent_id(root, data["id"]) if state == "created" else None,
            "decidedByUserId": owner_id(root) if state in {"created", "denied"} else None, "decidedAt": None,
            "expiresAt": _iso(expires.timestamp()),
            "messageId": agent_proposal_card_id(item["id"]), "channelId": dm_channel_id(agent), "threadId": None,
            "proposedByAgentId": agent, "expired": expired,
            "canDecide": can_decide and state == "pending" and not expired}


_CARD_FIELDS = ("kind", "forUserId", "params", "state", "agentId", "decidedByUserId", "decidedAt", "expiresAt")


def with_proposal_cards(root: str, rows: List[Dict[str, Any]], *, latest: bool) -> List[Dict[str, Any]]:
    """把助理的新建 agent 提议当一条 agent 消息插进主要聊天（按提的时间）。正文说一句，卡片在 meta.actionCard。
    latest：这一页是最新的一页（晚于最后一条的卡片也接在后面）。"""
    try:
        items = _assistant_member_proposals(root)
    except (ValueError, OSError):
        return rows
    if not items or (not rows and not latest):
        return rows
    first = rows[0]["createdAt"] if rows else ""
    last = rows[-1]["createdAt"] if rows else ""
    cards = []
    for item in items:
        created = _iso(item.get("created_at"))
        if created < first or (created > last and not latest):
            continue
        if item["snapshot"]["kind"] == "bundle":
            card = team_proposal(root, item)
            name = card["params"]["agents"][0]["name"]
            routines = len(card["params"]["agents"][0]["routines"])
            body = f"我提议开通「{name}」" + (f"，连同 {routines} 项例行工作。" if routines else "。")
            cards.append(_message(root, team_proposal_card_id(item["id"]), from_owner=False, body=body,
                                  created=created, meta={"actionCard": card}))
            continue
        card = agent_proposal(root, item, can_decide=True)
        name = card["params"]["draft"]["name"]
        cards.append(_message(root, card["messageId"], from_owner=False, body=f"我提议新建 agent「{name}」。",
                              created=created, meta={"actionCard": {key: card[key] for key in _CARD_FIELDS}}))
    if not cards:
        return rows
    merged = sorted([*rows, *cards], key=lambda row: row["createdAt"])
    for index, row in enumerate(merged):
        if row.get("sequence") is None:
            row["sequence"] = merged[index - 1].get("sequence") or 0 if index else 0
    return merged


def find_agent_proposal(root: str, message_id_value: str, *, kind: str = "member") -> Optional[Dict[str, Any]]:
    """kind：member 找新建 agent 卡片，bundle 找开通单（团队）卡片。"""
    try:
        items = _assistant_member_proposals(root)
    except (ValueError, OSError):
        return None
    card_id = agent_proposal_card_id if kind == "member" else team_proposal_card_id
    return next((item for item in items if item["snapshot"]["kind"] == kind
                 and card_id(item["id"]) == message_id_value), None)


def pending_staff_proposals(root: str) -> List[Dict[str, Any]]:
    """新界面要批的专员提议：除了已经有自己核对页的（成员提交的例行工作、主人在新界面新建的例行工作）。"""
    from src.web import app_prefs
    from src.workflow.staff.approvals import StaffApprovals
    approvals = StaffApprovals(root)
    from_ui = app_prefs.ui_routine_proposals(root)
    rows = []
    for item in approvals.list():
        snapshot = item["snapshot"]
        if item.get("status") != "pending" or item["id"] in from_ui:
            continue
        if snapshot.get("kind") == "routine" and snapshot.get("initiator"):
            continue
        rows.append(item)
    return rows


def main_dm(root: str) -> Dict[str, Any]:
    agent = agents(root)[0]
    messages = main_messages(root, limit=1)
    last = messages[-1] if messages else None
    return {
        "channelId": dm_channel_id(agent["id"]),
        "with": {"type": "agent", "id": agent["id"], "name": agent["name"], "handle": agent["handle"]},
        "openedAt": agent["createdAt"],
        "lastMessage": None if last is None else {
            "id": last["id"], "body": last["body"][:400], "createdAt": last["createdAt"],
            "authorType": last["author"]["type"]},
        "unread": 0,
    }


def is_main_dm(root: str, channel_id: str) -> bool:
    return channel_id == dm_channel_id(main_agent_id(root))


def channel_members(root: str) -> List[Dict[str, str]]:
    return [{"type": "person", "id": owner_id(root)}, {"type": "agent", "id": main_agent_id(root)}]


def agent_groups(root: str) -> List[Dict[str, Any]]:
    """agent 分组：已登记、没退役的部门，成员换成界面上的 agent id。部门登记读不出来就抛 ValueError。"""
    from src.workflow.staff.departments import Departments
    from src.workflow.staff.registry import StaffRegistry
    return [{"id": item["id"], "name": item["name"],
             "agentIds": [member_agent_id(root, str(member)) for member in item.get("members") or []],
             "leadUserId": None, "backupUserId": None}
            for item in Departments(StaffRegistry(root)).list() if item.get("status") != "retired"]


def agent_detail(root: str, agent: Dict[str, Any]) -> Dict[str, Any]:
    """角色资料页。本月的 token 与件数来自账本和台账；预算比例没有对应的月度预算，固定为 0。"""
    return {**{key: agent[key] for key in ("id", "name", "handle", "role", "instructions", "model",
                                           "ownerUserId", "createdAt", "audienceMode", "canTalk",
                                           "seesDetails")},
            **{key: agent[key] for key in ("reportsToAgentId", "assistantKind") if key in agent},
            "appearance": agent.get("appearance"), "credentialId": None,
            "budgetUsedPercent": 0, **agent_activity(root, agent["id"]),
            "pendingApprovals": 0, "channels": []}


# ── 与专员的私聊：现有派活记录的另一种看法 ────────────────────────────────────
# 主人在这里发的每一条，都是交给这位专员的一件事（StaffConversations.submit）；
# 没有第二份对话记录，读到的消息全部由任务台账整理出来。

def member_for_channel(root: str, channel_id: str) -> Optional[str]:
    for member in _staff(root).get("members") or []:
        member_id = str(member.get("id") or "")
        if member_id and member.get("status") != "retired" \
                and dm_channel_id(member_agent_id(root, member_id)) == channel_id:
            return member_id
    return None


def member_conversation(root: str, member_id: str, viewer: Optional[str] = None, *,
                        codex_session: str | None = None) -> Dict[str, Any]:
    """viewer：看的人。None 是所有者，只看所有者自己交代的事；成员 id 只看那个成员发起的事。
    同一个 agent 的私聊，每个人看到的是自己和它之间的那一份。"""
    from src.workflow.staff.conversations import StaffConversations
    return StaffConversations(root).read(member_id, limit=50, initiator=viewer, codex_session=codex_session)


def _member_message(root: str, member_id: str, mid: str, *, from_owner: bool, body: str, created: str,
                    task_id: str, viewer: Optional[str] = None, number: int = 1,
                    codex_session: str | None = None, **extra: Any) -> Dict[str, Any]:
    agent = member_agent_id(root, member_id)
    person = viewer or owner_id(root)
    return {"id": mid, "channelId": staff_dm_channel_id(agent, codex_session), "threadId": None,
            "author": {"type": "person" if from_owner else "agent", "id": person if from_owner else agent},
            "body": body, "mentionedAgentIds": [], "agentRunId": None if from_owner else task_id,
            # Ledger timestamps have second precision. The timeline breaks same-second ties by sequence.
            "createdAt": created, "sequence": (number - 1) * 2 + (1 if from_owner else 2), **extra}


def member_owner_message(root: str, member_id: str, task: Dict[str, Any],
                         client_id: Optional[str] = None, viewer: Optional[str] = None) -> Dict[str, Any]:
    extra = {"clientId": client_id} if client_id else {}
    dispatch = (task.get("collaboration") or {}).get("dispatch") or {}
    documents = dispatch.get("codex_attachments") if dispatch.get("personal_codex_owner") and viewer is None else None
    if documents:
        extra["meta"] = {"artifacts": [{"id": item["id"], "version": item["version"], "title": item["name"]}
                                       for item in documents]}
    return _member_message(root, member_id, message_id(task["id"], "user"), from_owner=True,
                           body="" if documents and dispatch.get("codex_attachment_only") else str(task.get("prompt") or ""),
                           created=_iso(task.get("created")),
                           task_id=task["id"], viewer=viewer, codex_session=dispatch.get("codex_session"), **extra)


def staff_question(root: str, member_id: str, task: Dict[str, Any], item: Dict[str, Any],
                   carrier: str) -> Dict[str, Any]:
    """专员在这件事里问的问题（界面的 AgentQuestion）。carrier：带着它的那条 agent 消息。"""
    from src.workflow.staff.questions import state_of
    agent = member_agent_id(root, member_id)
    state = state_of(str(task.get("status") or ""), task.get("collaboration") or {}, item)
    asked = item.get("askedTo") or owner_id(root)
    view = {"id": item["id"], "agentId": agent, "channelId": dm_channel_id(agent),
            "threadId": message_id(task["id"], "user"), "messageId": carrier, "runId": task["id"],
            "text": item["text"], "choices": item.get("choices"), "requestedForUserId": asked,
            "status": "open" if state == "open" else "answered", "answer": item.get("answer"),
            "answeredByUserId": asked if state in {"answered", "dismissed"} else None,
            "answeredAt": _iso(item["answeredAt"]) if item.get("answeredAt") else None}
    if state == "withdrawn":
        view["withdrawn"] = True
    if state == "dismissed":
        view["dismissed"] = True
    return view


def _round_result(status: str, result: str, error: str) -> str:
    if status in {"done", "submitted"}:
        return result.strip() or "已完成，没有交回文字说明。"
    return "这件事没有完成" + (f"：{error.strip()}" if error.strip() else f"（状态：{status or '未知'}）。")


def _member_task_error(task: Dict[str, Any], error: str | None = None) -> str:
    error = str(task.get("error") or "") if error is None else error
    dispatch = (task.get("collaboration") or {}).get("dispatch") or {}
    if dispatch.get("personal_codex_owner"):
        # Older personal Codex failures stored Python's exception name in the task.
        error = error.removeprefix("专员执行失败：ValueError: ")
    return error


def _earlier_rounds(root: str, member_id: str, task: Dict[str, Any], asked: Dict[int, Dict[str, Any]],
                    viewer: Optional[str]) -> List[Dict[str, Any]]:
    """上一轮交回的结果和接着交代的话（回答问题、返工意见），让多轮的一件事在私聊里看得全。"""
    collaboration = task.get("collaboration") or {}
    dispatch = collaboration.get("dispatch") or {}
    personal_codex = bool(dispatch.get("personal_codex_owner"))
    messages = [m for m in collaboration.get("messages") or [] if isinstance(m, dict)]
    rows = []
    for number in range(1, int(collaboration.get("round") or 1)):
        ended = next((m for m in reversed(messages) if m.get("round") == number
                      and m.get("kind") in {"submitted", "failed", "interrupted", "cancelled"}), None)
        if ended is not None:
            carrier = message_id(task["id"], "assistant", 0 if personal_codex and number == 1 else number)
            extra = ({"meta": {"question": staff_question(root, member_id, task, asked[number], carrier)}}
                     if number in asked else {})
            result = str(ended.get("body") or "")
            error = _member_task_error(task, result) if personal_codex and ended["kind"] == "failed" else ""
            rows.append(_member_message(root, member_id, carrier, from_owner=False,
                                        body=_round_result(ended["kind"], result, error),
                                        created=_iso(ended.get("created")), task_id=task["id"], viewer=viewer,
                                        number=number, codex_session=dispatch.get("codex_session"), **extra))
        followup = next((m for m in messages if m.get("round") == number + 1 and m.get("kind") == "followup"), None)
        if followup is not None:
            item = asked.get(number)
            if item is not None and item.get("status") == "answered":
                body = str(item.get("answer") or "")
            elif item is not None and item.get("status") == "dismissed":
                body = "（跳过了这个问题）"
            else:
                body = str(followup.get("body") or "")
            rows.append(_member_message(root, member_id, message_id(task["id"], "user", number + 1), from_owner=True,
                                        body=body, created=_iso(followup.get("created")), task_id=task["id"],
                                        viewer=viewer, number=number + 1, codex_session=dispatch.get("codex_session")))
    return rows


def member_messages(root: str, member_id: str, conversation: Optional[Dict[str, Any]] = None, *,
                    before: str = "", limit: int = 100, viewer: Optional[str] = None,
                    codex_session: str | None = None) -> List[Dict[str, Any]]:
    """每件事：交代的话；每轮交回的结果，以及接着交代的话（回答问题、返工意见）。进行中的那一轮还没有结果。
    专员这一轮问了问题的，问题卡片跟在那一轮的结果上。"""
    from src.workflow.staff.conversations import codex_session_was_busy
    from src.workflow.staff.questions import recorded
    conversation = conversation or member_conversation(root, member_id, viewer, codex_session=codex_session)
    role = conversation.get("role") or {}
    rows: List[Dict[str, Any]] = []
    for task in reversed(conversation["tasks"]):          # 台账给的是新的在前
        collaboration = task.get("collaboration") or {}
        dispatch = collaboration.get("dispatch") or {}
        status = str(task.get("status") or "")
        original = member_owner_message(root, member_id, task, viewer=viewer)
        if viewer is None and dispatch.get("personal_codex_owner") and not role.get("project_binding"):
            # Live events can be missed while the app is closed. Rehydrate the original message's receipt.
            if status in ACTIVE_TASK or status == "done" or (
                    status == "failed" and codex_session_was_busy(str(task.get("error") or ""))):
                agent_id = member_agent_id(root, member_id)
                original["receipts"] = {"seenBy": [agent_id], "pickedBy": [agent_id],
                                        "handled": [{"agentId": agent_id, "runId": task["id"],
                                                     "status": "running" if status == "blocked" else status}]}
        rows.append(original)
        asked = {int(item["round"]): item for item in recorded(collaboration)
                 if isinstance(item.get("round"), int)}
        rows.extend(_earlier_rounds(root, member_id, task, asked, viewer))
        if status in ACTIVE_TASK:
            continue
        number = int(collaboration.get("round") or 1)
        personal_codex = bool(collaboration.get("dispatch", {}).get("personal_codex_owner"))
        carrier = message_id(task["id"], "assistant", number if personal_codex and number > 1 else 0)
        extra = ({"meta": {"question": staff_question(root, member_id, task, asked[number], carrier)}}
                 if number in asked else {})
        rows.append(_member_message(root, member_id, carrier, from_owner=False,
                                    body=_round_result(status, str(task.get("result") or ""), _member_task_error(task)),
                                    created=_iso(task.get("updated") or task.get("created")),
                                    task_id=task["id"], viewer=viewer, number=number,
                                    codex_session=dispatch.get("codex_session"), **extra))
    rows.sort(key=lambda row: (row["createdAt"], row["sequence"], row["id"]))
    if before:
        cutoff = _iso(before)
        rows = [row for row in rows if row["createdAt"] < cutoff]
    return rows[-max(1, min(int(limit), 400)):]


def member_runs(root: str, member_id: str, conversation: Optional[Dict[str, Any]] = None,
                viewer: Optional[str] = None, *, codex_session: str | None = None) -> List[Dict[str, Any]]:
    conversation = conversation or member_conversation(root, member_id, viewer, codex_session=codex_session)
    agent = member_agent_id(root, member_id)
    return [{"runId": task["id"], "agentId": agent, "channelId": staff_dm_channel_id(
                 agent, (task.get("collaboration") or {}).get("dispatch", {}).get("codex_session")),
             "threadId": message_id(task["id"], "user"), "triggerMessageId": message_id(task["id"], "user"),
             # 停下来等批准的也是在办（blocked），不是还没开始
             "status": "running" if task.get("status") in {"running", "blocked"} else "queued",
             "startedAt": _iso(task.get("created")), "createdAt": _iso(task.get("created"))}
            for task in conversation["tasks"] if task.get("status") in ACTIVE_TASK]


def member_dm(root: str, member_id: str, *, codex_session: str | None = None) -> Dict[str, Any]:
    agent = next(a for a in agents(root) if a["id"] == member_agent_id(root, member_id))
    return {"channelId": staff_dm_channel_id(agent["id"], codex_session),
            "with": {"type": "agent", "id": agent["id"], "name": agent["name"], "handle": agent["handle"],
                     **({"personalCodex": True} if agent.get("personalCodex") else {})},
            "openedAt": agent["createdAt"], "lastMessage": None, "unread": 0}


# ── 记忆、例行工作、技能、制品：现有记录的只读整理 ─────────────────────────────

def team_memory_view(root: str, item: Dict[str, Any], *, can_change: bool, owner: bool) -> Dict[str, Any]:
    """团队记忆（界面的 Memory）。归在主助理名下展示；文字都出自所有者。"""
    card = _owner_card(root)
    return {"id": item["id"], "agentId": main_agent_id(root), "kind": "fact", "text": item["text"],
            "source": "", "origin": {"by": "person", "name": card["name"], "channel": None,
                                     "at": _iso(item["createdAt"])},
            "uses": 0, "lastUsedAt": None, "pinned": False, "archived": bool(item.get("archived")),
            "lowTrust": False, "verified": True, "supersedes": item.get("supersedes"),
            "editedByUserId": item.get("editedBy"), "updatedAt": _iso(item["updatedAt"]),
            "removable": can_change}


def _memory(agent_id: str, row: Dict[str, Any], archived: bool) -> Dict[str, Any]:
    created = _iso(row.get("created_at"))
    return {"id": str(row["id"]), "agentId": agent_id, "kind": "fact", "text": str(row.get("content") or ""),
            "source": "", "uses": 0, "lastUsedAt": None, "pinned": False, "archived": archived,
            "lowTrust": False, "verified": True, "supersedes": None, "editedByUserId": None,
            "updatedAt": created, "removable": False}


def memories(root: str, agent_id: str) -> List[Dict[str, Any]]:
    """主助理记住的关于主人的事，连同主人归档的（归档的助理读不到）。记忆库不分类型也不记使用次数：
    类型统一报「事实」，次数为 0。专员没有自己的长期记忆。"""
    if agent_id != main_agent_id(root):
        return []
    from src.memory import assistant_profile
    return ([_memory(agent_id, row, False) for row in assistant_profile.list_memories(root)]
            + [_memory(agent_id, row, True) for row in assistant_profile.list_archived_memories(root)])


def set_memory_archived(root: str, memory_id: str, archived: bool) -> Optional[Dict[str, Any]]:
    """归档或恢复；没有这条（或它已经在目标一侧之外）返回 None。"""
    from src.memory import assistant_profile
    agent = main_agent_id(root)
    current = next((m for m in memories(root, agent) if m["id"] == memory_id), None)
    if current is None:
        return None
    if current["archived"] != archived and not assistant_profile.archive_memory(root, memory_id, archived):
        return None
    return {**current, "archived": archived}


def _trigger(expression: str, timezone_name: str, *, root: str = "", routine_id: str = "") -> Dict[str, Any]:
    """后端的排期写法：`once <时间>`、`at HH:MM`、`every …`、cron 或 `webhook`。说明文字就用原写法，不另编一句。"""
    if expression == "webhook":
        from src.workflow.staff.routine_hooks import HookDamaged, RoutineHooks
        try:
            hook = RoutineHooks(root).summary(routine_id)
        except (HookDamaged, OSError):
            hook = {"url": None, "signed": False, "methods": ["POST"]}
        return {"type": "webhook", **hook, "url": hook["url"] if owner_connection() else None}
    if expression.startswith("once "):
        return {"type": "once", "at": _iso(expression[5:].strip()), "timezone": timezone_name,
                "description": expression}
    cron = expression
    if expression.startswith("at ") and ":" in expression:
        hour, _, minute = expression[3:].strip().partition(":")
        cron = f"{int(minute)} {int(hour)} * * *" if hour.isdigit() and minute.isdigit() else ""
    elif expression.startswith("every "):
        cron = ""
    return {"type": "schedule", "phrase": expression, "rule": None, "cron": cron, "timezone": timezone_name,
            "description": expression}


def routines(root: str) -> List[Dict[str, Any]]:
    """已登记、未删除的例行工作，带上任务台账里它最近的运行。"""
    from datetime import timezone as tz
    from src.scheduling.routine_schedule import RoutineSchedule
    from src.workflow.staff.routines import Routines
    registry = Routines(root)
    rows = []
    claims = {}
    for item in registry.list():
        if item["retired"]:
            continue
        claims[item["id"]] = item["state"].get("task")
        creator_issue = registry.creator_issue(item)
        paused_reason = creator_issue.reason if creator_issue else None
        active = item["enabled"] and paused_reason is None
        try:
            upcoming = RoutineSchedule(item["schedule"], item["timezone"]).next(
                datetime.now(tz.utc), item["state"]["cursor"]) if active else None
        except (ValueError, KeyError, TypeError):
            upcoming = None
        agent = member_agent_id(root, str(item["member"]))
        rows.append({
            "id": item["id"], "name": item["name"], "agentId": agent, "prompt": item["prompt"],
            "target": {"type": "conversation", "channelId": dm_channel_id(agent), "threadId": None},
            "trigger": _trigger(str(item["schedule"]), str(item["timezone"]), root=root, routine_id=item["id"]),
            "active": active, "nextRunAt": _iso(upcoming.timestamp()) if upcoming else None,
            "createdAt": _iso(item.get("created_at")), "access": "read",
            "report": "always" if item.get("delivery") == "notify" else "when_new",
            "pausedReason": paused_reason, "failuresInRow": 0, "state": "active" if active else "paused",
            "waitingFor": None, "brain": {"kind": "model", "machineName": None},
            "health": {"ok": 0, "silent": 0, "failed": 0, "skipped": 0, "missed": 0, "total": 0},
            "canSeeDetails": True, "canManage": owner_connection(), "lastRun": None, "recentRuns": [],
            "usage": {"runs": 0, "tokens": 0, "costNanoUsd": 0, "billedTo": "api"}, "ownActions": [],
            **({"createdByUserId": None if paused_reason == "creator_left" else item["initiator"],
                "canTakeOver": bool(creator_issue and creator_issue.verified and owner_connection())}
               if "initiator" in item else
               {"createdByUserId": owner_id(root), "awaitingTakeoverResume": registry.awaiting_takeover_resume(item)}
               if item["state"].get("takeover") else {}),
        })
    rows.extend(_pending_routines(root, {row["id"] for row in rows}))
    history = routine_history(root)
    for row in rows:
        past = history.get(row["id"])
        if past:
            row.update(past)
            row["usage"]["runs"] = past["health"]["total"]
            last = past["lastRun"]
            if last["id"] == claims.get(row["id"]) and last["finishedAt"] is None:
                row["state"] = "running"
    return rows


def _pending_routines(root: str, known: Set[str]) -> List[Dict[str, Any]]:
    """还在等主人核对的新例行工作：列出来但不运行（state=waiting_person），核对通过后换成真的那一条（同一个 id）。"""
    from src.web import app_prefs
    from src.workflow.staff.approvals import StaffApprovals
    try:
        from_ui = app_prefs.ui_routine_proposals(root)
        pending = StaffApprovals(root).pending_routine_reviews() if from_ui else []
    except (OSError, ValueError):
        return []
    rows = []
    for item in pending:
        if item["id"] not in from_ui:
            continue
        snapshot = item["snapshot"]
        data = snapshot["data"]
        if snapshot.get("previous") or data["id"] in known:
            continue
        agent = member_agent_id(root, str(data["member"]))
        rows.append({
            "id": data["id"], "name": data["name"], "agentId": agent, "prompt": data["prompt"],
            "target": {"type": "conversation", "channelId": dm_channel_id(agent), "threadId": None},
            "trigger": _trigger(str(data["schedule"]), str(data["timezone"]), root=root, routine_id=data["id"]),
            "active": False, "nextRunAt": None, "createdAt": _iso(item.get("created_at")), "access": "read",
            "report": "always" if data.get("delivery") == "notify" else "when_new",
            "pausedReason": None, "failuresInRow": 0, "state": "waiting_person",
            "waitingFor": {"kind": "approval", "proposalId": item["id"]},
            "brain": {"kind": "model", "machineName": None},
            "health": {"ok": 0, "silent": 0, "failed": 0, "skipped": 0, "missed": 0, "total": 0},
            "canSeeDetails": True, "canManage": False, "lastRun": None, "recentRuns": [],
            "usage": {"runs": 0, "tokens": 0, "costNanoUsd": 0, "billedTo": "api"}, "ownActions": [],
        })
    return rows


def owner_connection() -> bool:
    """例行工作的启停与删除只在设了主人令牌的服务上开放（与 /api/staff/routines 的写入同一条规矩）。"""
    from src.web.auth import get_api_token
    return bool(get_api_token())


def control_routine(root: str, routine_id: str, *, enabled: Optional[bool] = None,
                    retire: bool = False) -> Optional[Dict[str, Any]]:
    """启用、停用或删除一条例行工作。界面合同不带版本号：以服务端此刻的版本提交，同时有人改过则由
    登记处拒绝（ValueError）。启用时登记处照常核对成员与岗位绑定。返回改后的那一条；删除后返回 None。"""
    from src.workflow.staff.routines import Routines
    registry = Routines(root)
    item = next((x for x in registry.list() if x["id"] == routine_id and not x["retired"]), None)
    if item is None:
        raise LookupError(routine_id)
    registry.control(routine_id, item["revision"], enabled=enabled, retire=retire)
    return None if retire else next((row for row in routines(root) if row["id"] == routine_id), None)


_SHOWN_SKILLS: Dict[tuple, str] = {}   # (家, 技能) → 最近一次给界面看过的版本；启用只认这个版本


def _skill(root: str, item: Dict[str, Any], created: str) -> Dict[str, Any]:
    revision = item.get("revision")
    return {"id": str(item["id"]), "name": str(item.get("name") or item["id"]),
            "description": str(item.get("description") or ""),
            "version": revision if type(revision) is int else 1, "source": item.get("source", "manual"), "sourceUrl": None,
            "defaultForNewAgents": False, "metadata": {}, "origin": "person",
            "ownerUserId": owner_id(root), "createdAt": created, "updatedAt": created,
            "enabled": bool(item.get("enabled"))}


def _personal_skills(root: str):
    from src.gateway.workspace_scope import GENERAL, current_workspace_scope
    from src.workflow.workbench.personal_skills import PersonalSkills
    return PersonalSkills(root) if current_workspace_scope() == GENERAL else None


def skills(root: str) -> List[Dict[str, Any]]:
    """主人的个人技能（只加载指令，不增加工具权限）。enabled 是主人核对过当前版本后才为真。"""
    store = _personal_skills(root)
    if store is None:
        return []
    created = _home_created(root)
    return [_skill(root, item, created) for item in store.list()["items"]]


def skill_detail(root: str, skill_id: str, *, owner_verified: bool = False) -> Optional[Dict[str, Any]]:
    """一条技能的正文。看过正文才算核对：这里记下给界面看的是哪个版本，启用时只认它。"""
    store = _personal_skills(root)
    if store is None:
        return None
    try:
        item = store.get(skill_id, preview=True)
    except (OSError, ValueError):
        return None
    if item.get("source") == "upload" and not owner_verified:
        raise PermissionError("审阅导入技能需要经过认证的所有者")
    _SHOWN_SKILLS[(root, skill_id)] = str(item["revision"])
    return _skill_detail(root, item)


def _skill_detail(root: str, item: Dict[str, Any]) -> Dict[str, Any]:
    row = _skill(root, item, _home_created(root))
    return {**{k: v for k, v in row.items() if k != "enabled"}, "body": item["instructions"], "files": [],
            "pending": None, "changes": []}


def _skill_store(root: str):
    store = _personal_skills(root)
    if store is None:
        raise ValueError("个人技能仅在私人助理范围管理")
    return store


def _new_skill_id(store, name: str) -> str:
    """技能 id 从名字来：英文名转成小写短横线，其它（如中文名）用名字的摘要；重名就加序号。"""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    if not base or not base[0].isalpha():
        base = "skill-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    existing = {str(item["id"]) for item in store.list()["items"]}
    candidate, number = base, 2
    while candidate in existing:
        candidate, number = f"{base}-{number}", number + 1
    return candidate


def create_skill(root: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """主人在界面上写的一条技能。存下时是未启用；因为正文就是主人自己写的，记作已核对，可以直接启用。"""
    unsupported = set(body) - {"name", "description", "body", "defaultForNewAgents", "personal"}
    if unsupported or body.get("defaultForNewAgents") not in (None, False):
        raise ValueError(f"这些选项这里还不支持：{sorted(unsupported) or ['defaultForNewAgents']}")
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("技能名称不能为空")
    store = _skill_store(root)
    skill_id = _new_skill_id(store, name.strip())
    store.save(skill_id, {"name": name, "description": body.get("description") or "",
                          "instructions": body.get("body") or "", "revision": None})
    detail = skill_detail(root, skill_id)
    if detail is None:
        raise ValueError("技能保存后读不出来")
    return detail


def import_skill(root: str, body: Dict[str, Any]) -> Dict[str, Any]:
    from src.workflow.members.registry import MemberRegistry
    from src.workflow.workbench.skill_import import SkillImportError, upload_draft

    if "url" in body or "forAgentId" in body:
        raise SkillImportError("本地技能仅支持上传 ZIP，需要审阅后手动启用",
                               status=409, code="skill.import_unsupported")
    if set(body) - {"zipBase64", "personal"} or "zipBase64" not in body:
        raise SkillImportError("需要 ZIP 文件及可选的个人范围")
    if "personal" in body and type(body["personal"]) is not bool:
        raise SkillImportError("personal 需要布尔值")

    store = _skill_store(root)
    # The client omits the scope before a single-person library has personal skills.
    if body.get("personal") is not True and (
        "personal" in body or MemberRegistry(root).snapshot()["members"] or store.list()["items"]
    ):
        raise SkillImportError("这里仅支持导入到个人技能，请选择个人范围",
                               status=409, code="skill.import_unsupported")
    draft = upload_draft(body["zipBase64"])
    if not draft["name"].strip():
        raise SkillImportError("技能名称不能为空")
    skill_id = _new_skill_id(store, draft["name"].strip())
    _SHOWN_SKILLS.pop((root, skill_id), None)
    item = store.save(skill_id, draft, uploaded=True, preview=True)
    # Preserve the separate detail review for this imported revision.
    return _skill_detail(root, item)


def update_skill(root: str, skill_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """导入的技能改过后重新审阅，主人自己写的技能沿用原启用状态。"""
    unsupported = set(patch) - {"description", "body", "defaultForNewAgents"}
    if unsupported or patch.get("defaultForNewAgents") not in (None, False):
        raise ValueError(f"这些选项这里还不支持：{sorted(unsupported) or ['defaultForNewAgents']}")
    store = _skill_store(root)
    try:
        current = store.get(skill_id, preview=True)
    except FileNotFoundError:
        return None
    uploaded = current.get("source") == "upload"
    if "description" not in patch and "body" not in patch:
        return _skill_detail(root, current) if uploaded else skill_detail(root, skill_id)
    if uploaded:
        _SHOWN_SKILLS.pop((root, skill_id), None)
    saved = store.save(skill_id, {"name": current["name"],
                                  "description": patch.get("description", current["description"]),
                                  "instructions": patch.get("body", current["instructions"]),
                                  "revision": current["revision"]},
                       uploaded=uploaded, preview=uploaded)
    if uploaded:
        return _skill_detail(root, saved)
    if current["enabled"]:
        store.set_enabled(skill_id, enabled=True, revision=saved["revision"])
    return skill_detail(root, skill_id)


def remove_skill(root: str, skill_id: str) -> bool:
    store = _skill_store(root)
    try:
        store.remove(skill_id)
    except FileNotFoundError:
        return False
    _SHOWN_SKILLS.pop((root, skill_id), None)
    return True


def set_main_skills(root: str, wanted: List[str], *, referenced: Optional[List[str]] = None,
                    owner_verified: bool = False) -> List[Dict[str, Any]]:
    """把主助理启用的个人技能改成 wanted。停用随时可以；启用只认主人在界面上看过正文的那个版本——
    没看过、或看过之后内容变了，都拒绝（SkillConflict），要主人重新打开核对。"""
    from src.workflow.workbench.personal_skills import SkillConflict
    store = _personal_skills(root)
    if store is None:
        raise ValueError("个人技能仅在私人助理范围管理")
    items = {str(item["id"]): item for item in store.list()["items"]}
    unknown = [skill_id for skill_id in (wanted if referenced is None else referenced) if skill_id not in items]
    if unknown:
        raise LookupError(unknown[0])
    changes = []
    for skill_id, item in items.items():
        enable = skill_id in wanted
        if enable == bool(item.get("enabled")):
            continue
        if item.get("source") == "upload" and not owner_verified:
            raise PermissionError("启停导入技能需要经过认证的所有者")
        revision = str(item["revision"])
        if enable and _SHOWN_SKILLS.get((root, skill_id)) != revision:
            raise SkillConflict("启用前请先打开这条技能核对正文")
        changes.append((skill_id, enable, revision))
    for skill_id, enable, revision in changes:
        store.set_enabled(skill_id, enabled=enable, revision=revision, owner_verified=owner_verified)
    return skills(root)


def member_drive(root: str, member_id: str, *, trash: bool = False):
    """成员自己的云盘（ADR-039 第 6 步「上传文件」）：放在他的个人空间里，和所有者上传的私有库同一套格式。

    个人空间的规矩一并适用：只认登记处的成员 id、不认符号链接；移出后保留 7 天再删，期间不重建。"""
    from src.agents.tools.artifact_trash import ArtifactTrash
    from src.agents.tools.artifacts import ArtifactStore
    from src.workflow.members import personal_space
    space = personal_space.space_root(root, member_id)
    return (ArtifactTrash if trash else ArtifactStore)(space, desktop_uploads=True)


def _artifact(root: str, meta: Dict[str, Any], *, desktop_upload: bool = False, uploads_of: str = "") -> Dict[str, Any]:
    """uploads_of：成员自己云盘里的文件，作者是他，他能删（ADR-039 第 6 步）。"""
    if uploads_of:
        desktop_upload = True
    if desktop_upload:
        author = {"type": "person", "id": uploads_of or owner_id(root)}
        channel_id = None
    else:
        agent_id = main_agent_id(root)
        author = {"type": "agent", "id": agent_id}
        channel_id = dm_channel_id(agent_id)
    private_kinds = EDITABLE_ARTIFACT_KINDS | {"file"}
    kind = str(meta["kind"]) if desktop_upload and meta.get("kind") in private_kinds else "html"
    row = {"id": str(meta["id"]), "kind": kind, "title": str(meta.get("title") or meta["id"]),
           "version": int(meta.get("pinned") or meta.get("version") or 1),
           "channelId": channel_id, "threadId": None, "createdBy": author,
           "updatedBy": author, "createdAt": _iso(meta.get("created_at")), "updatedAt": _iso(meta.get("updated_at")),
           "canEdit": desktop_upload and kind in EDITABLE_ARTIFACT_KINDS,
           "canDelete": bool(uploads_of) or owner_connection(), "canShare": False,
           "untrusted": True, "audience": {"kind": "workspace"}}
    if not desktop_upload:
        row["sharing"] = {"mode": "conversation", "userIds": [], "roleIds": []}
    return row


def trashed_artifact(root: str, meta: Dict[str, Any], deleted_at: datetime, purge_at: datetime, *,
                     desktop_upload: bool = False, uploads_of: str = "") -> Dict[str, Any]:
    return {**_artifact(root, meta, desktop_upload=desktop_upload, uploads_of=uploads_of),
            "deletedAt": deleted_at.isoformat(), "purgeAt": purge_at.isoformat()}


def artifacts(root: str, *, query: str = "", kinds: Optional[Set[str]] = None,
              include_uploads: bool = False, uploads_of: str = "") -> Dict[str, Any]:
    """uploads_of：成员看自己的云盘，只有他自己上传的，没有所有者和 agent 的。"""
    from src.agents.tools.artifacts import ArtifactStore
    supported = {"html", "file"} | EDITABLE_ARTIFACT_KINDS if include_uploads or uploads_of else {"html"}
    if kinds is not None and not (kinds & supported):
        return {"artifacts": [], "nextCursor": None, "counts": {}}
    needle = query.strip().lower()
    if uploads_of:
        rows = [_artifact(root, meta, uploads_of=uploads_of) for meta in member_drive(root, uploads_of).list()
                if isinstance(meta, dict) and meta.get("id")]
        rows.sort(key=lambda row: row["updatedAt"], reverse=True)
    else:
        rows = [_artifact(root, meta) for meta in ArtifactStore(root).list()
                if isinstance(meta, dict) and meta.get("id")]
    if include_uploads and not uploads_of:
        rows.extend(_artifact(root, meta, desktop_upload=True) for meta in ArtifactStore(root, desktop_uploads=True).list()
                    if isinstance(meta, dict) and meta.get("id"))
        rows.sort(key=lambda row: row["updatedAt"], reverse=True)
    if kinds is not None:
        rows = [row for row in rows if row["kind"] in kinds]
    if needle:
        rows = [row for row in rows if needle in row["title"].lower()]
    return {"artifacts": rows, "nextCursor": None, "counts": dict(Counter(row["kind"] for row in rows))}


def _artifact_content(shown: Dict[str, Any], html: str, version: int, *, versioned: bool) -> Dict[str, Any]:
    return {**shown, "shownVersion": version, "content": {"kind": "html", "html": html}, "versioned": versioned}


_UPLOADED_FILE_PREVIEW_BYTES = 32 * 1024


def uploaded_file_detail(root: str, meta: Dict[str, Any], snapshot: Dict[str, Any],
                         version: int, data: Optional[bytes], *, uploads_of: str = "") -> Dict[str, Any]:
    shown = _artifact(root, meta, desktop_upload=True, uploads_of=uploads_of)
    versioned = snapshot["content_type"] in TEXT_CONTENT_TYPES
    content = {"kind": "file", "name": snapshot["name"], "contentType": snapshot["content_type"],
               "size": snapshot["bytes"], "sha256": snapshot["sha256"]}
    if versioned and data is not None and len(data) <= _UPLOADED_FILE_PREVIEW_BYTES:
        content["text"] = data.decode("utf-8")
    return {**shown, "shownVersion": version, "content": content, "versioned": versioned,
            "canEdit": versioned and version == shown["version"]}


def artifact(root: str, artifact_id: str, version: Optional[int] = None, *,
             include_uploads: bool = False, uploads_of: str = "") -> Optional[Dict[str, Any]]:
    """uploads_of：只在这个成员自己的云盘里找，找不到就是没有（不落到所有者和 agent 的库）。"""
    from src.agents.tools.artifacts import ArtifactStore
    if include_uploads or uploads_of:
        uploads = member_drive(root, uploads_of) if uploads_of else ArtifactStore(root, desktop_uploads=True)
        meta = uploads.meta(artifact_id)
        if meta is None and uploads_of:
            return None
        if meta is not None:
            shown = _artifact(root, meta, desktop_upload=True, uploads_of=uploads_of)
            if shown["kind"] in EDITABLE_ARTIFACT_KINDS:
                wanted = shown["version"] if version is None else version
                if wanted not in {item["v"] for item in meta["versions"]}:
                    return None
                content = uploads.structured_content(artifact_id, wanted)
                if content is None:
                    return None
                if content["kind"] != shown["kind"]:
                    raise ValueError("制品版本格式不符")
                return _structured_artifact(shown, content, wanted)
            if shown["kind"] == "file":
                wanted = shown["version"] if version is None else version
                snapshot = uploads.uploaded_version(meta, wanted)
                if snapshot is None or not uploads.has_snapshot(artifact_id, wanted):
                    return None
                data = None
                size = int(snapshot["bytes"])
                if size <= _UPLOADED_FILE_PREVIEW_BYTES and snapshot["content_type"] in TEXT_CONTENT_TYPES:
                    data = uploads.uploaded_file(artifact_id, wanted, size, snapshot.get("sha256"))
                    if data is None:
                        return None
                return uploaded_file_detail(root, meta, snapshot, wanted, data, uploads_of=uploads_of)
            if version is not None and version != shown["version"]:
                return None
            html = uploads.html(artifact_id)
            return _artifact_content(shown, html, shown["version"], versioned=False) if html is not None else None
    store = ArtifactStore(root)
    meta = store.meta(artifact_id)
    if not meta:
        return None
    known_versions = {int(row["v"]) for row in store.versions(artifact_id)}
    if version is not None and version not in known_versions:
        return None
    html = store.html(artifact_id, version, strict=version is not None)
    if html is None:
        return None
    shown = _artifact(root, meta)
    wanted = shown["version"] if version is None else version
    return _artifact_content(shown, html, wanted, versioned=len(known_versions) > 1)


def _structured_artifact(shown: dict, content: dict, version: int) -> dict:
    return {**shown, "shownVersion": version, "content": content, "versioned": True}


def append_structured_artifact(root: str, artifact_id: str, base_version: int, content: dict,
                               note: str | None, title: str | None, *, uploads_of: str = "") -> dict:
    from src.agents.tools.artifacts import ArtifactStore
    from src.utils.home_maintenance import home_maintenance

    with home_maintenance(root):
        store = member_drive(root, uploads_of) if uploads_of else ArtifactStore(root, desktop_uploads=True)
        meta = store.append_structured(artifact_id, base_version, content, note, title)
    return _structured_artifact(_artifact(root, meta, desktop_upload=True, uploads_of=uploads_of), content,
                                meta["version"])


def upload_artifact(root: str, title: str, content: str | FileUpload | dict, *,
                    codex_dm_scope: str = "", uploads_of: str = "") -> Dict[str, Any]:
    from src.agents.tools.artifacts import ArtifactStore
    from src.utils.home_maintenance import home_maintenance
    from src.utils.state_dir import ensure_state_gitignore

    with home_maintenance(root):
        ensure_state_gitignore(root)
        store = member_drive(root, uploads_of) if uploads_of else ArtifactStore(root, desktop_uploads=True)
        if isinstance(content, dict):
            meta = store.publish_structured(title, content)
            return _structured_artifact(_artifact(root, meta, desktop_upload=True, uploads_of=uploads_of), content,
                                        meta["version"])
        if isinstance(content, FileUpload):
            options = {"codex_dm_scope": codex_dm_scope} if codex_dm_scope else {}
            meta = store.publish_file(title, content.name, content.content_type, content.data, **options)
            return uploaded_file_detail(root, meta, meta, 1, content.data, uploads_of=uploads_of)
        meta = store.publish_new(title, content)
    return _artifact_content(_artifact(root, meta, desktop_upload=True, uploads_of=uploads_of), content, 1,
                             versioned=False)


# ── 角色资料页 ────────────────────────────────────────────────────────────────

def _member_of(root: str, agent_id: str) -> Optional[Dict[str, Any]]:
    return next((m for m in _staff(root).get("members") or []
                 if member_agent_id(root, str(m.get("id"))) == agent_id), None)


def agent_brain(root: str, agent: Dict[str, Any], *, can_manage: bool = False) -> Dict[str, Any]:
    """Return the agent model and whether the owner can choose it here."""
    from src.workflow.desktop_setup import enabled

    engine = agent.get("brain", {}).get("kind", "model")
    model = agent["model"] or None
    effective = model
    options = []
    default = None
    can_edit = can_manage and enabled() and agent["id"] == main_agent_id(root)
    if engine == "codex":
        from src.agents.external_workers import personal_codex_status
        ready = personal_codex_status() == "ready"
    else:
        ready = model_connected()
    if can_edit:
        from src.llm import desktop_models
        from src.llm.providers import chat_target
        from src.web import app_credentials

        catalog = app_credentials.models(root)
        options = [{"value": row["id"], "label": row["label"]}
                   for row in catalog["models"] if row.get("available")]
        default = catalog["defaultModel"] or None
        selected = desktop_models.assigned(model)
        if selected:
            ready = chat_target(selected) is not None
            effective = selected if ready else None
        elif ready:
            effective = default
    return {"agentId": agent["id"], "brain": engine, "model": model,
            "effectiveModel": effective, "fallback": False, "extraUsage": False, "computer": None,
            "options": [{"kind": engine, "available": ready, "models": options, "defaultModel": default}],
            "machines": [], "canEdit": can_edit, "account": None, "effort": None, "speed": "standard",
            "accounts": [], "canManageAccounts": False, "accountsSupported": False, "onlyOwner": False,
            "canUsePlans": False, "planConnectionsAvailable": False, "ownSignIn": False, "ownUsage": {}}


def agent_access(root: str, agent_id: str) -> Dict[str, Any]:
    """专员能用的工具，来自它岗位的授权登记（只读）。主助理的工具由会话装配与能力档案决定，
    不在登记表里，这里不列。"""
    member = _member_of(root, agent_id)
    if member is None:
        return {"all": False, "builtins": [], "connectors": []}
    role = next((r for r in _staff(root).get("roles") or [] if r.get("id") == member.get("role")), None) or {}
    grants = role.get("grants") or {}
    if grants.get("full") is True:       # 完整能力：和主助理同一套工具，登记里不逐个列
        return {"all": True, "builtins": [], "connectors": []}
    read_only = set(grants.get("operations") or []) <= {"read"}
    scope = f"role:{role.get('id') or ''}"
    tools = [{"name": str(name), "label": str(name), "description": "", "readOnly": read_only,
              "connectionId": None, "scope": scope, "sensitive": not read_only, "state": "inherited"}
             for name in grants.get("tools") or []]
    if not tools:
        return {"all": False, "builtins": [], "connectors": []}
    return {"all": False, "connectors": [],
            "builtins": [{"scope": scope, "label": f"岗位「{role.get('title') or role.get('id')}」的授权",
                          "state": "granted", "tools": tools}]}


# ── 运行记录与用量：来自任务台账和模型用量账本 ────────────────────────────────

_RUN_STATUS = {"queued": "queued", "running": "running", "blocked": "running", "done": "done"}


def _staff_tasks(root: str) -> List[Any]:
    """专员名下的任务，新的在前。台账读不全时照样返回读到的部分——这里只做展示，不据此下结论。"""
    from src.workflow.tasks.tasks import TaskLedger, is_private_channel_draft, is_private_managed_codex
    tasks = [task for task in TaskLedger(root).list(limit=500)
             if (task.collaboration or {}).get("dispatch", {}).get("source") == "staff"
             and (task.collaboration or {}).get("dispatch", {}).get("member")
             and not is_private_channel_draft(task) and not is_private_managed_codex(task)]
    return sorted(tasks, key=lambda task: (task.created, task.id), reverse=True)


def _task_run(root: str, task: Any) -> Dict[str, Any]:
    dispatch = task.collaboration["dispatch"]
    agent = member_agent_id(root, str(dispatch["member"]))
    active = task.status in ACTIVE_TASK
    return {"id": task.id, "agentId": agent, "channelId": dm_channel_id(agent),
            "threadId": message_id(task.id, "user"), "trigger": "routine" if dispatch.get("routine") else "mention",
            "status": _RUN_STATUS.get(task.status, "failed"), "error": str(task.error or "") or None,
            "what": str(task.prompt or "")[:300], "turns": int(task.collaboration.get("round") or 1),
            "inputTokens": 0, "outputTokens": 0,     # 账本按天按专员记，不到单件任务
            "createdAt": _iso(task.created), "finishedAt": None if active else _iso(task.updated or task.created)}


def runs(root: str, *, agent_id: str = "", limit: int = 50) -> List[Dict[str, Any]]:
    """专员做过的事。主助理的回合不在任务台账里，这里不列。"""
    rows = [_task_run(root, task) for task in _staff_tasks(root)]
    if agent_id:
        rows = [row for row in rows if row["agentId"] == agent_id]
    return rows[:max(1, min(int(limit), 200))]


def running_staff(root: str, viewer: Optional[str]) -> Set[str]:
    """团队页只显示调用人自己发起、此刻在执行的专员任务。"""
    from src.workflow.staff.initiators import initiator_of

    running = set()
    for task in _staff_tasks(root):
        if task.kind != "delegation" or task.status != "running":
            continue
        try:
            initiator = initiator_of(task)
        except ValueError:
            continue
        if (initiator.id if initiator else None) == viewer:
            running.add(task.collaboration["dispatch"]["member"])
    return running


def _month_days() -> List[Any]:
    from datetime import date, timedelta
    today = date.today()          # 与用量账本记账用的同一个「今天」（本机日期）
    return [date(today.year, today.month, 1) + timedelta(days=offset) for offset in range(today.day)]


def month_usage(root: str) -> Dict[str, Dict[str, int]]:
    """本月每个角色的模型调用：专员按账本里的来源归到本人；其余（主要聊天、定时与巡视）归主助理。"""
    from src.llm.usage_ledger import day_usage
    members = {str(m.get("id")): member_agent_id(root, str(m.get("id"))) for m in _staff(root).get("members") or []}
    main = main_agent_id(root)
    totals: Dict[str, Dict[str, int]] = {}
    for day in _month_days():
        for source, bucket in day_usage(day).items():
            parts = str(source).split(":")
            agent = members.get(parts[3]) if parts[0] == "staff" and len(parts) == 5 else None
            if parts[0] == "staff" and agent is None:
                continue                      # 已不在名册里的专员：不混进别人名下
            row = totals.setdefault(agent or main, {"calls": 0, "input": 0, "output": 0})
            row["calls"] += int(bucket.get("calls", 0) or 0)
            row["input"] += int(bucket.get("prompt", 0) or 0)
            row["output"] += int(bucket.get("completion", 0) or 0)
    return totals


def usage(root: str) -> List[Dict[str, Any]]:
    """用量页。费用按所有者给模型填的价格折算（没填价格的模型不算钱，见 workflow/usage_month）。"""
    from src.workflow.usage_month import MAIN, entries, month_start
    totals = month_usage(root)
    members = {str(m.get("id")): member_agent_id(root, str(m.get("id"))) for m in _staff(root).get("members") or []}
    costs: Dict[str, float] = {}
    for entry in entries(root, month_start()):
        agent = main_agent_id(root) if entry.agent == MAIN else members.get(entry.agent)
        if agent:
            costs[agent] = costs.get(agent, 0.0) + entry.cost
    return [{"agentId": agent["id"], "handle": agent["handle"], "calls": totals[agent["id"]]["calls"],
             "inputTokens": totals[agent["id"]]["input"], "outputTokens": totals[agent["id"]]["output"],
             "costUsd": round(costs.get(agent["id"], 0.0), 6)} for agent in agents(root) if agent["id"] in totals]


def agent_activity(root: str, agent_id: str) -> Dict[str, Any]:
    """角色资料页的本月数字：token 来自用量账本，件数来自任务台账（只有专员有）。"""
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    mine = [run for run in runs(root, agent_id=agent_id, limit=200) if run["createdAt"].startswith(month)]
    by_day: Dict[int, Dict[str, int]] = {}
    for run in mine:
        row = by_day.setdefault(int(run["createdAt"][8:10]), {"runs": 0, "failed": 0})
        row["runs"] += 1
        row["failed"] += run["status"] == "failed"
    used = month_usage(root).get(agent_id, {"input": 0, "output": 0})
    return {"tokensThisMonth": used["input"] + used["output"], "runsThisMonth": len(mine),
            "failuresThisMonth": sum(run["status"] == "failed" for run in mine),
            "runsByDay": [{"day": day, **row} for day, row in sorted(by_day.items())]}


_ROUTINE_RUN = {"queued": "queued", "running": "running", "blocked": "waiting", "waiting": "waiting",
                "done": "reported", "failed": "failed", "interrupted": "failed", "cancelled": "canceled"}
_ROUTINE_BRAIN = {"vortocode": "model", "claude": "claude_code", "codex": "codex", "opencode": "opencode"}


def _routine_run_rows(root: str, routine_id: Optional[str] = None):
    """Base the view on retained task records, not schedule slots or reconstructed executions."""
    from src.workflow.staff.executions import execution_projection
    from src.workflow.staff.registry import StaffRegistry
    members = set()
    if owner_connection():
        try:
            members = {row["id"] for row in StaffRegistry(root).members() if row["status"] != "retired"}
        except (OSError, ValueError):
            pass  # Preserve saved results when the roster is unavailable, with no conversation links.
    for task in _staff_tasks(root):
        dispatch = task.collaboration["dispatch"]
        routine = dispatch.get("routine")
        key = routine.get("id") if isinstance(routine, dict) else None
        status = _ROUTINE_RUN.get(task.status)
        if task.kind != "delegation" or not isinstance(key, str) or not key or not status:
            continue
        if routine_id is not None and key != routine_id:
            continue
        active = status in {"queued", "running", "waiting"}
        observed = execution_projection(task)
        backend = (observed["snapshot"]["ref"]["backend_id"]
                   if observed and observed["round"] == task.collaboration.get("round") else None)
        link = None
        member = str(dispatch["member"])
        # The owner's role DM and a member's private role DM are different conversations.
        if status == "reported" and task.result and dispatch.get("initiator") is None and member in members:
            agent = member_agent_id(root, member)
            link = {"channelId": dm_channel_id(agent), "threadId": None,
                    "messageId": message_id(task.id, "assistant")}
        yield key, {"id": task.id, "at": _iso(task.created), "status": status, "code": None,
                    "summary": str(task.result or task.error or "")[:200], "brain": _ROUTINE_BRAIN.get(backend),
                    "link": link, "finishedAt": None if active else _iso(task.updated or task.created)}


def routine_runs(root: str, routine_id: str) -> Optional[List[Dict[str, Any]]]:
    """Last 30 retained runs, or None when the requested routine is not on the owner's list."""
    from itertools import islice
    from src.workflow.staff.routines import Routines
    definitions = {item["id"]: item for item in Routines(root).list()}
    record = definitions.get(routine_id)
    if record is not None:
        if record["retired"]:
            return None
        return [row for _, row in islice(_routine_run_rows(root, routine_id), 30)]
    return [] if any(item["id"] == routine_id for item in _pending_routines(root, set(definitions))) else None


def routine_history(root: str) -> Dict[str, Dict[str, Any]]:
    """用台账投影最近 14 次运行，并统计最近七天内的已结束运行。"""
    history: Dict[str, List[Dict[str, Any]]] = {}
    for routine_id, run in _routine_run_rows(root):
        history.setdefault(routine_id, []).append(run)
    now = datetime.now(timezone.utc)
    start = _iso((now - timedelta(days=7)).timestamp())
    end = _iso(now.timestamp())
    out = {}
    for routine_id, rows in history.items():
        finished = [row for row in rows if row["finishedAt"] and row["status"] != "canceled"]
        recent = [row for row in finished if start <= row["at"] <= end]
        streak = 0
        for row in finished:
            if row["status"] != "failed":
                break
            streak += 1
        out[routine_id] = {
            "lastRun": rows[0], "recentRuns": rows[:14], "failuresInRow": streak,
            "health": {"ok": sum(row["status"] == "reported" for row in recent), "silent": 0,
                       "failed": sum(row["status"] == "failed" for row in recent), "skipped": 0, "missed": 0,
                       "total": len(recent)}}
    return out
