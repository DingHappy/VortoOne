"""团队统一权限矩阵（身份组/成员 × 频道 × AI 专员 × Wiki 文件夹）与权限变更审计汇总。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import Any

from src.utils.state_dir import state_dir
from src.workflow.members.registry import MemberRegistry


def _load_wiki_matrix(root: str) -> tuple[list[dict[str, Any]], dict[str, int]]:
    db_path = state_dir(root) / "wiki" / "pages.sqlite3"
    if not db_path.exists():
        return [], {"totalPages": 0, "restrictedPages": 0, "agentEnabledPages": 0}

    rules: dict[str, dict[str, Any]] = {}
    pages: list[dict[str, Any]] = []
    try:
        with closing(sqlite3.connect(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            if "folder_audiences" in tables:
                for row in conn.execute("SELECT folder, people FROM folder_audiences"):
                    people = json.loads(row["people"])
                    rules[row["folder"]] = {
                        "audience": {"roleIds": [], "userIds": list(people)},
                        "editors": None,
                    }
            if "folder_rules" in tables:
                for row in conn.execute("SELECT folder, rule FROM folder_rules"):
                    parsed = json.loads(row["rule"])
                    if isinstance(parsed, dict):
                        rules[row["folder"]] = {
                            "audience": parsed.get("audience"),
                            "editors": parsed.get("editors"),
                        }
            if "pages" in tables:
                for row in conn.execute("SELECT snapshot FROM pages"):
                    page = json.loads(row["snapshot"])
                    if not page.get("deletedAt"):
                        pages.append(page)
    except (OSError, sqlite3.Error, ValueError):
        return [], {"totalPages": 0, "restrictedPages": 0, "agentEnabledPages": 0}

    folder_counts: dict[str, int] = {}
    restricted_pages = 0
    agent_enabled_pages = 0
    for page in pages:
        folder = str(page.get("folder") or "")
        folder_counts[folder] = folder_counts.get(folder, 0) + 1
        if page.get("audience") is not None or folder in rules:
            restricted_pages += 1
        agents = page.get("agents", [])
        if agents is None or (isinstance(agents, list) and len(agents) > 0):
            agent_enabled_pages += 1

    all_folders = sorted(set(folder_counts.keys()) | set(rules.keys()))
    folder_rows: list[dict[str, Any]] = []
    for folder in all_folders:
        rule = rules.get(folder)
        aud = rule.get("audience") if rule else None
        ed = rule.get("editors") if rule else None
        folder_rows.append({
            "folder": folder,
            "pageCount": folder_counts.get(folder, 0),
            "audience": aud,
            "editors": ed,
            "restricted": aud is not None or ed is not None,
        })
    return folder_rows, {
        "totalPages": len(pages),
        "restrictedPages": restricted_pages,
        "agentEnabledPages": agent_enabled_pages,
    }


def _load_recent_permission_audits(root: str, limit: int = 20) -> list[dict[str, Any]]:
    audit_path = state_dir(root) / "audit.log"
    if not audit_path.exists():
        return []
    records: list[dict[str, Any]] = []
    try:
        lines = audit_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in reversed(lines[-400:]):
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        cat = str(item.get("category") or "")
        op = str(item.get("operation") or "")
        if cat in ("wiki_permission", "team_permission") or "Wiki" in op or "权限" in op or "身份组" in op:
            records.append({
                "at": item.get("timestamp") or item.get("at") or "",
                "category": cat or "decision",
                "operation": op,
                "actor": item.get("initiator") or item.get("actor") or "owner",
                "target": item.get("target") or item.get("folder") or item.get("slug") or "",
                "decision": item.get("decision") or "allowed",
            })
            if len(records) >= limit:
                break
    return records


def build_team_permissions_matrix(
    root: str,
    *,
    owner_id: str,
    owner_name: str,
    agents: list[dict[str, Any]],
) -> dict[str, Any]:
    """构建团队统一权限矩阵（Owner 只读视图）。"""
    state = MemberRegistry(root).snapshot()
    groups = state.get("groups", {})
    order = state.get("order", list(groups.keys()))
    members_map = state.get("members", {})
    channels_map = state.get("channels", {})

    role_member_counts: dict[str, int] = {gid: 0 for gid in groups}
    members_out: list[dict[str, Any]] = [{
        "id": owner_id,
        "name": owner_name,
        "email": "",
        "roleIds": [],
        "isOwner": True,
    }]
    for member_id, record in sorted(members_map.items()):
        held = [gid for gid in (record.get("groups") or ()) if gid in groups]
        for gid in held:
            role_member_counts[gid] = role_member_counts.get(gid, 0) + 1
        members_out.append({
            "id": member_id,
            "name": str(record.get("name") or member_id),
            "email": str(record.get("email") or ""),
            "roleIds": held,
            "isOwner": False,
        })

    roles_out: list[dict[str, Any]] = []
    for gid in order:
        rec = groups.get(gid)
        if not isinstance(rec, dict):
            continue
        roles_out.append({
            "id": gid,
            "name": str(rec.get("name") or gid),
            "memberCount": len(members_map) if gid == "everyone" else role_member_counts.get(gid, 0),
            "permissions": list(rec.get("items") or ()),
            "computer": str(rec.get("computer") or "none"),
            "act": str(rec.get("act") or "read"),
        })

    channels_out: list[dict[str, Any]] = []
    for cid, ch in sorted(channels_map.items()):
        if not isinstance(ch, dict) or ch.get("archived"):
            continue
        kind = str(ch.get("kind") or "public")
        channels_out.append({
            "id": cid,
            "name": str(ch.get("title") or ch.get("name") or cid),
            "visibility": kind,
            "audienceRoleIds": list(ch.get("audience_roles") or ()),
            "memberCount": len(ch.get("joined") or {}),
            "agentHandles": sorted((ch.get("agents") or {}).keys()),
        })

    agents_out: list[dict[str, Any]] = []
    for ag in agents:
        aud = ag.get("audience")
        mode = "everyone" if not aud else ("restricted" if (aud.get("roleIds") or aud.get("userIds")) else "owner")
        agents_out.append({
            "id": str(ag.get("id") or ""),
            "name": str(ag.get("name") or ""),
            "handle": str(ag.get("handle") or ""),
            "engine": str(ag.get("engine") or ""),
            "audienceMode": mode,
            "audienceRoleIds": list((aud or {}).get("roleIds") or ()),
            "audienceUserIds": list((aud or {}).get("userIds") or ()),
        })

    wiki_folders, wiki_summary = _load_wiki_matrix(root)
    audits = _load_recent_permission_audits(root)

    return {
        "roles": roles_out,
        "members": members_out,
        "channels": channels_out,
        "agents": agents_out,
        "wikiFolders": wiki_folders,
        "wikiSummary": wiki_summary,
        "recentAudits": audits,
    }
