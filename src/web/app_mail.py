"""界面「邮箱」：团队 IMAP 邮箱（见 workflow/members/mailboxes.py，主人 2026-11-24 定，2026-12-14 改为可以管理）。

所有者和持有「管理团队邮箱」的人能接、改、断开团队邮箱、给 agent 授权、定谁能用（谁有权限由路由判断）；
个人邮箱谁都能接自己的，只有接的人看得到、管得了。授权码从不回给界面。
Gmail / Outlook（Composio）这里没有，如实拒绝。"""
from __future__ import annotations

from typing import Any, Dict, List

from src.web import app_views as views
from src.workflow.members.mailboxes import (TEAM, MailboxError, Mailboxes, default_policy, manages, scope_of,
                                            use_groups)


def _login(account: Dict[str, Any]):
    from src.plugins.mail import Account
    return Account(account["username"], account["password"], account["imapHost"], account["imapPort"])


def view(root: str, account: Dict[str, Any], grants: Dict[str, Any], *, manage: bool = True) -> Dict[str, Any]:
    """manage：看的这个人管不管得了这个邮箱（界面据此决定能不能授权、改动作；服务端每个写接口另外核对）。"""
    return {"id": account["id"], "provider": "imap", "via": "imap", "address": account["address"],
            "label": account["label"], "status": account["status"], "lastError": account["lastError"],
            "preset": account["preset"], "createdAt": account["createdAt"], "offActions": account["offActions"],
            "askActions": account["askActions"], "aliases": account["aliases"], "defaultFrom": account["defaultFrom"],
            "ownerUserId": account["owner"], "scope": scope_of(account),
            "useGroups": use_groups(account), "manage": manage,
            "agents": [{"agentId": views.member_agent_id(root, staff_id), "level": grant["level"], "canDelete": False}
                       for staff_id, grant in sorted(grants.items())]}


def visible(root: str, person_id: str, *, manages_team: bool) -> List[Dict[str, Any]]:
    """这个人看得到的邮箱：管团队邮箱的看团队邮箱，加上他自己的个人邮箱。别人的个人邮箱谁都看不到。"""
    return [account for account in Mailboxes(root).accounts()
            if manages(account, person_id, manages_team=manages_team)]


def accounts(root: str, person_id: str, *, manages_team: bool) -> List[Dict[str, Any]]:
    store = Mailboxes(root)
    return [view(root, account, store.agents_on(account["id"]))
            for account in visible(root, person_id, manages_team=manages_team)]


def connect(root: str, data: Dict[str, Any], connected_by: str, scope: str = TEAM) -> Dict[str, Any]:
    """先登录一次（打开收件箱）再存：连不上不留记录。connected_by 是接的人（所有者是所有者的 id）。"""
    from src.plugins.mail import verify
    store = Mailboxes(root)
    connection = store.connection(data)
    verify(_login(connection))
    account = store.add(connection, connected_by, scope)
    return view(root, account, {})


def update(root: str, account_id: str, change: Dict[str, Any]) -> Dict[str, Any]:
    from src.plugins.mail import verify
    store = Mailboxes(root)
    account = store.get(account_id)
    password = change.get("password")
    if password is not None:
        if not isinstance(password, str) or not password.strip() or len(password) > 256:
            raise MailboxError(400, "invalid", "新的授权码无效")
        verify(_login({**account, "password": password.strip()}))      # 先测，通过了才换
        password = password.strip()
    if "useGroups" in change:
        _check_groups(root, change["useGroups"])
    saved = store.update(account_id, {k: v for k, v in change.items() if k != "password"}, password=password)
    return view(root, saved, store.agents_on(account_id))


def folders(root: str, account_id: str) -> List[Dict[str, str]]:
    from src.plugins.mail import MailError, list_folders
    store = Mailboxes(root)
    account = store.get(account_id)
    try:
        return list_folders(_login(account))
    except MailError as error:
        if error.code == "auth":
            store.mark(account, error="登录失败：授权码可能失效了")
        raise


def suggested_addresses(root: str, account_id: str) -> List[str]:
    from src.plugins.mail import sent_addresses
    account = Mailboxes(root).get(account_id)
    return [address for address in sent_addresses(_login(account)) if address not in account["aliases"]]


def agent_mailboxes(root: str, staff_id: str, person_id: str, *, manages_team: bool) -> List[Dict[str, Any]]:
    grants = Mailboxes(root).grants_of(staff_id)
    return [{"accountId": account["id"], "level": grants.get(account["id"], {}).get("level", "none"), "canDelete": False,
             "policy": grants.get(account["id"], {}).get("policy", default_policy())}
            for account in visible(root, person_id, manages_team=manages_team)]


def set_agent(root: str, staff_id: str, account_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(body, dict) or set(body) != {"level", "canDelete", "policy"}:
        raise MailboxError(400, "invalid", "要给 level、canDelete 和 policy")
    saved = Mailboxes(root).grant(account_id, staff_id, body["level"], body["canDelete"], body["policy"])
    return {"accountId": account_id, "level": saved["level"], "canDelete": False, "policy": saved["policy"]}


def _check_groups(root: str, groups: Any) -> None:
    """使用名单里只能是现在有的身份组；删掉的身份组以后自然匹配不到任何人。"""
    from src.workflow.members.registry import MemberRegistry
    if not isinstance(groups, list):
        return                                             # 形状不对由登记处按 400 报
    known = MemberRegistry(root).snapshot()["groups"]
    unknown = [item for item in groups if item not in known]
    if unknown:
        raise MailboxError(400, "invalid", "谁能用里有不存在的身份组")
