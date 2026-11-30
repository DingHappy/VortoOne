"""成员的登录会话在网页这一层怎么算数。

主人令牌过了鉴权就能用全部接口——那些接口都是按「调用的人是所有者」写的。成员的会话因此**不能**
走同一条路，只认两张表：

- ``MEMBER_ROUTES``：进处理函数。往这里加一条之前，那个接口必须已经会分辨是谁在调（用
  ``principal``）并按这个人的权限做事，或者它的回答里本来就没有所有者的数据。
- ``empty_answer``（表 ``_EMPTY_ANSWERS``）：对成员一律回一个固定的空结构，**不进处理函数**。所有者的记忆、例行、技能、
  制品、通知、用量、审批这些归这里——界面拿到合法的空列表，所有者的数据不可能从这条路漏出去。

两张表之外一律 403。

- 成员会话用自己的 Cookie（``MEMBER_COOKIE``），与主人令牌的 Cookie 不同名；这里的任何凭据都
  不会让 ``auth._token_ok`` 通过。
- 同一个请求既带了主人令牌又带了成员 Cookie 时，算所有者（中间件先认主人令牌）。
- 成员会话靠 Cookie，所以写操作必须从本服务自己的页面发出（来源检查）。
- 没配置主人令牌的服务不认成员会话：那种服务上人人都是所有者，分不清谁是谁。
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional, Tuple

from src.agents.principal import MEMBER, OWNER, Principal
from src.workflow.members.channels import CHANNEL_CATEGORY_ID_PATTERN, TEAM_CHANNEL_ID_PATTERN

MEMBER_COOKIE = "vortoone_member"
_MAX_AGE = 30 * 24 * 3600
_ORG = r"/api/app/organizations/[^/]+"
_TEAM_CHANNEL = _ORG + r"/channels/" + TEAM_CHANNEL_ID_PATTERN
_CATEGORIES = _ORG + r"/channel-categories"
_CATEGORY = _CATEGORIES + r"/" + CHANNEL_CATEGORY_ID_PATTERN

# （方法，路径）——成员会话算数的全部接口。每一条的处理函数都用 principal() 分辨调用人。
MEMBER_ROUTES: Tuple[Tuple[str, "re.Pattern[str]"], ...] = tuple((method, re.compile(pattern + r"\Z")) for method, pattern in (
    ("GET", _ORG + r"/usage/people/[^/]+"),                # 成员只看自己的（占上限的百分比），处理函数核对
    ("POST", _ORG + r"/usage/limits/request"),             # 成员申请这个月加额度
    ("POST", _ORG + r"/artifacts/blk_[a-f0-9]{32}/reply"),     # 频道卡片上回复：按卡片所在频道核对
    ("GET", _ORG + r"/refs/[^/]+"),                      # 编号小标签：按看板、频道各自的可见性核对，制品只给所有者
    ("GET", r"/api/app/me"),
    ("GET", r"/api/app/account/deletion"),               # 注销自己的账号：先看会怎样，再要验证码、注销、恢复
    ("POST", r"/api/app/account/deletion/code"),
    ("DELETE", r"/api/app/account"),
    ("POST", r"/api/app/account/email"),                  # 改自己的登录邮箱
    ("DELETE", r"/api/app/account/deletion"),
    ("GET", r"/api/app/me/unread"),                        # 本人可见的工作区未读汇总
    ("POST", r"/api/app/feedback"),                       # 成员只提交文字，收件箱仅所有者可读
    ("POST", _ORG + r"/admin-asks"),                       # 成员只提交申请，所有者另行决定
    ("PATCH", r"/api/app/me"),                            # 只改调用人自己的界面语言
    ("POST", r"/api/app/me/password"),                    # 本人最近凭密码登录的会话
    ("PUT", r"/api/app/me/work-area"),                    # 本人引导里的可选填写项
    ("PATCH", _ORG + r"/me"),                             # 只改调用人在这个空间的用户名和时区
    # 侧栏怎么摆：每个人各存各的（web/app_prefs.py），不涉及别人的数据
    ("PUT", _ORG + r"/me/(?:activity|start|chat)"),
    ("GET", _ORG + r"/me/sidebar(?:/order|/tools|/view)?"),
    ("PUT", _ORG + r"/me/sidebar(?:/order|/tools|/view)?"),
    ("PATCH", _ORG + r"/me/sidebar"),
    ("PUT", _ORG + r"/me/status"),
    ("GET", _ORG + r"/notification-prefs"),
    ("PUT", _ORG + r"/notification-prefs"),                # 成员改自己的手机推送设置（ADR-033），只写他自己的
    # 收件箱：成员只读写他自己的那一份（ADR-032，web/app_notice_inbox.py 按调用人分流）
    ("GET", _ORG + r"/notifications"),
    ("GET", _ORG + r"/notifications/count"),
    ("POST", _ORG + r"/notifications/[^/]+/(?:read|done|snooze)"),
    ("POST", _ORG + r"/notifications/(?:read-all|done-all)"),
    ("GET", _ORG + r"/github-app"),                        # 成员只看当前安装功能是否可用
    ("PUT", _ORG + r"/me/avatar"),
    ("DELETE", _ORG + r"/me/avatar"),
    ("GET", _ORG + r"/people/[^/]+/avatar"),
    ("GET", _ORG + r"/me/issues-view"),
    ("PUT", _ORG + r"/me/issues-view"),
    # 私人日程按调用人隔离，任务截止日期沿用看板的可见范围。
    ("GET", _ORG + r"/calendar"),
    # 频道里 agent 发的投票、选择卡：按卡片所在频道判定（见 channels.TeamChannels._card）
    ("GET", _ORG + r"/artifacts/blk_[a-f0-9]{32}"),
    ("GET", _ORG + r"/polls/blk_[a-f0-9]{32}"),
    ("PUT", _ORG + r"/polls/blk_[a-f0-9]{32}/vote"),
    ("GET", _ORG + r"/choices/blk_[a-f0-9]{32}"),
    ("POST", _ORG + r"/choices/blk_[a-f0-9]{32}/answer"),
    ("POST", _ORG + r"/calendar/events"),
    ("PATCH", _ORG + r"/calendar/events/[^/]+"),
    ("DELETE", _ORG + r"/calendar/events/[^/]+"),
    ("GET", _ORG + r"/wiki/(?:graph|reads|search|pages(?:/[^/]+(?:/history|/versions/[^/]+)?)?)"),
    ("POST", _ORG + r"/wiki/import"),
    ("POST", _ORG + r"/wiki/pages"),
    ("PUT", _ORG + r"/wiki/pages/[^/]+"),
    ("DELETE", _ORG + r"/wiki/pages/[^/]+"),
    ("POST", _ORG + r"/wiki/pages/[^/]+/(?:append|rename|move|lock|pin|context)"),
    ("POST", _ORG + r"/wiki/(?:bulk/delete|trash/restore)"),
    ("PUT", _ORG + r"/wiki/bulk/agents"),
    # 任务看板：处理函数按可见范围和「编辑资料」「派活」判断（web/app_board.py）
    ("GET", _ORG + r"/search"),                           # 频道按本人已加入的、卡片按本人可见的


    ("POST", _ORG + r"/questions/[^/]+/(answer|dismiss)"),  # 只认被问的那个人


    ("GET", _ORG + r"/team-memories"),                    # 所有 agent 都读的那一份
    ("PATCH", _ORG + r"/memories/[^/]+"),                 # 只有团队记忆，处理函数里按权限核对


    ("GET", _ORG + r"/approvals"),                        # 只在替所有者代批时有内容
    ("GET", _ORG + r"/approvals/[^/]+"),
    ("POST", _ORG + r"/approvals/[^/]+/(approve|refuse)"),
    ("POST", _ORG + r"/approvals/decide"),
    ("GET", _ORG + r"/me/approval-cover"),
    ("PUT", _ORG + r"/me/approval-cover"),                # 成员这边如实拒绝
    ("DELETE", _ORG + r"/approval-covers/[^/]+"),


    ("GET", _ORG + r"/me/memory-candidates"),             # 他自己私人助理提的记忆候选（只看自己那一份）
    ("POST", _ORG + r"/me/memory-candidates/[^/]+"),
    ("GET", _ORG + r"/me/assistant-trust"),               # 他自己私人助理的授权档位（ADR-032 A6）
    ("PUT", _ORG + r"/me/assistant-trust"),
    ("GET", _ORG + r"/me/phones"),                        # 他自己的手机（ADR-033），只读写他自己那一本
    ("POST", _ORG + r"/me/phones/pairing"),
    ("POST", _ORG + r"/me/phones/pairings/[^/]+"),
    ("DELETE", _ORG + r"/me/phones/[^/]+"),
    ("GET", _ORG + r"/me/right-hand-approvals"),          # 关着的状态，成员也照实给
    ("PUT", _ORG + r"/me/right-hand-approvals"),


    ("GET", _ORG + r"/agent-groups"),                     # 部门名单，不含所有者的资料
    ("GET", _ORG + r"/issues"),
    ("POST", _ORG + r"/issues"),
    ("GET", _ORG + r"/issues/by-number/[^/]+"),
    ("PATCH", _ORG + r"/issues/[^/]+"),
    ("DELETE", _ORG + r"/issues/[^/]+"),
    ("POST", _ORG + r"/issues/[^/]+/(?:share|comments|ask-agent|conversation)"),
    ("PUT", _ORG + r"/issues/[^/]+/(?:audience|criteria/[^/]+)"),
    ("GET", _ORG + r"/issues/[^/]+/activity"),
    ("GET", _ORG + r"/issue-(?:columns|projects)"),
    ("POST", _ORG + r"/issue-(?:columns|projects)"),
    ("PATCH", _ORG + r"/issue-(?:columns|projects)/[^/]+"),
    ("DELETE", _ORG + r"/issue-(?:columns|projects)/[^/]+"),
    # GIF：搜索和取图（团队频道里发 GIF 用）；密钥只有所有者能管
    ("GET", _ORG + r"/gifs"),
    ("GET", _ORG + r"/gifs/[A-Za-z0-9]+/media"),
    # 语音消息：问能不能发、听录音（看得到那个对话才行）、在团队频道里发；服务商和 Key 只有所有者能管
    ("GET", _ORG + r"/voice/allowed"),
    ("GET", _ORG + r"/voice/[A-Za-z0-9_-]+/audio"),
    ("POST", _TEAM_CHANNEL + r"/voice"),
    ("GET", _ORG + r"/mail/providers"),
    ("GET", r"/api/app/device-accounts"),                # 仅列本次会话的账号
    ("POST", r"/api/app/device-accounts/sign-out"),       # 只作废调用人自己的会话
    ("POST", r"/api/app/device-accounts/switch"),         # 一个浏览器只登一个账号：只回「没有可切换的」
    ("POST", r"/api/app/phone-sign-in"),                  # 只给调用人自己开一次性登录
    ("GET", _ORG + r"/roles"),
    ("GET", _ORG + r"/vault(?:/items/[^/]+)?"),
    ("POST", _ORG + r"/vault/(?:import|items|keys)"),
    ("PATCH", _ORG + r"/vault/items/[^/]+"),
    ("DELETE", _ORG + r"/vault/items/[^/]+"),
    ("GET", _ORG + r"/proposals"),                        # 自己让 agent 提的团队背景修改，可以请所有者看看
    ("POST", _ORG + r"/proposals/[^/]+/ask"),
    ("GET", _ORG + r"/routines/proposals"),
    ("POST", _ORG + r"/routines/proposals"),
    ("GET", _ORG + r"/members"),
    ("GET", _ORG + r"/invitations"),
    ("POST", _ORG + r"/invitations"),
    ("DELETE", _ORG + r"/invitations/[^/]+"),
    ("GET", _ORG + r"/invitations/all"),
    ("POST", _ORG + r"/invitations/batch"),
    ("PATCH", _ORG + r"/invitations/[^/]+"),
    ("GET", _ORG + r"/join-requests/mine"),
    ("POST", _ORG + r"/join-requests/suggest"),
    ("DELETE", _ORG + r"/join-requests/[^/]+"),            # 只能撤回自己的建议
    ("POST", _ORG + r"/members/[^/]+/password-link"),
    # 成员和 agent：只列他用得了的 agent，私聊里只有他自己发起的事（web/app_members.py）
    ("GET", _ORG + r"/agents"),
    ("GET", _ORG + r"/team"),
    ("GET", _ORG + r"/agents/[^/]+"),
    ("GET", _ORG + r"/agents/[^/]+/(?:browser(?:/handoff)?|desktop)"),
    # 等连接电脑线的几样：成员读到的也是如实的「没有」（这台没有电脑、没有 GitHub、没有密钥申请）
    ("GET", _ORG + r"/agents/[^/]+/[^/]+/control"),          # 路由只认 browser、desktop
    ("GET", _ORG + r"/agents/[^/]+/desktop/picture"),
    ("POST", _ORG + r"/agents/[^/]+/(?:browser/(?:open|stop|restart)|browser-profile/request)"),
    ("PUT", _ORG + r"/agents/[^/]+/(?:browser|computer/target)"),
    ("GET", _ORG + r"/github/repositories"),
    ("GET", _ORG + r"/webhooks/[^/]+"),                      # 路由只认 github、sentry
    ("GET", _ORG + r"/secret-requests/[^/]+"),
    ("POST", _ORG + r"/secret-requests/[^/]+/(?:decline|deliver|vault)"),
    ("POST", _ORG + r"/vault/connections(?:/[^/]+/sync)?"),
    ("PATCH", _ORG + r"/vault/connections/[^/]+"),
    ("DELETE", _ORG + r"/vault/connections/[^/]+"),
    ("POST", r"/api/app/push/(?:devices(?:/forget)?|stale)"),
    ("GET", _ORG + r"/agents/[^/]+/member-action-levels"),
    ("PUT", _ORG + r"/agents/[^/]+/member-action-levels/[^/]+"),
    ("GET", _ORG + r"/agents/[^/]+/member-policy"),
    ("PUT", _ORG + r"/agents/[^/]+/member-policy"),
    ("GET", _ORG + r"/agent-status"),
    ("GET", _ORG + r"/ai-status"),
    ("GET", _ORG + r"/dms"),
    ("POST", _ORG + r"/dms"),
    ("POST", _ORG + r"/channels/pd_[a-f0-9]{32}/read"),
    ("GET", _ORG + r"/channels/pd_[a-f0-9]{32}/reads"),
    ("GET", _ORG + r"/channels/[^/]+/members"),
    ("GET", _ORG + r"/channels/[^/]+/messages"),
    ("POST", _ORG + r"/channels/[^/]+/messages"),
    ("GET", _ORG + r"/channels/[^/]+/active-runs"),
    ("GET", _ORG + r"/channels/[^/]+/pins"),
    ("GET", _ORG + r"/channels/[^/]+/threads"),
    ("GET", _ORG + r"/channels"),
    ("POST", _ORG + r"/channels"),
    ("GET", _ORG + r"/archived-channels"),
    ("GET", _CATEGORIES),
    ("POST", _CATEGORIES),
    ("PATCH", _CATEGORY),
    ("DELETE", _CATEGORY),
    ("PUT", _CATEGORY + r"/place"),
    ("PUT", _TEAM_CHANNEL + r"/place"),
    ("PATCH", _TEAM_CHANNEL),
    ("DELETE", _TEAM_CHANNEL),
    ("POST", _TEAM_CHANNEL + r"/(?:join|leave|read|unarchive|members|recommendation)"),
    ("POST", _TEAM_CHANNEL + r"/recommendation/confirm"),
    ("PUT", _TEAM_CHANNEL + r"/mute"),
    ("DELETE", _TEAM_CHANNEL + r"/mute"),
    ("DELETE", _TEAM_CHANNEL + r"/members/people/[^/]+"),
    ("GET", _TEAM_CHANNEL + r"/(?:board|card|roster|permissions)"),
    ("GET", _TEAM_CHANNEL + r"/messages/[^/]+/task"),
    ("POST", _TEAM_CHANNEL + r"/messages/[^/]+/task"),
    ("GET", _TEAM_CHANNEL + r"/(?:follow-ups|consultations|consultations/[^/]+)"),   # 读得了这个频道才回空列表
    ("PUT", _TEAM_CHANNEL + r"/permissions"),
    ("POST", _TEAM_CHANNEL + r"/pins/[^/]+"),
    ("DELETE", _TEAM_CHANNEL + r"/pins/[^/]+"),
    ("GET", _ORG + r"/messages/[^/]+/card"),
    ("GET", _ORG + r"/messages/[^/]+/reactions"),
    ("POST", _ORG + r"/messages/[^/]+/reactions"),
    ("DELETE", _ORG + r"/messages/[^/]+/reactions"),
    # Mission（主人 2026-11-23 定）：能读这个频道的成员看得到；处理函数按他在 Mission 里的身份核对能做什么
    ("GET", _ORG + r"/missions"),
    ("GET", _ORG + r"/missions/[^/]+"),
    ("GET", _ORG + r"/missions/[^/]+/(?:plan|summary|participants|decisions|deliveries|join-requests)"),
    ("GET", _ORG + r"/threads/[^/]+/(?:mission|tasks)"),
    ("POST", _ORG + r"/missions/[^/]+/(?:start|pause|resume|stop|join-requests)"),
    ("POST", _ORG + r"/missions/[^/]+/decisions/approve-provisional"),
    ("POST", _ORG + r"/missions/[^/]+/decisions/[^/]+/(?:choose|opinion)"),
    ("PUT", _ORG + r"/missions/[^/]+/deliveries/[^/]+/checks/[^/]+"),
    ("POST", _ORG + r"/missions/[^/]+/deliveries/[^/]+/(?:accept|changes)"),
    ("POST", _ORG + r"/missions/[^/]+/suggestions/[^/]+/[^/]+"),
    ("GET", _ORG + r"/threads"),
    ("POST", _ORG + r"/threads"),
    ("GET", _ORG + r"/threads/[^/]+"),
    ("PATCH", _ORG + r"/threads/[^/]+"),
    ("DELETE", _ORG + r"/threads/[^/]+"),
    ("POST", _ORG + r"/threads/[^/]+/(?:move|return|close|reopen|archive|unarchive)"),
    ("POST", _ORG + r"/threads/[^/]+/read"),
    ("PUT", _ORG + r"/threads/[^/]+/follow"),
    ("DELETE", _ORG + r"/threads/[^/]+/follow"),
    ("GET", _ORG + r"/unread-threads"),
    ("GET", _ORG),
    ("GET", _ORG + r"/overview"),
    ("GET", _ORG + r"/people"),
    # AI 应用：只列、只断开他自己的连接和个人令牌（管成员的人能看全部）；授权确认页按他本人答复
    ("GET", _ORG + r"/apps"),
    ("DELETE", _ORG + r"/apps/[^/]+"),
    ("POST", _ORG + r"/tokens"),
    ("DELETE", _ORG + r"/tokens/[^/]+"),
    ("GET", r"/api/app/authorize/[^/]+"),
    ("POST", r"/api/app/authorize/[^/]+"),
    # 回答里没有所有者的数据：空间名和时区、首页的默认版面、电脑接入引导
    ("GET", _ORG + r"/settings"),
    ("GET", _ORG + r"/dashboards/home"),
    ("GET", _ORG + r"/computer-setup"),
    # 电脑只在配对人的会话里可见。传输和本机自动配对仍使用各自的验权入口。
    ("GET", _ORG + r"/devices"),
    ("PATCH", _ORG + r"/devices/computers/[^/]+"),
    ("DELETE", _ORG + r"/devices/computers/[^/]+"),
    ("GET", _ORG + r"/machines"),
    ("PATCH", _ORG + r"/machines/[^/]+"),
    ("DELETE", _ORG + r"/machines/[^/]+"),
    ("POST", _ORG + r"/computer-pairings"),
    ("DELETE", _ORG + r"/computer-pairings/[^/]+"),
    # 新界面的「连接电脑」：链接就是配对码，成员配自己的电脑（2026-11-25）；做不到的那些如实回答
    ("POST", _ORG + r"/devices/connect-links"),
    ("GET", _ORG + r"/devices/connect-links/[^/]+"),
    ("POST", _ORG + r"/devices/computers/[^/]+/(?:phone-looks|wifi-pairings|xcode-fix|xcode-open)"),
    ("GET", _ORG + r"/devices/computers/[^/]+/(?:wifi-iphones|xcode-fix|wifi-pairings/[^/]+)"),
    ("PUT", _ORG + r"/devices/computers/[^/]+/wifi-iphones/[^/]+"),
    ("DELETE", _ORG + r"/devices/computers/[^/]+/(?:xcode-fix|wifi-pairings/[^/]+)"),
    ("GET", _ORG + r"/machines/[^/]+/(?:queue|cli-install|account-logins/[^/]+)"),
    ("POST", _ORG + r"/machines/[^/]+/(?:access/(?:allow|ask|reduce)|account-logins(?:/[^/]+/code)?"
             r"|cli-install(?:/ask)?|clis/check|move-agents|pause|resume)"),
    ("DELETE", _ORG + r"/machines/[^/]+/(?:cli-install|account-logins/[^/]+|accounts/[^/]+)"),
    ("PATCH", _ORG + r"/machines/[^/]+/accounts/[^/]+"),
    ("GET", _ORG + r"/browser-profiles"),
    ("POST", _ORG + r"/browser-profiles(?:/[^/]+/(?:takeover|handback|open))?"),
    ("PATCH", _ORG + r"/browser-profiles/[^/]+"),
    ("DELETE", _ORG + r"/browser-profiles/[^/]+"),
    ("GET", _ORG + r"/browser/handoffs/[^/]+"),
    ("POST", _ORG + r"/browser/handoffs/[^/]+/(?:cancel|control|done|failed)"),
    ("GET", _ORG + r"/ai-accounts"),
    ("POST", _ORG + r"/ai-accounts/(?:refresh|[^/]+/take-back)"),
    ("PUT", _ORG + r"/ai-accounts/[^/]+/serves"),
))

# 路径（GET）→ 成员看到的固定回答。
_EMPTY_ANSWERS: Tuple[Tuple[str, Any], ...] = (
    (r"/api/app/models", {"models": [], "defaultModel": ""}),
    (r"/api/app/connectors/catalog", {"connectors": [], "builtinScopes": []}),
    (_ORG + r"/memories", {"memories": []}),
    (_ORG + r"/mail/accounts", {"accounts": []}),            # 团队邮箱只有所有者能看（主人 2026-11-24 定）
    (_ORG + r"/agents/[^/]+/memories", {"memories": []}),
    (_ORG + r"/agents/[^/]+/skills", {"skills": []}),
    (_ORG + r"/skills", {"skills": []}),
    (_ORG + r"/routines", {"routines": []}),
    (_ORG + r"/runs", {"runs": []}),
    (_ORG + r"/active-runs", {"runs": []}),
    (_ORG + r"/usage", {"usage": []}),
    (_ORG + r"/artifacts", {"artifacts": [], "nextCursor": None, "counts": {}}),
    (_ORG + r"/artifacts-trash", {"files": []}),
    (_ORG + r"/former-agents", {"agents": []}),          # 不在团队里的 agent 是所有者的事
)


def _empty_table() -> Tuple[Tuple["re.Pattern[str]", Any], ...]:
    """上面那张表，加上本来就回空的启动列表（routers/app_api.py 的 _EMPTY）。"""
    from src.web.routers.app_api import _EMPTY
    rows = list(_EMPTY_ANSWERS) + [(_ORG + re.escape(path), payload) for path, payload in _EMPTY.items()]
    return tuple((re.compile(pattern + r"\Z"), payload) for pattern, payload in rows)


_EMPTY_CACHE: list = []


def empty_answer(method: str, path: str) -> Optional[Any]:
    """这个请求对成员该回的固定空结构；不在表里返回 None。"""
    if method != "GET":
        return None
    if not _EMPTY_CACHE:
        _EMPTY_CACHE.extend(_empty_table())
    import json
    return next((json.loads(json.dumps(payload)) for pattern, payload in _EMPTY_CACHE if pattern.match(path)), None)


def same_origin(request) -> bool:
    from src.web.app_staff import _same_origin
    return _same_origin(request)


# 账号注销中（7 天内）：界面只显示「注销中」的等待页，会话只能做这几件事。
DELETING_ROUTES = frozenset({
    ("GET", "/api/app/me"),
    ("GET", "/api/app/account/deletion"),
    ("DELETE", "/api/app/account/deletion"),
})


def account(request) -> Optional[Dict[str, Any]]:
    """这个请求带的成员会话对应的账号；没有、过期、服务没配主人令牌都返回 None。"""
    from src.web.auth import get_api_token
    from src.workflow.members.accounts import MemberAccounts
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
        empty = empty_answer(method, path)
        return empty if empty is not None else 403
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
