"""本机 Wiki 页面、可见范围和版本。页面内容只给有权限的人阅读。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import unicodedata
import uuid
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from src.agents.principal import Principal
from src.agents.tools.artifacts import ArtifactStore
from src.utils.home_maintenance import HomeMaintenanceError, home_maintenance
from src.utils.state_dir import ensure_state_gitignore, state_dir
from src.workflow.wiki_index import (
    INDEX_SCHEMA,
    _delete_page_chunks,
    ensure_indexed,
    hybrid_search_chunks,
    index_page,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    id TEXT PRIMARY KEY,
    snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS slugs (
    slug TEXT PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES pages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS revisions (
    page_id TEXT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    body TEXT NOT NULL,
    at TEXT NOT NULL,
    author TEXT NOT NULL,
    note TEXT,
    PRIMARY KEY (page_id, version)
);
CREATE TABLE IF NOT EXISTS message_sources (
    page_id TEXT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    channel_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    block TEXT NOT NULL,
    excerpt TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (page_id, channel_id, message_id, content_hash)
);
CREATE TABLE IF NOT EXISTS import_batches (
    actor_kind TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    import_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    receipt TEXT NOT NULL,
    PRIMARY KEY (actor_kind, actor_id, import_id, digest)
);
CREATE TABLE IF NOT EXISTS folder_audiences (
    folder TEXT PRIMARY KEY,
    people TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS folder_rules (
    folder TEXT PRIMARY KEY,
    rule TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_reads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id TEXT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    channel_id TEXT,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_reads_at ON agent_reads(at);
CREATE INDEX IF NOT EXISTS idx_agent_reads_page ON agent_reads(page_id, at);
"""
_TRASH_WINDOW = timedelta(days=30)
_PAGE_LINK = re.compile(r"(?<!!)\[\[([^\[\]\n]+)\]\]")
_UPLOAD_ID = re.compile(r"upload-[a-f0-9]{32}")
MAX_BODY = 262144
_IMPORT_NOTE_LIMIT = 200
_IMPORT_BODY_LIMIT = 200_000
_IMPORT_ATTACHMENT_LIMIT = 300


class WikiError(ValueError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class WikiReader:
    actor: Principal
    owner_id: str
    known_people: frozenset[str]
    can_write: bool
    can_manage: bool
    source_names: dict[str, str]
    known_roles: frozenset[str] = frozenset()
    role_members: dict[str, frozenset[str]] = field(default_factory=dict)

    @property
    def author(self) -> dict[str, str]:
        return {"type": "person", "id": self.actor.id}

    def sees(self, page: dict, folders: dict[str, Any]) -> bool:
        people = _page_people(page, folders, self.role_members)
        return self.actor.is_owner or people is None or self.actor.id in people

    def edits(self, page: dict, folders: dict[str, Any] | None = None) -> bool:
        if self.actor.is_owner:
            return self.can_write
        if not self.can_write or (page["locked"] and not self.can_manage):
            return False
        editors = _page_editors(page, folders or {}, self.role_members)
        return editors is None or self.actor.id in editors

    def member_readers(self, page: dict, folders: dict[str, Any]) -> frozenset[str] | None:
        people = _page_people(page, folders, self.role_members)
        return None if people is None else people - {self.owner_id}


def _fail(code: str, message: str, *, status: int = 400) -> None:
    raise WikiError(status, code, message)


def _missing() -> None:
    _fail("not_found", "没有这个 Wiki 页面", status=404)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _text(value: Any, maximum: int, label: str, *, required: bool = False) -> str:
    if not isinstance(value, str) or len(value) > maximum or "\0" in value:
        _fail("invalid", f"{label}无效或超过 {maximum} 字")
    if required and not value.strip():
        _fail("invalid", f"{label}不能为空")
    return value


def _title(value: Any) -> str:
    title = _text(value, 200, "标题", required=True).strip()
    if any(ord(char) < 32 for char in title):
        _fail("invalid", "标题不能包含控制字符")
    return title


def _folder(value: Any) -> str:
    folder = _text(value, 500, "文件夹").strip()
    if not folder:
        return ""
    parts = [part.strip() for part in folder.split("/")]
    if any(part in ("", ".", "..") or "\\" in part or any(ord(char) < 32 for char in part) for part in parts):
        _fail("invalid", "文件夹名称无效")
    return "/".join(parts)


def _folder_chain(folder: str):
    """The folder itself, its ancestors, and the Wiki root."""
    while folder:
        yield folder
        folder = folder.rpartition("/")[0]
    yield ""


def _in_folder(folder: str, target: str) -> bool:
    return not target or folder == target or folder.startswith(target + "/")


def _expand_acl(acl: dict | None, role_members: dict[str, frozenset[str]] | None = None) -> frozenset[str] | None:
    if acl is None:
        return None
    members: set[str] = set(acl.get("userIds") or ())
    if role_members:
        for role_id in acl.get("roleIds") or ():
            members.update(role_members.get(role_id, ()))
    return frozenset(members)


def _rule_audience(rule: Any) -> dict | None:
    if isinstance(rule, frozenset):
        return {"roleIds": [], "userIds": sorted(rule)}
    if isinstance(rule, dict):
        return rule.get("audience")
    return None


def _rule_editors(rule: Any) -> dict | None:
    if isinstance(rule, dict):
        return rule.get("editors")
    return None


def _folder_people(
    folder: str, rules: dict[str, Any], role_members: dict[str, frozenset[str]] | None = None,
) -> frozenset[str] | None:
    limits = []
    for node in _folder_chain(folder):
        if node in rules:
            aud = _rule_audience(rules[node])
            if aud is not None:
                limits.append(_expand_acl(aud, role_members))
    filtered = [item for item in limits if item is not None]
    return filtered[0].intersection(*filtered[1:]) if filtered else None


def _folder_editors(
    folder: str, rules: dict[str, Any], role_members: dict[str, frozenset[str]] | None = None,
) -> frozenset[str] | None:
    limits = []
    for node in _folder_chain(folder):
        if node in rules:
            ed = _rule_editors(rules[node])
            if ed is not None:
                limits.append(_expand_acl(ed, role_members))
    filtered = [item for item in limits if item is not None]
    return filtered[0].intersection(*filtered[1:]) if filtered else None


def _nearest_limited_folder(
    folder: str, rules: dict[str, Any], *, include_self: bool = True,
) -> str | None:
    return next(
        (path for path in _folder_chain(folder)
         if path in rules and (include_self or path != folder)
         and (_rule_audience(rules[path]) is not None or _rule_editors(rules[path]) is not None)),
        None,
    )


def _page_people(
    page: dict, rules: dict[str, Any], role_members: dict[str, frozenset[str]] | None = None,
) -> frozenset[str] | None:
    inherited = _folder_people(page["folder"], rules, role_members)
    if page["audience"] is None:
        return inherited
    direct = _expand_acl(page["audience"], role_members)
    if direct is None:
        return inherited
    return direct if inherited is None else direct & inherited


def _page_editors(
    page: dict, rules: dict[str, Any], role_members: dict[str, frozenset[str]] | None = None,
) -> frozenset[str] | None:
    inherited = _folder_editors(page["folder"], rules, role_members)
    direct = _expand_acl(page.get("editors"), role_members)
    if direct is None:
        return inherited
    return direct if inherited is None else direct & inherited


def _tags(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > 32:
        _fail("invalid", "标签最多 32 个")
    return list(dict.fromkeys(_text(tag, 80, "标签", required=True).strip() for tag in value))


def _fold(title: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFD", title.lower())
                   if unicodedata.category(char) != "Mn").strip()


def _slug(title: str, page_id: str) -> str:
    leaf = title.rsplit("/", 1)[-1].strip() or title
    slug = re.sub(r"[^\w]+", "-", _fold(leaf).replace("_", "-")).strip("-")
    return slug or f"page-{page_id}"


def _page_slug(page: dict, rules: dict[str, Any], role_members: dict[str, frozenset[str]] | None = None) -> str:
    slug = _slug(page["title"], page["id"])
    return slug if _page_people(page, rules, role_members) is None else f"{slug}-{page['id'][:8]}"


def _recently_deleted(page: dict) -> bool:
    stamp = page.get("deletedAt")
    return stamp is not None and datetime.fromisoformat(stamp.replace("Z", "+00:00")) >= (
        datetime.now(timezone.utc) - _TRASH_WINDOW
    )


def _ids(value: Any) -> list[str]:
    if (not isinstance(value, list) or not 1 <= len(value) <= 500
            or any(not isinstance(item, str) or not item for item in value)):
        _fail("invalid", "请选择 1 到 500 个 Wiki 页面")
    return list(dict.fromkeys(value))


def _acl_choice(choice: Any, reader: WikiReader, *, label: str, allow_empty: bool = False) -> dict | None:
    if choice is None:
        return None
    if not isinstance(choice, dict) or set(choice) != {"roleIds", "userIds"}:
        _fail("invalid", f"{label}无效")
    roles, users = choice["roleIds"], choice["userIds"]
    if (not isinstance(roles, list) or len(roles) > 100
            or any(not isinstance(role, str) or role not in reader.known_roles for role in roles)):
        _fail("invalid", f"{label}包含无效的身份组")
    if (not isinstance(users, list) or len(users) > 100
            or any(not isinstance(person, str) or person not in reader.known_people for person in users)):
        _fail("invalid", f"{label}包含无效的成员")
    dedup_roles = list(dict.fromkeys(roles))
    dedup_users = list(dict.fromkeys(users))
    if not dedup_roles and not dedup_users and not allow_empty:
        dedup_users = [reader.actor.id]
    return {"roleIds": dedup_roles, "userIds": dedup_users}


def _audience(choice: Any, reader: WikiReader) -> dict | None:
    if choice is None or choice == {"mode": "everyone"}:
        return None
    if not isinstance(choice, dict) or set(choice) != {"mode", "userIds"} or choice["mode"] != "people":
        _fail("invalid", "可见范围只能是所有人或指定成员")
    people = choice["userIds"]
    if (not isinstance(people, list) or not people or len(people) > 100
            or any(not isinstance(person, str) or person not in reader.known_people for person in people)):
        _fail("invalid", "可见范围必须指定在册成员")
    if not reader.actor.is_owner and reader.actor.id not in people:
        _fail("forbidden", "新建仅限指定成员的页面须包含你自己", status=403)
    return {"roleIds": [], "userIds": list(dict.fromkeys(people))}


def _fields(data: dict, allowed: set[str]) -> None:
    if data.keys() - allowed:
        _fail("invalid", "不认识的 Wiki 字段")


def _import_digest(value: Any) -> str:
    try:
        canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    except ValueError:
        _fail("invalid", "Markdown 导入包含无效字符")


def _import_note(note: Any, folder: str) -> dict | str:
    if not isinstance(note, dict):
        _fail("invalid", "每条 Markdown 笔记必须是对象")
    _fields(note, {"title", "folder", "body", "tags", "aliases", "attachments"})
    raw_aliases = note.get("aliases", [])
    if not isinstance(raw_aliases, list) or len(raw_aliases) > 50:
        _fail("invalid", "每页最多 50 个别名")
    aliases = {}
    for raw in raw_aliases:
        label = _text(raw, 300, "别名", required=True).strip()
        key = _fold(label)
        if not key or any(ord(char) < 32 for char in label):
            _fail("invalid", "别名不可为空或包含控制字符")
        aliases.setdefault(key, label)
    if not isinstance(note.get("title"), str) or not isinstance(note.get("body"), str):
        _fail("invalid", "Markdown 笔记必须提供标题和正文")
    destination = _folder("/".join(filter(None, (folder, _folder(note.get("folder", ""))))))
    tags = _tags(note.get("tags", []))
    try:
        title = _title(note["title"])
    except WikiError:
        return "title"
    if len(note["body"]) > _IMPORT_BODY_LIMIT:
        return "too_long"
    body = _text(note["body"], MAX_BODY, "正文")
    attachments = note.get("attachments", {})
    if not isinstance(attachments, dict) or len(attachments) > _IMPORT_ATTACHMENT_LIMIT:
        _fail("invalid", "Drive 附件须按名称提供，每页最多 300 项")
    if any(not isinstance(name, str) or not name.strip() or len(name) > 300 or any(ord(c) < 32 for c in name)
           or not isinstance(aid, str) or not _UPLOAD_ID.fullmatch(aid) for name, aid in attachments.items()):
        _fail("invalid", "Drive 附件名称或编号无效")
    return {"title": title, "folder": destination, "tags": tags, "body": body,
            "aliases": list(aliases.values()), "attachments": attachments}


def page_agents(page: dict) -> list[str] | None:
    """这页开放给哪些 agent：None 是每个 agent，[] 是都不开放（默认）。"""
    agents = page.get("agents", [])
    return None if agents is None else list(agents)


def agent_pages(root: str, agent_id: str, *, query: str = "", limit: int = 20) -> list[dict]:
    """agent 读得到的页面（摘要）：没删、对全体成员公开、开放给了它。按标题和正文找，新改的在前。"""
    needle = " ".join(str(query or "").split()).casefold()
    return [{"slug": page["slug"], "title": page["title"], "folder": page["folder"],
             "excerpt": " ".join(page["body"].split())[:200], "updatedAt": page.get("updatedAt")}
            for page in _agent_visible(root, agent_id)
            if not needle or needle in page["title"].casefold() or needle in page["body"].casefold()][:limit]


def record_agent_read(root: str, page_id: str, agent_id: str, *, channel_id: str | None = None) -> None:
    """记录 agent 实际读过某页 Wiki（仅记录已授权读取，不记人工浏览）。"""
    if not page_id or not agent_id:
        return
    wiki = Wiki(root, None)  # type: ignore[arg-type]
    if not wiki.path.exists():
        return
    try:
        with wiki._database(write=True) as conn:
            exists = conn.execute("SELECT 1 FROM pages WHERE id = ?", (page_id,)).fetchone()
            if exists is not None:
                conn.execute(
                    "INSERT INTO agent_reads(page_id, agent_id, channel_id, at) VALUES (?, ?, ?, ?)",
                    (page_id, str(agent_id), str(channel_id) if channel_id else None, _now()),
                )
    except (OSError, sqlite3.Error):
        pass


def agent_page(
    root: str, agent_id: str, slug: str, *, record_read: bool = True, channel_id: str | None = None,
) -> dict | None:
    found = next((page for page in _agent_visible(root, agent_id) if page["slug"] == slug), None)
    if found is None:
        return None
    if record_read:
        record_agent_read(root, found["id"], agent_id, channel_id=channel_id)
    return {"slug": found["slug"], "title": found["title"], "folder": found["folder"],
            "body": found["body"], "updatedAt": found.get("updatedAt")}


def _agent_visible(root: str, agent_id: str) -> list[dict]:
    wiki = Wiki(root, None)  # type: ignore[arg-type] —— 只读库，不按人判断
    if not wiki.path.exists():
        return []
    with wiki._database() as conn:
        rules = Wiki._folder_rules(conn)
        pages = [page for page in Wiki._all(conn)
                 if not page.get("deletedAt") and _page_people(page, rules) is None
                 and (page_agents(page) is None or agent_id in page_agents(page))]
    return sorted(pages, key=lambda page: str(page.get("updatedAt") or ""), reverse=True)


@dataclass(frozen=True)
class _AgentAuthor(WikiReader):
    """agent 写页面时的身份：按所有者的权限落库，版本作者记成这个 agent。"""
    agent_id: str = ""

    @property
    def author(self) -> dict[str, str]:
        return {"type": "agent", "id": self.agent_id}


def agent_write_page(root: str, *, owner_id: str, agent_id: str, folder: str, title: str, body: str,
                     note: str | None = None) -> dict:
    """agent 写一页（ADR-038 规格书）：只写对全体成员公开的文件夹；同名页只新增版本，不删、不搬、不改可见范围。

    锁定的页、单独限定了可见范围或编辑人的页不碰。新页对所有 agent 开放阅读。内容没变不新增版本。"""
    from src.agents.principal import OWNER
    if not agent_id or not owner_id:
        _fail("invalid", "缺少 agent 或所有者")
    folder, title = _folder(folder), _title(title)
    body = _text(body, MAX_BODY, "正文", required=True)
    clean_note = _text(note, 500, "版本说明") if note else None
    wiki = Wiki(root, _AgentAuthor(Principal(OWNER, owner_id), owner_id, frozenset(), True, False, {},
                                   agent_id=agent_id))
    with wiki._database(write=True) as conn:
        rules = Wiki._folder_rules(conn)
        if _folder_people(folder, rules) is not None or _folder_editors(folder, rules) is not None:
            _fail("forbidden", "这个文件夹限定了可见范围或编辑人，agent 不能往里写", status=403)
        same = [page for page in Wiki._all(conn)
                if not page.get("deletedAt") and page["folder"] == folder and page["title"] == title]
        if same:
            page = same[0]
            if page.get("locked") or _page_people(page, rules) is not None or _page_editors(page, rules) is not None:
                _fail("forbidden", "这一页锁定了或限定了范围，agent 不能改", status=403)
            if page["body"] != body:
                page["body"] = body
                wiki._save(conn, page, clean_note)
        else:
            page = wiki._insert(conn, title=title, folder=folder, tags=[], body=body)
            page["agents"] = None
            conn.execute("UPDATE pages SET snapshot = ? WHERE id = ?", (json.dumps(page), page["id"]))
        return {"id": page["id"], "slug": page["slug"], "title": page["title"], "version": page["version"]}


def agent_page_version(root: str, agent_id: str, *, folder: str, slug: str, version: int | None = None) -> dict | None:
    """agent 读某个文件夹里的一页的某一版（默认最新）。看不到（不公开、没开放给它、不在这个文件夹）就是 None。"""
    found = next((page for page in _agent_visible(root, agent_id)
                  if page["slug"] == slug and page["folder"] == folder), None)
    if found is None:
        return None
    wanted = found["version"] if version is None else version
    if type(wanted) is not int or not 1 <= wanted <= found["version"]:
        return None
    with Wiki(root, None)._database() as conn:  # type: ignore[arg-type]
        row = conn.execute("SELECT body FROM revisions WHERE page_id = ? AND version = ?",
                           (found["id"], wanted)).fetchone()
    if row is None:
        return None
    return {"id": found["id"], "slug": found["slug"], "title": found["title"], "version": wanted,
            "latest": found["version"], "body": row["body"]}


class Wiki:
    def __init__(self, root: str, reader: WikiReader):
        self.root = root
        self.path = state_dir(root) / "wiki" / "pages.sqlite3"
        self.reader = reader

    @contextmanager
    def _database(self, *, write: bool = False):
        if self.path.parent.is_symlink() or self.path.is_symlink():
            raise OSError("Wiki 记录不能是符号链接")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(self.path, os.O_RDONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
            ensure_state_gitignore(self.root)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(_SCHEMA)
            conn.executescript(INDEX_SCHEMA)
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn

    def _require_writer(self) -> None:
        if not self.reader.can_write:
            _fail("forbidden", "没有编辑 Wiki 的权限", status=403)

    def _require_folder_owner(self) -> None:
        if not self.reader.actor.is_owner:
            _fail("forbidden", "只有所有者能管理 Wiki 文件夹的可见范围", status=403)

    @staticmethod
    def _folder_rules(conn) -> dict[str, dict[str, Any]]:
        rules: dict[str, dict[str, Any]] = {}
        for row in conn.execute("SELECT folder, people FROM folder_audiences"):
            people = json.loads(row["people"])
            if (not isinstance(people, list)
                    or any(not isinstance(person, str) or not person for person in people)):
                raise ValueError("Wiki 文件夹权限记录无效")
            rules[row["folder"]] = {"audience": {"roleIds": [], "userIds": list(people)}, "editors": None}
        for row in conn.execute("SELECT folder, rule FROM folder_rules"):
            parsed = json.loads(row["rule"])
            if not isinstance(parsed, dict):
                raise ValueError("Wiki 文件夹权限记录无效")
            rules[row["folder"]] = {"audience": parsed.get("audience"), "editors": parsed.get("editors")}
        return rules

    def _clean_acl(self, acl: dict | None) -> dict | None:
        if acl is None:
            return None
        return {
            "roleIds": sorted(self.reader.known_roles.intersection(acl.get("roleIds") or ())),
            "userIds": sorted(self.reader.known_people.intersection(acl.get("userIds") or ())),
        }

    def _folder_view(self, folder: str, rules: dict[str, dict[str, Any]], *, include_self: bool = True) -> dict | None:
        path = _nearest_limited_folder(folder, rules, include_self=include_self)
        if path is None:
            return None
        rule = rules[path]
        raw_aud = _rule_audience(rule)
        if raw_aud is None:
            aud_view = None
        elif raw_aud.get("roleIds"):
            aud_view = self._clean_acl(raw_aud)
        else:
            people = _folder_people(path, rules, self.reader.role_members)
            active = sorted(self.reader.known_people.intersection(people or ()))
            aud_view = {"roleIds": [], "userIds": active}
        ed_view = self._clean_acl(_rule_editors(rule))
        return {"folder": path, "audience": aud_view,
                "agentIds": [], "editors": ed_view, "agentEditorIds": None}

    @staticmethod
    def _check_folder(folder: str, rules: dict[str, Any], pages: list[dict]) -> None:
        if folder and folder not in rules and not any(
                not page.get("deletedAt") and _in_folder(page["folder"], folder) for page in pages):
            _fail("not_found", "没有这个 Wiki 文件夹", status=404)

    def folder_audience(self, folder: str) -> dict:
        self._require_folder_owner()
        folder = _folder(folder)
        with self._database() as conn:
            rules = self._folder_rules(conn)
            self._check_folder(folder, rules, self._all(conn))
            return {"own": self._folder_view(folder, rules) if folder in rules else None,
                    "above": self._folder_view(folder, rules, include_self=False)}

    def narrow_folder_audience(self, data: dict) -> dict:
        self._require_folder_owner()
        _fields(data, {"folder", "audience", "agentIds", "editors", "agentEditorIds", "allowExpand"})
        folder = _folder(data.get("folder"))
        allow_expand = bool(data.get("allowExpand", False))
        if "audience" not in data:
            _fail("invalid", "必须提供 Wiki 文件夹的可见范围")
        if any(data.get(key) not in (None, []) for key in ("agentIds", "agentEditorIds")):
            _fail("wiki_audience_unsupported", "文件夹暂不支持按智能体设置编辑权限", status=409)
        audience = _acl_choice(data["audience"], self.reader, label="Wiki 文件夹可见范围", allow_empty=False)
        editors = _acl_choice(data.get("editors"), self.reader, label="Wiki 文件夹编辑范围", allow_empty=True)

        with self._database(write=True) as conn:
            rules, pages = self._folder_rules(conn), self._all(conn)
            self._check_folder(folder, rules, pages)
            people = _expand_acl(audience, self.reader.role_members)
            current = _folder_people(folder, rules, self.reader.role_members)
            owner = {self.reader.actor.id}
            if not allow_expand and current is not None and (people is None or people - owner - current):
                _fail("wiki_audience_expansion", "此处只能收紧文件夹可见范围", status=409)
            existing_rule = rules.get(folder)
            new_rule = {"audience": audience, "editors": editors}
            if existing_rule == new_rule or (existing_rule is None and audience is None and editors is None):
                return {"folder": folder, "pages": 0}
            updated_rules = dict(rules)
            if audience is None and editors is None:
                updated_rules.pop(folder, None)
            else:
                updated_rules[folder] = new_rule
            changed = sum(
                (self.reader.member_readers(page, rules) != self.reader.member_readers(page, updated_rules)
                 or _page_editors(page, rules, self.reader.role_members)
                 != _page_editors(page, updated_rules, self.reader.role_members))
                for page in pages if not page.get("deletedAt") and _in_folder(page["folder"], folder)
            )
            conn.execute("DELETE FROM folder_audiences WHERE folder = ?", (folder,))
            if audience is None and editors is None:
                conn.execute("DELETE FROM folder_rules WHERE folder = ?", (folder,))
            else:
                conn.execute(
                    "INSERT INTO folder_rules(folder, rule) VALUES (?, ?) "
                    "ON CONFLICT(folder) DO UPDATE SET rule = excluded.rule",
                    (folder, json.dumps(new_rule, ensure_ascii=False)),
                )
            return {"folder": folder, "pages": changed}

    def _require_destination(self, folder: str, rules: dict[str, Any]) -> None:
        people = _folder_people(folder, rules, self.reader.role_members)
        if not self.reader.actor.is_owner and people is not None and self.reader.actor.id not in people:
            _fail("not_found", "没有这个 Wiki 文件夹", status=404)

    def _page(self, conn, slug: str, *, edit: bool = False) -> dict:
        row = conn.execute(
            "SELECT snapshot FROM slugs JOIN pages ON pages.id = slugs.page_id WHERE slugs.slug = ?", (slug,)
        ).fetchone()
        if row is None:
            _missing()
        page = json.loads(row["snapshot"])
        rules = self._folder_rules(conn)
        if page.get("deletedAt") or not self.reader.sees(page, rules):
            _missing()
        if edit and not self.reader.edits(page, rules):
            _fail("forbidden", "没有编辑这张 Wiki 页面的权限", status=403)
        return page

    @staticmethod
    def _all(conn) -> list[dict]:
        return [json.loads(row["snapshot"]) for row in conn.execute("SELECT snapshot FROM pages")]

    @staticmethod
    def _summary(page: dict) -> dict:
        hidden = {"body", "createdBy", "createdAt", "attachments"}
        return {**{key: item for key, item in page.items() if key not in hidden},
                "excerpt": " ".join(page["body"].split())[:200], "agentContext": False,
                "agentIds": page_agents(page)}

    @staticmethod
    def _with_folder_path(page: dict, rules: dict[str, Any]) -> dict:
        folder = _nearest_limited_folder(page["folder"], rules)
        return page if folder is None else page | {"audienceFolder": folder}

    def _detail(self, conn, page: dict) -> dict:
        authors = list(dict.fromkeys(row["author"] for row in conn.execute(
            "SELECT author FROM revisions WHERE page_id = ? ORDER BY version DESC", (page["id"],)
        )))
        pages = self._visible_pages(conn)
        titles = {visible["slug"]: visible["title"] for visible in pages}
        backlinks = [{"kind": "page", "slug": source, "title": titles[source]}
                     for source, target in self._links(conn, pages) if target == page["slug"]]
        for source in conn.execute(
            "SELECT DISTINCT channel_id, message_id, excerpt, at FROM message_sources"
            " WHERE page_id = ? AND instr(?, block) > 0 ORDER BY at DESC, message_id",
            (page["id"], page["body"]),
        ):
            if source["channel_id"] in self.reader.source_names:
                backlinks.append({"kind": "message", "channelId": source["channel_id"],
                                  "messageId": source["message_id"],
                                  "channelName": self.reader.source_names[source["channel_id"]],
                                  "excerpt": source["excerpt"], "at": source["at"]})
        rules = self._folder_rules(conn)
        detail = {**self._summary(self._with_folder_path(page, rules)), "body": page["body"],
                  "createdAt": page["createdAt"],
                  "createdBy": page["createdBy"], "authors": [json.loads(author) for author in authors],
                  "backlinks": backlinks, "canEdit": self.reader.edits(page, rules)}
        page_reads = self._page_reads(conn, page["id"])
        if page_reads is not None:
            detail["reads"] = page_reads
        if self.reader.actor.is_owner:
            inherited = self._folder_view(page["folder"], rules)
            if inherited is not None:
                detail["folderAudience"] = inherited
            if page.get("attachments"):
                try:
                    uploads = ArtifactStore(self.root, desktop_uploads=True)
                    live = {name: aid for name, aid in page["attachments"].items() if uploads.has_uploaded_file(aid, 1)}
                except (OSError, ValueError):
                    live = {}
                if live:
                    detail["source"] = {"type": page["sourceType"], "id": page["sourceName"], "attachments": live}
        return detail

    @staticmethod
    def _attach_slug(conn, page: dict) -> None:
        existing = conn.execute("SELECT page_id FROM slugs WHERE slug = ?", (page["slug"],)).fetchone()
        if existing is None:
            conn.execute("INSERT INTO slugs VALUES (?, ?)", (page["slug"], page["id"]))
        elif existing["page_id"] != page["id"]:
            _fail("slug_taken", "这个 Wiki 页面标题已在使用", status=409)

    def _save(self, conn, page: dict, note: str | None = None) -> None:
        page["version"] += 1
        page["updatedAt"] = _now()
        page["updatedBy"] = self.reader.author
        conn.execute("UPDATE pages SET snapshot = ? WHERE id = ?", (json.dumps(page), page["id"]))
        self._attach_slug(conn, page)
        conn.execute("INSERT INTO revisions VALUES (?, ?, ?, ?, ?, ?)",
                     (page["id"], page["version"], page["body"], page["updatedAt"],
                      json.dumps(self.reader.author), note))
        index_page(conn, page)

    def _page_reads(self, conn, page_id: str, *, days: int = 7) -> dict | None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
        rows = conn.execute(
            "SELECT agent_id, channel_id, at FROM agent_reads WHERE page_id = ? AND at >= ? ORDER BY at DESC",
            (page_id, cutoff),
        ).fetchall()
        if not rows:
            return None
        counts: dict[str, int] = {}
        for row in rows:
            aid = row["agent_id"]
            counts[aid] = counts.get(aid, 0) + 1
        latest = rows[0]
        channel_id = latest["channel_id"] if latest["channel_id"] in self.reader.source_names else None
        return {
            "total": len(rows),
            "agents": [{"agentId": aid, "count": count}
                       for aid, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))],
            "last": {
                "agentId": latest["agent_id"],
                "channelId": channel_id,
                "channelName": self.reader.source_names[channel_id] if channel_id else None,
                "at": latest["at"],
            },
        }

    def top_reads(self, *, days: int = 7, limit: int = 20) -> list[dict]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
        with self._database() as conn:
            visible = {page["id"]: page for page in self._visible_pages(conn)}
            if not visible:
                return []
            rows = conn.execute(
                "SELECT page_id, agent_id, COUNT(*) AS cnt FROM agent_reads "
                "WHERE at >= ? GROUP BY page_id, agent_id",
                (cutoff,),
            ).fetchall()
        by_page: dict[str, dict[str, int]] = {}
        for row in rows:
            pid = row["page_id"]
            if pid not in visible:
                continue
            by_page.setdefault(pid, {})[row["agent_id"]] = int(row["cnt"])
        ranked = []
        for pid, agent_counts in by_page.items():
            page = visible[pid]
            total = sum(agent_counts.values())
            ranked.append({
                "slug": page["slug"],
                "title": page["title"],
                "total": total,
                "agents": [{"agentId": aid, "count": count}
                           for aid, count in sorted(agent_counts.items(), key=lambda item: (-item[1], item[0]))],
            })
        ranked.sort(key=lambda item: (-item["total"], item["title"]))
        return ranked[:limit]

    def listing(self, *, deleted: bool = False) -> dict:
        with self._database() as conn:
            rules = self._folder_rules(conn)
            pages = [self._summary(self._with_folder_path(page, rules))
                     for page in self._all(conn) if self.reader.sees(page, rules)
                     and (_recently_deleted(page) if deleted else not page.get("deletedAt"))]
        sort_key = "deletedAt" if deleted else "updatedAt"
        return {"pages": sorted(pages, key=lambda page: page[sort_key], reverse=True)}

    def _visible_pages(self, conn) -> list[dict]:
        rules = self._folder_rules(conn)
        pages = (self._with_folder_path(page, rules)
                 for page in self._all(conn) if not page.get("deletedAt") and self.reader.sees(page, rules))
        return sorted(pages, key=lambda page: page["updatedAt"], reverse=True)

    def search(self, query: str) -> dict:
        query = _fold(_text(query, 200, "搜索词"))
        with self._database() as conn:
            pages = self._visible_pages(conn)
        matches = []
        for page in pages:
            title = _fold(page["title"])
            if query in title:
                matches.append((0 if title.startswith(query) else 1, page))
            elif any(query in _fold(label) for label in page.get("aliases", [])):
                matches.append((2, page))
        matches.sort(key=lambda match: match[0])
        return {"pages": [self._summary(page) for _, page in matches]}

    def search_fulltext(
        self,
        query: str,
        *,
        query_embedding: list[float] | None = None,
        embedding_model: str | None = None,
        limit: int = 12,
    ) -> dict:
        """章节级 FTS5 + 可选 Embedding 混合检索（严格在当前用户可见页内预过滤）。"""
        raw_query = _text(query, 200, "搜索词").strip()
        if not raw_query:
            return {"pages": [], "chunks": []}
        with self._database(write=True) as conn:
            all_pages = self._all(conn)
            ensure_indexed(conn, all_pages)
            visible = self._visible_pages(conn)
            by_id = {page["id"]: page for page in visible}
            chunks = hybrid_search_chunks(
                conn,
                set(by_id.keys()),
                raw_query,
                query_embedding=query_embedding,
                embedding_model=embedding_model,
                limit=limit,
            )
        seen_pages: list[dict] = []
        seen_ids: set[str] = set()
        chunk_views: list[dict] = []
        for ch in chunks:
            page = by_id.get(ch["page_id"])
            if page is None:
                continue
            if page["id"] not in seen_ids:
                seen_ids.add(page["id"])
                seen_pages.append(self._summary(page))
            chunk_views.append({
                "pageId": page["id"],
                "slug": page["slug"],
                "title": page["title"],
                "folder": page["folder"],
                "section": ch["section"],
                "anchor": ch["anchor"],
                "excerpt": " ".join(ch["body"].split())[:260],
                "score": round(float(ch["score"]), 5),
                "matchedBy": (
                    "hybrid"
                    if ch["fts_rank"] and ch["vec_rank"]
                    else ("vector" if ch["vec_rank"] else "fts")
                ),
            })
        return {"pages": seen_pages, "chunks": chunk_views}

    @staticmethod
    def _links(conn, pages):
        """Resolve page links against the same visible pages for the graph and backlinks."""
        by_id = {page["id"]: page["slug"] for page in pages}
        slugs = {row["slug"]: by_id[row["page_id"]] for row in conn.execute("SELECT slug, page_id FROM slugs")
                 if row["page_id"] in by_id}
        titles, paths, aliases = {}, {}, {}
        for page in pages:
            title, folder, slug = page["title"], page["folder"], page["slug"]
            titles.setdefault(_fold(title), slug)
            if folder:
                paths.setdefault(_fold(f"{folder}/{title}"), slug)
            for label in page.get("aliases", []):
                key = _fold(label)
                # Two visible pages with the same alias make it ambiguous.
                aliases[key] = None if key in aliases else slug

        for page in pages:
            source = page["slug"]
            targets = set()
            for match in _PAGE_LINK.finditer(page["body"]):
                title = re.split(r"[|#]", match[1], maxsplit=1)[0].strip()
                key = _fold(title)
                target = titles.get(key) or paths.get(key) or slugs.get(_slug(title, "")) or aliases.get(key)
                if target is not None and target != source and target not in targets:
                    targets.add(target)
                    yield source, target

    def graph(self) -> dict:
        with self._database() as conn:
            pages = self._visible_pages(conn)
            return {
                "nodes": [{key: page[key] for key in ("slug", "title", "folder", "tags")} for page in pages],
                "edges": [{"from": source, "to": target} for source, target in self._links(conn, pages)],
            }

    def get(self, slug: str) -> dict:
        with self._database() as conn:
            return self._detail(conn, self._page(conn, slug))

    def _insert(
        self, conn, *, title: str, folder: str, tags: list[str], body: str,
        audience: dict | None = None, provenance: dict | None = None,
        rules: dict[str, Any] | None = None, attachments: dict[str, str] | None = None,
        aliases: list[str] | None = None,
    ) -> dict:
        page_id = uuid.uuid4().hex
        page = {"id": page_id, "title": title, "folder": folder, "tags": tags, "body": body,
                "audience": audience, "locked": False, "pinned": False,
                "version": 0, "createdAt": _now(), "createdBy": self.reader.author, "deletedAt": None}
        rules = self._folder_rules(conn) if rules is None else rules
        self._require_destination(folder, rules)
        page["slug"] = _page_slug(page, rules, self.reader.role_members)
        if provenance is not None:
            page.update(provenance)
            # The returned URL must not depend on slugs held by hidden or trashed pages.
            page["slug"] = f"{page['slug']}-{page_id}"
        if attachments:
            page["attachments"] = attachments
        if aliases:
            page["aliases"] = aliases
        conn.execute("INSERT INTO pages VALUES (?, ?)", (page_id, "{}"))
        self._save(conn, page)
        return page

    def create(self, data: dict) -> dict:
        self._require_writer()
        _fields(data, {"title", "folder", "tags", "body", "audience"})
        fields = {"title": _title(data.get("title")), "folder": _folder(data.get("folder", "")),
                  "tags": _tags(data.get("tags", [])), "body": _text(data.get("body"), MAX_BODY, "正文"),
                  "audience": _audience(data.get("audience"), self.reader)}
        with self._database(write=True) as conn:
            return self._detail(conn, self._insert(conn, **fields))

    def import_notes(self, data: dict) -> dict:
        """Import only Markdown values already read by the caller, without fetching resources."""
        self._require_writer()
        _fields(data, {"source", "notes", "folder", "onConflict", "importId"})
        source, notes, conflict = data.get("source"), data.get("notes"), data.get("onConflict")
        if not isinstance(source, dict) or set(source) != {"type", "name"}:
            _fail("invalid", "必须提供 Markdown 文件来源类型和名称")
        source_type = source["type"]
        if source_type not in ("files", "obsidian", "github"):
            _fail("wiki_import_unsupported", "目前支持 Markdown 文件、Obsidian 和 GitHub 笔记", status=409)
        if source_type == "github" and not self.reader.actor.is_owner:
            _fail("forbidden", "GitHub 导入需要工作区所有者", status=403)
        source_name = _text(source["name"], 300, "来源名称", required=True).strip()
        if conflict not in ("keep_both", "skip") or not isinstance(notes, list) or not 1 <= len(notes) <= _IMPORT_NOTE_LIMIT:
            _fail("invalid", "请提供 1 到 200 条笔记和有效的同名处理方式")
        import_id = _text(data["importId"], 128, "导入编号", required=True) if "importId" in data else None
        folder = _folder(data.get("folder", ""))
        prepared = [_import_note(note, folder) for note in notes]
        actor = self.reader.actor
        attachments = {aid for note in prepared if isinstance(note, dict) for aid in note["attachments"].values()}
        if attachments and not actor.is_owner:
            _fail("forbidden", "只有工作区所有者能引用私有 Drive 附件", status=403)
        if len(attachments) > _IMPORT_ATTACHMENT_LIMIT:
            _fail("invalid", "每批最多引用 300 个 Drive 附件")
        digest = _import_digest(data)
        batch = (actor.kind, actor.id, import_id, digest)
        group_id = _import_digest([actor.kind, actor.id, import_id]) if import_id is not None else uuid.uuid4().hex
        provenance = {"sourceType": source_type, "sourceName": source_name, "importId": group_id}
        # The existing Drive upload and trash operations use the same outer lock.
        lease = home_maintenance(self.root) if attachments else nullcontext()
        try:
            with lease, self._database(write=True) as conn:
                previous = None if import_id is None else conn.execute(
                    "SELECT receipt FROM import_batches WHERE actor_kind = ? AND actor_id = ? AND import_id = ? AND digest = ?",
                    batch,
                ).fetchone()
                if previous is None:
                    if attachments:
                        uploads = ArtifactStore(self.root, desktop_uploads=True)
                        if not all(uploads.has_uploaded_file(aid, 1) for aid in attachments):
                            _fail("wiki_attachment_unavailable", "部分 Drive 附件不存在或暂不可引用", status=409)
                    receipt = self._import_batch(conn, prepared, conflict, provenance)
                    if import_id is not None:
                        conn.execute("INSERT INTO import_batches VALUES (?, ?, ?, ?, ?)", (*batch, json.dumps(receipt)))
                else:
                    receipt = json.loads(previous["receipt"])
                return self._import_result(conn, notes, receipt)
        except HomeMaintenanceError:
            _fail("unavailable", "工作区正在处理其他变更，请稍后重试", status=409)

    def _import_batch(self, conn, notes, conflict, provenance):
        rules = self._folder_rules(conn)
        for folder in {note["folder"] for note in notes if isinstance(note, dict)}:
            self._require_destination(folder, rules)
        visible = {_fold(page["title"]) for page in self._all(conn)
                   if not page.get("deletedAt") and self.reader.sees(page, rules)}
        receipt = {"created": [], "skipped": [], "failed": []}
        for index, note in enumerate(notes):
            if isinstance(note, str):
                receipt["failed"].append((index, note))
                continue
            title = note["title"]
            if _fold(title) in visible and conflict == "skip":
                receipt["skipped"].append(index)
                continue
            count = 1
            while _fold(note["title"]) in visible:
                count += 1
                suffix = f" ({count})"
                note["title"] = title[:200 - len(suffix)].rstrip() + suffix
            visible.add(_fold(note["title"]))
            receipt["created"].append(self._insert(conn, **note, provenance=provenance, rules=rules)["id"])
        return receipt

    def _import_result(self, conn, notes, receipt):
        rules = self._folder_rules(conn)
        created = []
        for page_id in receipt["created"]:
            row = conn.execute("SELECT snapshot FROM pages WHERE id = ?", (page_id,)).fetchone()
            if row is not None:
                page = json.loads(row["snapshot"])
                if not page.get("deletedAt") and self.reader.sees(page, rules):
                    created.append(self._summary(self._with_folder_path(page, rules)))
        return {"created": created, "skipped": [notes[index]["title"] for index in receipt["skipped"]],
                "failed": [{"title": notes[index]["title"], "reason": reason} for index, reason in receipt["failed"]]}

    def update(self, slug: str, data: dict) -> dict:
        _fields(data, {"body", "baseVersion", "title", "folder", "tags", "note"})
        version = data.get("baseVersion")
        if type(version) is not int or version < 1:
            _fail("invalid", "必须提供编辑时的页面版本")
        note = _text(data["note"], 500, "版本说明") if "note" in data else None
        with self._database(write=True) as conn:
            page = self._page(conn, slug, edit=True)
            if page["version"] != version:
                _fail("version_conflict", "页面已经更新，请重新读取后编辑", status=409)
            page["body"] = _text(data.get("body"), MAX_BODY, "正文")
            return self._change(conn, page, data, note)

    def append(self, slug: str, text: str, source: dict) -> dict:
        """Append one attributed selection and its revision in a single page transaction."""
        block = _text(text, MAX_BODY, "摘录", required=True).rstrip("\n") + "\n"
        digest = hashlib.sha256(block.encode("utf-8")).hexdigest()
        with self._database(write=True) as conn:
            page = self._page(conn, slug, edit=True)
            key = (page["id"], source["channelId"], source["messageId"], digest)
            recorded = conn.execute(
                "SELECT 1 FROM message_sources"
                " WHERE page_id = ? AND channel_id = ? AND message_id = ? AND content_hash = ?", key
            ).fetchone()
            body = page["body"]
            if recorded is not None and block in body:
                return self._detail(conn, page)
            if body and not body.endswith("\n\n"):
                body += "\n" if body.endswith("\n") else "\n\n"
            page["body"] = _text(body + block, MAX_BODY, "正文")
            conn.execute(
                "INSERT OR IGNORE INTO message_sources VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*key, block, source["excerpt"], source["at"]),
            )
            self._save(conn, page)
            return self._detail(conn, page)

    def _change(self, conn, page: dict, data: dict, note: str | None = None) -> dict:
        rules = self._folder_rules(conn)
        if "folder" in data:
            folder = _folder(data["folder"])
            self._require_destination(folder, rules)
            before = self.reader.member_readers(page, rules)
            after = self.reader.member_readers(page | {"folder": folder}, rules)
            if before is not None and (after is None or after - before):
                _fail("wiki_audience_expansion", "移动页面会扩大可见范围", status=409)
            if before != after and not self.reader.actor.is_owner:
                _fail("forbidden", "只有所有者能移动页面并收紧可见范围", status=403)
            page["folder"] = folder
        if "title" in data:
            page["title"] = _title(data["title"])
            page["slug"] = _page_slug(page, rules, self.reader.role_members)
        if "tags" in data:
            page["tags"] = _tags(data["tags"])
        self._save(conn, page, note)
        return self._detail(conn, page)

    def change(self, slug: str, attribute: str, value: Any) -> dict:
        with self._database(write=True) as conn:
            page = self._page(conn, slug, edit=True)
            if attribute in ("locked", "pinned"):
                if type(value) is not bool:
                    _fail("invalid", "必须指定开启或关闭")
                if attribute == "locked" and not self.reader.can_manage:
                    _fail("forbidden", "只有管理设置的成员能锁定页面", status=403)
                page[attribute] = value
                self._save(conn, page)
                return self._detail(conn, page)
            return self._change(conn, page, {attribute: value})

    def narrow_audience(self, slug: str, data: dict) -> dict:
        if not self.reader.actor.is_owner:
            _fail("forbidden", "只有所有者能更改 Wiki 页面的可见范围", status=403)
        _fields(data, {"audience", "agentIds", "editors", "agentEditorIds", "allowExpand"})
        allow_expand = bool(data.get("allowExpand", False))
        if "audience" not in data:
            _fail("invalid", "必须提供 Wiki 页面的可见范围")
        if data.get("agentEditorIds") not in (None, []):
            _fail("wiki_audience_unsupported", "页面智能体编辑权限暂不支持", status=409)
        audience = _acl_choice(data["audience"], self.reader, label="Wiki 页面可见范围", allow_empty=False)
        editors = _acl_choice(data.get("editors"), self.reader, label="Wiki 页面编辑范围", allow_empty=True)

        with self._database(write=True) as conn:
            page = self._page(conn, slug)
            req_agents = data.get("agentIds")
            if req_agents not in (None, []) and req_agents != page_agents(page):
                _fail("wiki_audience_unsupported", "页面智能体权限请通过智能体授权入口设置", status=409)
            rules = self._folder_rules(conn)
            inherited = _folder_people(page["folder"], rules, self.reader.role_members)
            new_people = _expand_acl(audience, self.reader.role_members)
            if (not allow_expand and inherited is not None and new_people is not None
                    and new_people - {self.reader.owner_id} - inherited):
                _fail("wiki_audience_expansion", "页面可见范围不能超出文件夹的可见范围", status=409)
            previous = page["audience"]
            prev_people = _expand_acl(previous, self.reader.role_members)
            if not allow_expand and prev_people is not None:
                if new_people is None or new_people - {self.reader.actor.id} - prev_people:
                    _fail("wiki_audience_expansion", "此处只能收紧页面可见范围", status=409)
            changed_aud = audience != previous
            changed_ed = editors != page.get("editors")
            if not changed_aud and not changed_ed:
                return self._detail(conn, page)
            if changed_aud:
                page["audience"] = audience
            if changed_ed:
                if editors is None:
                    page.pop("editors", None)
                else:
                    page["editors"] = editors
            note = "调整页面可见范围" if (changed_aud and allow_expand) else (
                "收紧页面可见范围" if changed_aud else "更新页面编辑权限"
            )
            self._save(conn, page, note)
            return self._detail(conn, page)

    def remove(self, slug: str) -> None:
        with self._database(write=True) as conn:
            page = self._page(conn, slug, edit=True)
            page["deletedAt"] = _now()
            self._save(conn, page)

    def set_agents(self, data: dict, *, known_agents: frozenset[str] = frozenset()) -> dict:
        """哪些 agent 能读这几页（null：每个 agent；[]：都不能）。只有对全体成员公开的页面能开放给 agent：
        只给部分人看的内容，经 agent 一转就到了别人眼前。"""
        self._require_writer()
        if set(data) != {"ids", "agentIds"}:
            _fail("invalid", "必须提供 Wiki 页面和智能体范围")
        selected = _ids(data["ids"])
        agent_ids = data["agentIds"]
        if agent_ids is not None and (not isinstance(agent_ids, list) or len(agent_ids) > 200
                                      or any(not isinstance(agent_id, str) or not agent_id for agent_id in agent_ids)):
            _fail("invalid", "智能体范围无效")
        if agent_ids is not None and set(agent_ids) - known_agents:
            _fail("invalid", "有不认识的 agent，或者它不读 Wiki（主助理读不到 Wiki）")
        chosen = None if agent_ids is None else sorted(set(agent_ids))
        with self._database(write=True) as conn:
            rules = self._folder_rules(conn)
            changed, failed = 0, []
            for page in self._all(conn):
                if page["id"] not in selected or page.get("deletedAt") or not self.reader.sees(page, rules):
                    continue
                if not self.reader.edits(page, rules):
                    failed.append({"id": page["id"], "title": page["title"], "code": "forbidden"})
                    continue
                if chosen != [] and _page_people(page, rules, self.reader.role_members) is not None:
                    failed.append({"id": page["id"], "title": page["title"], "code": "wiki.agents_need_everyone"})
                    continue
                if page_agents(page) != chosen:
                    page["agents"] = chosen
                    self._save(conn, page)
                    changed += 1
            return {"changed": changed, "failed": failed}

    def remove_many(self, data: dict) -> dict:
        self._require_writer()
        if set(data) == {"ids"}:
            ids = _ids(data["ids"])
        elif set(data) == {"folder"}:
            ids = None
            folder = _folder(data["folder"])
        else:
            _fail("wiki_import_unavailable", "当前只支持按页面或文件夹移入回收站", status=409)
        with self._database(write=True) as conn:
            rules = self._folder_rules(conn)
            pages = [page for page in self._all(conn) if not page.get("deletedAt") and self.reader.sees(page, rules)
                     and (page["id"] in ids if ids is not None else _in_folder(page["folder"], folder))]
            changed = 0
            for page in pages:
                if self.reader.edits(page, rules):
                    page["deletedAt"] = _now()
                    self._save(conn, page)
                    changed += 1
            return {"deleted": changed, "kept": (len(ids) if ids is not None else len(pages)) - changed}

    def restore(self, ids: Any) -> dict:
        self._require_writer()
        selected = _ids(ids)
        with self._database(write=True) as conn:
            rules = self._folder_rules(conn)
            restored = 0
            failed = []
            for page in self._all(conn):
                if page["id"] not in selected or not self.reader.sees(page, rules) or not _recently_deleted(page):
                    continue
                if not self.reader.edits(page, rules):
                    failed.append({"id": page["id"], "title": page["title"], "code": "forbidden"})
                    continue
                page["deletedAt"] = None
                self._save(conn, page)
                restored += 1
            return {"restored": restored, "kept": len(selected) - restored, "failed": failed}

    def purge(self, data: dict) -> dict:
        if not self.reader.actor.is_owner:
            _fail("forbidden", "只有所有者能永久删除页面", status=403)
        _fields(data, {"ids"})
        selected = _ids(data["ids"]) if "ids" in data else None
        with self._database(write=True) as conn:
            targets = [page["id"] for page in self._all(conn) if page.get("deletedAt")
                       and (selected is None or page["id"] in selected)]
            for page_id in targets:
                _delete_page_chunks(conn, page_id)
            conn.executemany("DELETE FROM pages WHERE id = ?", [(page_id,) for page_id in targets])
            return {"purged": len(targets), "kept": 0 if selected is None else len(selected) - len(targets)}

    def history(self, slug: str) -> dict:
        with self._database() as conn:
            page = self._page(conn, slug)
            versions = [{"version": row["version"], "at": row["at"], "author": json.loads(row["author"]),
                         "note": row["note"]} for row in conn.execute(
                "SELECT version, at, author, note FROM revisions WHERE page_id = ? ORDER BY version DESC",
                (page["id"],),
            )]
        return {"versions": versions}

    def version(self, slug: str, version: int) -> dict:
        with self._database() as conn:
            page = self._page(conn, slug)
            if not 1 <= version <= page["version"]:
                _fail("not_found", "没有这个页面版本", status=404)
            row = conn.execute("SELECT body FROM revisions WHERE page_id = ? AND version = ?",
                               (page["id"], version)).fetchone()
            if row is None:
                _fail("not_found", "没有这个页面版本", status=404)
            return {"version": version, "body": row["body"]}

    def context(self, slug: str, on: bool) -> dict:
        with self._database() as conn:
            page = self._page(conn, slug, edit=True)
            if on:
                _fail("wiki_context_unavailable", "当前 Wiki 页面不会进入智能体上下文", status=409)
            return self._detail(conn, page)
