"""看板的存储：``.vortoone/board.sqlite3``。

只存数据与做形状核对；谁能看、谁能改由调用方（web/app_board.py）按成员登记处的规矩判断。
每张卡片有空间内递增的编号（#1、#2…）。看板列固定属于五个阶段之一，卡片移到哪一列就取那一列的阶段。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from src.utils.state_dir import state_dir
from src.workflow.tasks.tasks import TASK_STATE_LOCK

STAGES = ("todo", "in_progress", "in_review", "done", "canceled")
PRIORITIES = ("low", "normal", "high", "urgent")
_PRIORITY_ALIASES = {"p0": "urgent", "p1": "high", "p2": "normal", "idea": "low"}


def _priority(raw: Any, *, default: str = "normal") -> str:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        raise BoardError("优先级只能是 low、normal、high 或 urgent")
    key = raw.strip().lower()
    value = _PRIORITY_ALIASES.get(key, key)
    if value not in PRIORITIES:
        raise BoardError("优先级只能是 low、normal、high 或 urgent")
    return value
MAX_TITLE, MAX_DESCRIPTION, MAX_CRITERIA, MAX_CRITERION = 200, 20000, 30, 500
MAX_LABELS, MAX_LABEL, MAX_COMMENT = 20, 40, 10000
_LOCK = threading.RLock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS issues (
    id TEXT PRIMARY KEY,
    number INTEGER NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    column_id TEXT,
    board_rank REAL NOT NULL DEFAULT 0,
    priority TEXT NOT NULL DEFAULT 'normal',
    project_id TEXT,
    assignee TEXT,
    labels TEXT NOT NULL DEFAULT '[]',
    due_date TEXT,
    criteria TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '{"type": "manual"}',
    channel_id TEXT,
    audience TEXT NOT NULL DEFAULT '{"mode": "everyone", "userIds": [], "channelId": null}',
    github_url TEXT,
    parent_id TEXT,
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS issue_number_counter (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_number INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS activity (
    id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    author TEXT NOT NULL,
    text TEXT NOT NULL,
    event TEXT,
    params TEXT,
    auto INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS activity_of_issue ON activity(issue_id, created);
CREATE TABLE IF NOT EXISTS columns (
    id TEXT PRIMARY KEY,
    stage TEXT NOT NULL,
    name TEXT,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    color TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_recommendation_dispatches (
    id TEXT PRIMARY KEY,
    plan TEXT NOT NULL,
    receipt TEXT
);
CREATE TABLE IF NOT EXISTS channel_message_tasks (
    actor_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    issue_id TEXT NOT NULL UNIQUE,
    task_id TEXT UNIQUE,
    state TEXT NOT NULL DEFAULT 'todo',
    submitted INTEGER NOT NULL DEFAULT 0,
    follow_dispatch INTEGER NOT NULL DEFAULT 1,
    revision INTEGER NOT NULL DEFAULT 1,
    review_actor_id TEXT,
    PRIMARY KEY (actor_id, client_id)
);
CREATE TABLE IF NOT EXISTS channel_intakes (
    execution_id TEXT PRIMARY KEY,
    channel_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    project TEXT NOT NULL,
    issue_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    prior_task_id TEXT
);
CREATE INDEX IF NOT EXISTS channel_intake_topic ON channel_intakes(channel_id, thread_id, project);
CREATE TABLE IF NOT EXISTS channel_intake_blocks (
    issue_id TEXT PRIMARY KEY REFERENCES issues(id) ON DELETE CASCADE,
    execution_id TEXT NOT NULL REFERENCES channel_intakes(execution_id) ON DELETE CASCADE,
    round INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_additions (
    channel_id TEXT NOT NULL,
    staff TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    digest TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    issue_id TEXT NOT NULL,
    source_task TEXT NOT NULL,
    source_round INTEGER NOT NULL,
    awaiting_quota INTEGER NOT NULL DEFAULT 0,
    next_task TEXT,
    withdrawn INTEGER NOT NULL DEFAULT 0,
    applied_revision INTEGER,
    PRIMARY KEY (channel_id, staff, message_id)
);
CREATE INDEX IF NOT EXISTS additions_source ON channel_additions(source_task, sequence);
CREATE INDEX IF NOT EXISTS additions_issue ON channel_additions(issue_id) WHERE applied_revision IS NULL AND withdrawn = 0;
CREATE INDEX IF NOT EXISTS additions_next ON channel_additions(next_task) WHERE next_task IS NOT NULL;
CREATE TABLE IF NOT EXISTS channel_delivery_reviews (
    delivery_id TEXT PRIMARY KEY,
    summary TEXT NOT NULL,
    execution_id TEXT NOT NULL,
    execution_round INTEGER NOT NULL,
    channel_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    project TEXT NOT NULL,
    branch TEXT NOT NULL,
    issue_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    UNIQUE (execution_id, execution_round),
    UNIQUE (issue_id, revision)
);
CREATE INDEX IF NOT EXISTS channel_review_branch ON channel_delivery_reviews(channel_id, thread_id, project, branch);
"""


class BoardError(ValueError):
    """形状不对或引用不存在。"""


class WorkChanged(BoardError):
    """The channel work or its submitted version changed while a decision was pending."""


class CriterionChanged(BoardError):
    def __init__(self):
        super().__init__("这条验收项的内容已变更，请核对后重试")


def _check_criterion_text(criterion: Dict[str, Any], expected: Any) -> None:
    if expected is None:
        return
    if not isinstance(expected, str):
        raise BoardError("expectedText 要是文字")
    if criterion["text"] != expected:
        raise CriterionChanged()


class NotFound(LookupError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _after(previous: str) -> str:
    """Two edits in one millisecond must not share an optimistic concurrency token."""
    now = _now()
    if now > previous:
        return now
    stamp = datetime.fromisoformat(previous.replace("Z", "+00:00")) + timedelta(milliseconds=1)
    return stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _actor(value: Any) -> Dict[str, str]:
    if (not isinstance(value, dict) or set(value) != {"type", "id"} or value["type"] not in ("person", "agent")
            or not isinstance(value["id"], str) or not value["id"] or len(value["id"]) > 120):
        raise BoardError("负责人要写成 {type: person|agent, id}")
    return {"type": value["type"], "id": value["id"]}


def _text(value: Any, limit: int, what: str, *, required: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise BoardError(f"{what}无效或超过 {limit} 字")
    clean = value.strip()
    if required and not clean:
        raise BoardError(f"{what}不能为空")
    return clean


def _labels(value: Any) -> List[str]:
    if not isinstance(value, list) or len(value) > MAX_LABELS:
        raise BoardError(f"标签最多 {MAX_LABELS} 个")
    return list(dict.fromkeys(_text(item, MAX_LABEL, "标签", required=True) for item in value))


def _due(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as error:
        raise BoardError("截止日期要写成 YYYY-MM-DD") from error


def _url(value: Any) -> Optional[str]:
    if value in (None, ""):
        return None
    text = _text(value, 500, "链接")
    if not text.startswith("https://github.com/"):
        raise BoardError("只能链接到 GitHub")
    return text


class Board:
    def __init__(self, root: str):
        self.root = root
        self.path = state_dir(root) / "board.sqlite3"

    # ── 连接 ──────────────────────────────────────────────────────────────────
    @contextmanager
    def _db(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        path = Path(self.path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            if path.is_symlink():
                raise BoardError("看板记录不能是符号链接")
            if not path.exists():
                os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600))
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON")
                conn.executescript("BEGIN;" + _SCHEMA + "COMMIT;")
                task_columns = {col["name"] for col in conn.execute("PRAGMA table_info(channel_message_tasks)")}
                if not {"revision", "review_actor_id"} <= task_columns:
                    conn.execute("BEGIN IMMEDIATE")
                    task_columns = {col["name"] for col in conn.execute("PRAGMA table_info(channel_message_tasks)")}
                    if "revision" not in task_columns:
                        conn.execute("ALTER TABLE channel_message_tasks ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
                    if "review_actor_id" not in task_columns:
                        conn.execute("ALTER TABLE channel_message_tasks ADD COLUMN review_actor_id TEXT")
                    conn.commit()
                if write:
                    conn.execute("BEGIN IMMEDIATE")
                if conn.execute("SELECT count(*) FROM columns").fetchone()[0] == 0:
                    conn.executemany("INSERT INTO columns(id, stage, name, position) VALUES(?, ?, NULL, ?)",
                                     [(f"col-{stage}", stage, index) for index, stage in enumerate(STAGES)])
                yield conn

    # ── 读 ────────────────────────────────────────────────────────────────────
    @staticmethod
    def _row(row: sqlite3.Row) -> Dict[str, Any]:
        return {"id": row["id"], "number": row["number"], "title": row["title"], "description": row["description"],
                "status": row["status"], "columnId": row["column_id"], "boardRank": row["board_rank"],
                "priority": row["priority"], "projectId": row["project_id"],
                "assignee": json.loads(row["assignee"]) if row["assignee"] else None,
                "labels": json.loads(row["labels"]), "dueDate": row["due_date"],
                "criteria": json.loads(row["criteria"]), "createdBy": json.loads(row["created_by"]),
                "source": json.loads(row["source"]), "channelId": row["channel_id"],
                "audience": json.loads(row["audience"]), "githubUrl": row["github_url"],
                "parentIssueId": row["parent_id"], "createdAt": row["created"], "updatedAt": row["updated"]}

    def issues(self) -> List[Dict[str, Any]]:
        with self._db() as conn:
            return [self._row(row) for row in conn.execute("SELECT * FROM issues ORDER BY board_rank, number")]

    def read_issues(self) -> List[Dict[str, Any]]:
        """Read recent work first without creating a board for a status query."""
        with self._readonly() as conn:
            if conn is None:
                return []
            return [self._row(row) for row in conn.execute("SELECT * FROM issues ORDER BY updated DESC, number DESC")]

    def issue(self, issue_id: str) -> Dict[str, Any]:
        with self._db() as conn:
            return self._issue(conn, issue_id)

    @contextmanager
    def _readonly(self):
        if self.path.is_symlink():
            raise BoardError("看板记录不能是符号链接")
        if not self.path.is_file():
            yield None
            return
        try:
            with _LOCK, closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
                conn.row_factory = sqlite3.Row
                yield conn
        except sqlite3.Error as error:
            raise BoardError("看板记录暂时不可用") from error

    def read_issue(self, issue_id: str) -> Dict[str, Any] | None:
        """Look up an exact issue without initializing a missing board."""
        try:
            with self._readonly() as conn:
                return self._issue(conn, issue_id) if conn is not None else None
        except NotFound:
            return None

    def _issue(self, conn: sqlite3.Connection, issue_id: str) -> Dict[str, Any]:
        row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
        if row is None:
            raise NotFound("没有这张卡片")
        return self._row(row)

    @contextmanager
    def locked_issue(self, issue_id: str) -> Iterator[Dict[str, Any]]:
        """Keep an issue's audience stable through an operation in a related store."""
        with self._db(write=True) as conn:
            yield self._issue(conn, issue_id)

    @contextmanager
    def locked_issues(self, ids: set[str]) -> Iterator[Dict[str, Dict[str, Any]]]:
        """Snapshot several current issue audiences while projecting related state."""
        keys = sorted(ids)
        with self._db(write=True) as conn:
            issues = {}
            for offset in range(0, len(keys), 200):
                batch = keys[offset:offset + 200]
                markers = ", ".join("?" for _ in batch)
                for row in conn.execute(f"SELECT * FROM issues WHERE id IN ({markers})", batch):
                    issues[row["id"]] = self._row(row)
            yield issues

    def by_number(self, number: int) -> Dict[str, Any]:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM issues WHERE number = ?", (number,)).fetchone()
        if row is None:
            raise NotFound("没有这张卡片")
        return self._row(row)

    def children(self, issue_id: str) -> List[Dict[str, Any]]:
        with self._db() as conn:
            return [self._row(row) for row in conn.execute(
                "SELECT * FROM issues WHERE parent_id = ? ORDER BY number", (issue_id,))]

    def columns(self) -> List[Dict[str, Any]]:
        with self._db() as conn:
            return [{"id": row["id"], "stage": row["stage"], "name": row["name"], "position": row["position"]}
                    for row in conn.execute("SELECT * FROM columns ORDER BY position, id")]

    def projects(self) -> List[Dict[str, Any]]:
        with self._db() as conn:
            return [{"id": row["id"], "name": row["name"], "color": row["color"], "archived": bool(row["archived"])}
                    for row in conn.execute("SELECT * FROM projects ORDER BY archived, name")]

    def activity(self, issue_id: str) -> List[Dict[str, Any]]:
        self.issue(issue_id)
        with self._db() as conn:
            return [{"id": row["id"], "kind": row["kind"], "author": json.loads(row["author"]), "text": row["text"],
                     **({"event": row["event"], "textCode": row["event"],
                         "textParams": json.loads(row["params"] or "{}")} if row["event"] else {}),
                     **({"auto": True} if row["auto"] else {}), "createdAt": row["created"]}
                    for row in conn.execute("SELECT * FROM activity WHERE issue_id = ? ORDER BY created, id",
                                            (issue_id,))]

    def recent_comments(self, issue_id: str) -> List[dict]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT id, author, text, created FROM activity WHERE issue_id = ? AND kind = 'comment' "
                "ORDER BY created DESC, rowid DESC LIMIT 10", (issue_id,))
            return [{"id": row["id"], "author": json.loads(row["author"]), "text": row["text"],
                     "createdAt": row["created"]} for row in rows][::-1]

    def workbench_meta(self, issues: list[dict], *, conn=None) -> dict:
        """Latest assignment and protected dispatch for a visible batch, or within a write transaction."""
        if not issues:
            return {}
        if conn is None:
            with self._db() as db:
                return self.workbench_meta(issues, conn=db)
        cards = {issue["id"]: issue for issue in issues}
        rows = conn.execute(
            "WITH visible AS (SELECT value AS id FROM json_each(?)), latest AS ("
            "SELECT issue_id, max(rowid) AS stamp FROM activity WHERE event IN ('assigned','unassigned') "
            "AND issue_id IN (SELECT id FROM visible) GROUP BY issue_id) "
            "SELECT v.id, a.author, a.event, a.params, j.task_id FROM visible v "
            "LEFT JOIN latest l ON l.issue_id = v.id LEFT JOIN activity a ON a.rowid = l.stamp "
            "LEFT JOIN channel_message_tasks j ON j.issue_id = v.id AND j.follow_dispatch = 1",
            (json.dumps(list(cards)),))
        result = {}
        for row in rows:
            issue = cards[row["id"]]
            by = None
            if issue["assignee"]:
                if not row["event"]:
                    by = issue["createdBy"]
                elif row["event"] == "assigned" and json.loads(row["params"]) == issue["assignee"]:
                    by = json.loads(row["author"])
            result[row["id"]] = (by, bool(row["task_id"]))
        return result

    def workbench_action(self, issue_id: str, author: dict, body: dict, authorize) -> dict:
        """Authorize against the same assignment, revision and dispatch that the action will update."""
        with TASK_STATE_LOCK, self._db(write=True) as conn:
            issue = self._issue(conn, issue_id)
            authorize(issue, self.workbench_meta([issue], conn=conn)[issue_id])
            action = body["action"]
            at = _after(issue["updatedAt"])
            if action == "criterion":
                self._tick(conn, issue, body["criterionId"], body["done"], author, body["text"], at)
            else:
                if action != "comment":
                    stage = {"start": "in_progress", "submit": "in_review",
                             "accept": "done", "return": "in_progress"}[action]
                    conn.execute("UPDATE issues SET status = ?, column_id = ? WHERE id = ?",
                                 (stage, self._column_for(conn, stage), issue_id))
                    self._event(conn, issue_id, author, "status_changed", f"moved it to {stage}",
                                {"from": issue["status"], "to": stage})
                if body.get("text"):
                    self._comment(conn, issue_id, author, body["text"], at)
                conn.execute("UPDATE issues SET updated = ? WHERE id = ?", (at, issue_id))
            return self._issue(conn, issue_id)

    # ── 写：卡片 ──────────────────────────────────────────────────────────────
    def _column_for(self, conn, stage: str) -> str:
        row = conn.execute("SELECT id FROM columns WHERE stage = ? ORDER BY position LIMIT 1", (stage,)).fetchone()
        return row["id"] if row else f"col-{stage}"

    def _event(self, conn, issue_id: str, author: Dict[str, str], event: str, text: str,
               params: Optional[Dict[str, str]] = None, *, auto: bool = False) -> None:
        conn.execute("INSERT INTO activity(id, issue_id, kind, author, text, event, params, auto, created) "
                     "VALUES(?, ?, 'event', ?, ?, ?, ?, ?, ?)",
                     (uuid.uuid4().hex, issue_id, json.dumps(author), text, event, json.dumps(params or {}),
                      int(auto), _now()))

    def _check_project(self, conn, project_id: Any) -> Optional[str]:
        if project_id is None:
            return None
        if not isinstance(project_id, str) or conn.execute(
                "SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
            raise BoardError("没有这个项目")
        return project_id

    @staticmethod
    def _criteria(items: Any, previous: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        if not isinstance(items, list) or len(items) > MAX_CRITERIA:
            raise BoardError(f"验收项最多 {MAX_CRITERIA} 条")
        kept = {item["id"]: item for item in previous or []}
        result = []
        for item in items:
            if isinstance(item, str):
                item = {"text": item}
            if not isinstance(item, dict) or set(item) - {"id", "text"}:
                raise BoardError("验收项要写成文字")
            text = _text(item.get("text"), MAX_CRITERION, "验收项", required=True)
            old = kept.get(item.get("id")) if item.get("id") else None
            result.append({"id": old["id"], "text": text, "done": old["done"], "doneBy": old.get("doneBy")}
                          if old else {"id": uuid.uuid4().hex[:12], "text": text, "done": False, "doneBy": None})
        return result

    @staticmethod
    def _keep_issue_number(conn, number: int) -> None:
        conn.execute(
            "INSERT INTO issue_number_counter(id, last_number) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET last_number = max(last_number, excluded.last_number)", (number,))

    def _insert_issue(self, conn, author: Dict[str, str], body: Dict[str, Any], audience: Dict[str, Any],
                      stage: str = "todo", *, source: Optional[Dict[str, Any]] = None,
                      issue_id: str | None = None) -> Dict[str, Any]:
        title = _text(body.get("title"), MAX_TITLE, "标题", required=True)
        description = _text(body.get("description") or "", MAX_DESCRIPTION, "说明")
        priority = _priority(body.get("priority"))
        assignee = _actor(body["assignee"]) if body.get("assignee") else None
        number = conn.execute(
            "SELECT max(coalesce((SELECT last_number FROM issue_number_counter WHERE id = 1), 0), "
            "coalesce((SELECT max(number) FROM issues), 0)) + 1").fetchone()[0]
        self._keep_issue_number(conn, number)
        issue_id, now = issue_id or uuid.uuid4().hex, _now()
        rank = conn.execute("SELECT coalesce(max(board_rank), 0) + 1 FROM issues").fetchone()[0]
        conn.execute(
            "INSERT INTO issues(id, number, title, description, status, column_id, board_rank, priority, project_id,"
            " assignee, labels, due_date, criteria, created_by, audience, github_url, parent_id, created, updated,"
            " source, channel_id) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (issue_id, number, title, description, stage, self._column_for(conn, stage), rank, priority,
             self._check_project(conn, body.get("projectId")), json.dumps(assignee) if assignee else None,
             json.dumps(_labels(body.get("labels") or [])), _due(body.get("dueDate")),
             json.dumps(self._criteria(body.get("criteria") or [])), json.dumps(author), json.dumps(audience),
             _url(body.get("githubUrl")), body.get("parentIssueId"), now, now,
             json.dumps(source or {"type": "manual"}), (source or {}).get("channelId")))
        self._event(conn, issue_id, author, "created", "created this task")
        return self._row(conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone())

    def create(self, author: Dict[str, str], body: Dict[str, Any], *, audience: Dict[str, Any]) -> Dict[str, Any]:
        with self._db(write=True) as conn:
            return self._insert_issue(conn, author, body, audience)

    def create_from_message(self, author, body, source, *, client_id, fingerprint, text_delivery=False):
        """Create the issue and reserve its submission together, including concurrent retries."""
        with self._db() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            saved = conn.execute("SELECT * FROM channel_message_tasks WHERE actor_id = ? AND client_id = ?",
                                 (author["id"], client_id)).fetchone()
            if saved is not None:
                if saved["fingerprint"] != fingerprint:
                    raise BoardError("同一次提交的任务内容发生变化")
                row = conn.execute("SELECT * FROM issues WHERE id = ?", (saved["issue_id"],)).fetchone()
                if row is None:
                    raise NotFound("这个任务已被删除")
                return self._row(row), dict(saved)
            audience = {"mode": "people", "userIds": [], "channelId": source["channelId"]}
            issue = self._insert_issue(conn, author, body, audience, source=source)
            prefix = "task-report-" if text_delivery else "task-"
            task_id = prefix + issue["id"][:24] if body["assignee"]["type"] == "agent" else None
            conn.execute("INSERT INTO channel_message_tasks(actor_id, client_id, fingerprint, issue_id, task_id) "
                         "VALUES (?, ?, ?, ?, ?)", (author["id"], client_id, fingerprint, issue["id"], task_id))
            return issue, dict(conn.execute("SELECT * FROM channel_message_tasks WHERE issue_id = ?",
                                            (issue["id"],)).fetchone())

    def message_task(self, issue_id):
        with self._db() as conn:
            row = conn.execute("SELECT * FROM channel_message_tasks WHERE issue_id = ?", (issue_id,)).fetchone()
        return dict(row) if row is not None else None

    def paused_message_tasks(self, issue_ids: List[str]) -> Dict[str, dict]:
        """Fetch only current pause candidates for the visible cards, in a single query."""
        if not issue_ids:
            return {}
        with self._db() as conn:
            rows = conn.execute(
                "SELECT issue_id, task_id, state, follow_dispatch, actor_id, review_actor_id, revision "
                "FROM channel_message_tasks WHERE follow_dispatch = 1 AND state = 'paused' "
                "AND task_id IS NOT NULL AND issue_id IN (SELECT value FROM json_each(?))",
                (json.dumps(issue_ids),))
            return {row["issue_id"]: dict(row) for row in rows}

    def read_message_task(self, issue_id):
        """Look up the dispatch receipt without migrating a legacy board."""
        with self._readonly() as conn:
            if conn is None or not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'"
                                               " AND name = 'channel_message_tasks'").fetchone():
                return None
            row = conn.execute("SELECT * FROM channel_message_tasks WHERE issue_id = ?", (issue_id,)).fetchone()
            return {"revision": 1, **dict(row)} if row is not None else None

    def waiting_message_tasks(self, *, actor_id=None):
        """Read all current submissions for the owner or the original initiator."""
        if self.path.is_symlink():
            raise BoardError("看板记录不能是符号链接")
        if not self.path.is_file():
            return []
        with _LOCK, closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'"
                                " AND name = 'channel_message_tasks'").fetchone():
                return []
            task_columns = {column["name"] for column in conn.execute("PRAGMA table_info(channel_message_tasks)")}
            revision = "j.revision" if "revision" in task_columns else "1"
            review_actor = "COALESCE(j.review_actor_id, j.actor_id)" if "review_actor_id" in task_columns else "j.actor_id"
            sql = (f"SELECT i.*, j.actor_id, j.task_id, j.follow_dispatch, {review_actor} AS review_actor_id,"
                   f" {revision} AS dispatch_revision FROM channel_message_tasks j JOIN issues i ON i.id = j.issue_id"
                   " WHERE j.follow_dispatch = 1 AND j.state = 'in_review' AND j.task_id IS NOT NULL")
            if actor_id is not None:
                sql += f" AND {review_actor} = ?"
            return [(self._row(row), {"actor_id": row["actor_id"], "task_id": row["task_id"],
                     "review_actor_id": row["review_actor_id"],
                     "revision": row["dispatch_revision"], "follow_dispatch": row["follow_dispatch"]})
                    for row in conn.execute(sql, () if actor_id is None else (actor_id,))]

    @contextmanager
    def message_task_write(self, issue_id):
        """Keep the issue and its current review pointer stable through a ledger update."""
        with self._db(write=True) as conn:
            issue = self._issue(conn, issue_id)
            row = conn.execute("SELECT * FROM channel_message_tasks WHERE issue_id = ?", (issue_id,)).fetchone()
            yield conn, issue, dict(row) if row is not None else None

    def read_intake(self, execution_id, channel_id):
        """Never initialize a board while polling runs or replaying legacy tasks."""
        with self._readonly() as conn:
            if conn is None or not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'channel_intakes'").fetchone():
                return None
            row = conn.execute(
                "SELECT i.id, i.number, i.title, i.audience, j.state FROM channel_intakes r "
                "JOIN issues i ON i.id = r.issue_id AND i.channel_id = r.channel_id "
                "JOIN channel_message_tasks j ON j.issue_id = i.id "
                "WHERE r.execution_id = ? AND r.channel_id = ? AND j.follow_dispatch = 1 "
                "AND (j.task_id = r.execution_id OR j.state IN ('in_review', 'done'))",
                (execution_id, channel_id)).fetchone()
            if row and json.loads(row["audience"]) == {"mode": "people", "userIds": [], "channelId": channel_id}:
                return {"issueId": row["id"], "issueNumber": row["number"], "title": row["title"], "state": row["state"]}

    @contextmanager
    def _read_additions(self):
        """Old boards may have reviews but no additions. Polling must not migrate them."""
        with self._readonly() as conn:
            exists = conn is not None and conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'channel_additions'").fetchone()
            yield conn if exists else None

    def has_addition(self, channel, staff, message_id):
        """Keep the receipt after delivery or deletion so replay never dispatches it again."""
        with self._read_additions() as conn:
            return conn is not None and conn.execute(
                "SELECT 1 FROM channel_additions WHERE channel_id = ? AND staff = ? AND message_id = ?",
                (channel, staff, message_id)).fetchone() is not None

    def record_addition(self, *, task_id, number, channel, thread, project, actor_id, agent_id, staff,
                        message_id, sequence, reply_to, digest, execution_message=None):
        """Bind a visible message to the exact running intake. Caller verifies the live execution and author."""
        from src.workflow.board.channel_tasks import _work_scope

        with self._db(write=True) as conn:
            row = conn.execute(
                "SELECT i.*, r.scope FROM channel_intakes r JOIN channel_message_tasks j "
                "ON j.issue_id = r.issue_id AND j.task_id = r.execution_id "
                "JOIN issues i ON i.id = r.issue_id AND i.channel_id = r.channel_id "
                "WHERE r.execution_id = ? AND r.channel_id = ? AND r.thread_id = ? AND r.project = ? "
                "AND j.review_actor_id = ? AND j.follow_dispatch = 1 AND j.state = 'in_progress' "
                "AND i.status = 'in_progress'", (task_id, channel, thread, project, actor_id)).fetchone()
            if not row:
                return False
            issue = self._row(row)
            if (issue["assignee"] != {"type": "agent", "id": agent_id} or _work_scope(issue) != row["scope"]
                    or (reply_to and reply_to not in {issue["source"].get("messageId"), execution_message})):
                return False
            if not reply_to and conn.execute(
                "SELECT 1 FROM channel_intakes r JOIN channel_message_tasks j ON j.issue_id = r.issue_id "
                "JOIN issues i ON i.id = r.issue_id WHERE r.channel_id = ? AND r.thread_id = ? AND r.project = ? "
                "AND r.issue_id != ? AND j.follow_dispatch = 1 AND j.state IN ('in_progress', 'in_review') LIMIT 1",
                (channel, thread, project, issue["id"])).fetchone():
                return False
            return conn.execute(
                "INSERT INTO channel_additions(channel_id, staff, message_id, sequence, digest, actor_id, issue_id, "
                "source_task, source_round) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(channel_id, staff, message_id) DO NOTHING",
                (channel, staff, message_id, sequence, digest, actor_id, issue["id"], task_id, number)).rowcount == 1

    def additions_pending(self, issue_id):
        with self._read_additions() as conn:
            return conn is not None and conn.execute(
                "SELECT 1 FROM channel_additions WHERE issue_id = ? AND applied_revision IS NULL AND withdrawn = 0 LIMIT 1",
                (issue_id,)).fetchone() is not None

    def has_report(self, actor_id, client_id):
        with self._read_additions() as conn:
            return conn is not None and conn.execute(
                "SELECT 1 FROM channel_message_tasks WHERE actor_id = ? AND client_id = ? "
                "AND task_id GLOB 'task-report-*'", (actor_id, client_id)).fetchone() is not None

    def report_for_addition(self, channel, actor_id, staff, message_id, *, include_withdrawn=False):
        with self._read_additions() as conn:
            if conn is None:
                return None
            row = conn.execute(
                "SELECT source_task FROM channel_additions WHERE channel_id = ? AND actor_id = ? "
                "AND staff = ? AND message_id = ? AND source_task GLOB 'task-report-*' AND (withdrawn = 0 OR ?)",
                (channel, actor_id, staff, message_id, include_withdrawn)).fetchone()
            return row[0] if row else None

    def open_reports(self, channel, actor_id, agent_id):
        """Resolve only the sender's still attached drafts in this channel."""
        with self._read_additions() as conn:
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT i.assignee, i.source, j.task_id FROM issues i JOIN channel_message_tasks j "
                "ON i.id = j.issue_id WHERE i.channel_id = ? AND j.actor_id = ? AND j.follow_dispatch = 1 "
                "AND j.task_id GLOB 'task-report-*' AND j.state IN ('todo', 'in_progress', 'in_review')",
                (channel, actor_id))
            return [(row["task_id"], json.loads(row["source"])) for row in rows
                    if row["assignee"] and json.loads(row["assignee"]) == {"type": "agent", "id": agent_id}]

    def withdraw_report_addition(self, channel, actor_id, staff, message_id):
        with self._db(write=True) as conn:
            return conn.execute(
                "UPDATE channel_additions SET withdrawn = 1 WHERE channel_id = ? AND actor_id = ? "
                "AND staff = ? AND message_id = ? AND source_task GLOB 'task-report-*' "
                "AND withdrawn = 0 AND applied_revision IS NULL", (channel, actor_id, staff, message_id)).rowcount == 1

    def applied_report_additions(self, issue_id, task_id, revision):
        """Only committed revisions of this report can contribute review evidence."""
        with self._read_additions() as conn:
            if conn is None:
                return []
            return [dict(row) for row in conn.execute(
                "SELECT message_id, digest, applied_revision FROM channel_additions "
                "WHERE issue_id = ? AND source_task = ? AND withdrawn = 0 "
                "AND applied_revision <= ? ORDER BY sequence", (issue_id, task_id, revision))]

    def pending_report_tasks(self):
        with self._read_additions() as conn:
            if conn is None:
                return []
            return [row[0] for row in conn.execute(
                "SELECT DISTINCT a.source_task FROM channel_additions a JOIN channel_message_tasks j "
                "ON j.issue_id = a.issue_id AND j.task_id = a.source_task WHERE j.follow_dispatch = 1 "
                "AND a.source_task GLOB 'task-report-*' AND a.applied_revision IS NULL AND a.withdrawn = 0")]

    def record_report_addition(self, task_id, revision, issue_id, channel, actor_id, staff, row, digest):
        with self._db(write=True) as conn:
            saved = conn.execute(
                "INSERT INTO channel_additions(channel_id, staff, message_id, sequence, digest, actor_id, "
                "issue_id, source_task, source_round) SELECT ?, ?, ?, ?, ?, actor_id, issue_id, task_id, revision "
                "FROM channel_message_tasks WHERE task_id = ? AND revision = ? AND issue_id = ? AND actor_id = ? "
                "AND follow_dispatch = 1 AND state IN ('todo', 'in_progress', 'in_review') "
                "ON CONFLICT(channel_id, staff, message_id) DO NOTHING",
                (channel, staff, row["id"], row["sequence"], digest, task_id, revision, issue_id, actor_id))
            if not saved.rowcount:
                raise WorkChanged("工作已变化，请刷新后再补充")

    def pending_addition_tasks(self):
        with self._read_additions() as conn:
            if conn is None:
                return []
            return [row[0] for row in conn.execute(
                "SELECT DISTINCT a.source_task FROM channel_additions a JOIN channel_delivery_reviews d "
                "ON d.execution_id = a.source_task AND d.execution_round = a.source_round AND d.issue_id = a.issue_id "
                "JOIN issues i ON i.id = a.issue_id WHERE a.applied_revision IS NULL AND a.withdrawn = 0")]

    @staticmethod
    def _pending_additions(conn, task_id):
        return [dict(row) for row in conn.execute(
            "SELECT a.*, d.delivery_id, d.revision FROM channel_additions a LEFT JOIN channel_delivery_reviews d "
            "ON d.execution_id = a.source_task AND d.execution_round = a.source_round AND d.issue_id = a.issue_id "
            "WHERE a.source_task = ? AND a.applied_revision IS NULL AND a.withdrawn = 0 ORDER BY a.sequence", (task_id,))]

    def pending_additions(self, task_id):
        with self._read_additions() as conn:
            return self._pending_additions(conn, task_id) if conn is not None else []

    def reserve_additions(self, task_id, message_ids, next_task, card, revision):
        """Claim the exact observed batch and replace its pending review in one transaction."""
        from src.workflow.board.channel_tasks import _work_scope

        with self._db(write=True) as conn:
            rows = self._pending_additions(conn, task_id)
            if (not rows or [r["message_id"] for r in rows] != list(message_ids) or card["task"] != task_id
                    or card["state"] != "open" or not next_task or next_task == task_id):
                raise WorkChanged("补充要求或前序交付已变化")
            first = rows[0]
            if any(r["delivery_id"] != card["id"] or r["revision"] != revision or r["source_round"] != card["round"]
                   or r["staff"] != card["staff"] or r["channel_id"] != card["channel"]
                   or r["actor_id"] != first["actor_id"] or r["next_task"] != first["next_task"] for r in rows):
                raise WorkChanged("补充要求与原工作不一致")
            row = conn.execute(
                "SELECT i.*, r.scope, j.task_id, j.state FROM channel_delivery_reviews d "
                "JOIN channel_intakes r ON r.execution_id = d.execution_id AND r.issue_id = d.issue_id "
                "JOIN channel_message_tasks j ON j.issue_id = d.issue_id AND j.revision = d.revision "
                "JOIN issues i ON i.id = d.issue_id AND i.channel_id = d.channel_id "
                "WHERE d.delivery_id = ? AND d.channel_id = ? AND d.thread_id = ? AND d.project = ? AND d.branch = ? "
                "AND j.review_actor_id = ? AND j.follow_dispatch = 1",
                (card["id"], card["channel"], card["thread"], card["project"], card["branch"], first["actor_id"])
            ).fetchone()
            if (not row or row["scope"] != _work_scope(self._row(row))
                    or json.loads(row["assignee"] or "null") != {"type": "agent", "id": card["agent"]}):
                raise WorkChanged("前序工作已变化，请核对补充要求")
            if first["next_task"]:
                if (first["next_task"] == next_task == row["task_id"] and row["status"] == row["state"] == "in_progress"
                        and conn.execute("SELECT 1 FROM channel_intakes WHERE execution_id = ? AND issue_id = ? "
                                         "AND scope = ?", (next_task, row["id"], row["scope"])).fetchone()):
                    return
                raise WorkChanged("这批要求已有执行记录")
            if (row["state"] != "in_review" or row["status"] != "in_review"
                    or conn.execute("SELECT 1 FROM channel_intakes WHERE execution_id = ?", (next_task,)).fetchone()):
                raise WorkChanged("原工作已不在等待验收")
            conn.execute("INSERT INTO channel_intakes(execution_id, channel_id, thread_id, project, issue_id, scope, "
                         "prior_task_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (next_task, card["channel"], card["thread"], card["project"], row["id"], row["scope"],
                          row["task_id"]))
            conn.execute("UPDATE channel_additions SET next_task = ? WHERE source_task = ? AND applied_revision IS NULL AND withdrawn = 0",
                         (next_task, task_id))
            conn.execute("UPDATE channel_message_tasks SET task_id = ?, state = 'in_progress' WHERE issue_id = ?",
                         (next_task, row["id"]))
            self._intake_stage(conn, row["id"], "in_progress")

    def withdraw_addition(self, *, channel, thread, staff, actor_id, message_id):
        """A claimed input belongs to its running writer until it fails and releases the review."""
        with self._db(write=True) as conn:
            return conn.execute(
                "UPDATE channel_additions AS a SET withdrawn = 1 "
                "WHERE a.channel_id = ? AND a.staff = ? AND a.actor_id = ? AND a.message_id = ? "
                "AND a.applied_revision IS NULL AND a.withdrawn = 0 AND EXISTS ("
                "SELECT 1 FROM channel_intakes r JOIN issues i ON i.id = r.issue_id "
                "JOIN channel_message_tasks j ON j.issue_id = i.id "
                "LEFT JOIN channel_intakes n ON n.execution_id = a.next_task AND n.issue_id = i.id "
                "WHERE r.execution_id = a.source_task AND r.channel_id = a.channel_id AND r.thread_id = ? "
                "AND i.id = a.issue_id AND j.follow_dispatch = 1 AND j.review_actor_id = a.actor_id "
                "AND (a.next_task IS NULL OR (j.state = 'in_review' AND j.task_id = n.prior_task_id) "
                "OR (j.state IN ('failed', 'canceled') AND j.task_id = a.next_task)))",
                (channel, staff, actor_id, message_id, thread)).rowcount == 1

    def begin_intake(self, execution_id, author, body, source, project, predecessor, *, retry_round=None):
        """Reserve a visible work pointer, never a second execution or a review."""
        from src.workflow.board.channel_tasks import _work_scope

        channel, thread = source["channelId"], source["threadId"] or source["messageId"]
        audience = {"mode": "people", "userIds": [], "channelId": channel}
        with self._db(write=True) as conn:
            saved = conn.execute("SELECT * FROM channel_intakes WHERE execution_id = ?", (execution_id,)).fetchone()
            previous = None
            if predecessor:
                # The queued execution can temporarily replace only the current, pending review.
                match = conn.execute(
                    "SELECT d.issue_id, j.task_id FROM channel_delivery_reviews d JOIN channel_message_tasks j "
                    "ON j.issue_id = d.issue_id AND j.revision = d.revision "
                    "WHERE d.delivery_id = ? AND d.channel_id = ? AND d.thread_id = ? AND d.project = ? "
                    "AND d.branch = ? AND j.state = 'in_review' AND j.follow_dispatch = 1 AND j.review_actor_id = ?",
                    (predecessor["id"], channel, thread, project, predecessor["branch"], author["id"])).fetchone()
                previous = match["task_id"] if match else None
            else:
                # A failed first attempt in this exact topic has no branch yet.
                matches = conn.execute(
                    "SELECT r.issue_id FROM channel_intakes r JOIN channel_message_tasks j ON j.task_id = r.execution_id "
                    "JOIN issues i ON i.id = r.issue_id WHERE r.channel_id = ? AND r.thread_id = ? AND r.project = ? "
                    "AND r.prior_task_id IS NULL AND j.state = 'failed' AND j.follow_dispatch = 1 "
                    "AND j.review_actor_id = ? AND json_extract(i.assignee, '$.id') = ? LIMIT 2",
                    (channel, thread, project, author["id"], body["assignee"]["id"])).fetchall()
                match = matches[0] if len(matches) == 1 else None
            issue = None
            if match is not None:
                row = conn.execute("SELECT * FROM issues WHERE id = ?", (match["issue_id"],)).fetchone()
                if row:
                    candidate = self._row(row)
                    if (candidate["status"] == ("in_review" if previous else "todo")
                            and candidate["assignee"] == body["assignee"] and candidate["audience"] == audience):
                        issue = candidate
            # A quota retry has the same execution identifier. Never let it
            # revive a deleted issue or displace a newer execution or decision.
            if saved and (not issue or saved["issue_id"] != issue["id"] or saved["scope"] != _work_scope(issue)
                          or saved["prior_task_id"] != previous):
                return
            if issue is None:
                previous = None
                issue = self._insert_issue(conn, author, body, audience, stage="in_progress", source=source)
            else:
                self._intake_stage(conn, issue["id"], "in_progress")
            conn.execute(
                "INSERT INTO channel_message_tasks(actor_id, client_id, fingerprint, issue_id, task_id, state, "
                "submitted, review_actor_id) VALUES (?, ?, ?, ?, ?, 'in_progress', 1, ?) "
                "ON CONFLICT(issue_id) DO UPDATE SET task_id = excluded.task_id, state = 'in_progress'",
                (author["id"], "intake:" + execution_id, execution_id, issue["id"], execution_id, author["id"]))
            if saved:
                # Only the same seat retrying the immediately preceding quota failure
                # may take outstanding inputs with it. A new execution never inherits them.
                if retry_round is not None:
                    conn.execute(
                        "UPDATE channel_additions SET source_round = ?, awaiting_quota = 0 "
                        "WHERE issue_id = ? AND source_task = ? AND source_round = ? AND actor_id = ? "
                        "AND awaiting_quota = 1 AND next_task IS NULL AND withdrawn = 0 AND applied_revision IS NULL",
                        (retry_round, issue["id"], execution_id, retry_round - 1, author["id"]))
                return
            conn.execute("INSERT INTO channel_intakes(execution_id, channel_id, thread_id, project, issue_id, scope, "
                         "prior_task_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (execution_id, channel, thread, project, issue["id"], _work_scope(issue), previous))

    @contextmanager
    def resume_intake(self, execution_id, *, issue, actor_id, thread, project, job, block):
        """Claim exactly the authorized stop. Failed admission rolls back the claim and the original review."""
        from src.workflow.board.channel_tasks import _work_scope

        issue_id = issue["id"]
        with self._db(write=True) as conn:
            current = conn.execute("SELECT * FROM channel_message_tasks WHERE issue_id = ?", (issue_id,)).fetchone()
            marker = conn.execute("SELECT execution_id, round FROM channel_intake_blocks WHERE issue_id = ?",
                                  (issue_id,)).fetchone()
            pending = conn.execute("SELECT 1 FROM channel_additions WHERE issue_id = ? AND withdrawn = 0 "
                                   "AND applied_revision IS NULL LIMIT 1", (issue_id,)).fetchone()
            review = issue["status"] == "in_review"
            if (not current or dict(current) != job or not job["follow_dispatch"] or job["review_actor_id"] != actor_id
                    or self._issue(conn, issue_id) != issue or (tuple(marker) if marker else None) != block or pending
                    or job["state"] != ("in_review" if review else "failed")
                    or (not review and (issue["status"] != "todo" or not block or block[0] != job["task_id"]))):
                raise WorkChanged("原工作已变化，请查看最新进展")
            conn.execute("INSERT INTO channel_intakes(execution_id, channel_id, thread_id, project, issue_id, scope, "
                         "prior_task_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (execution_id, issue["channelId"], thread, project, issue_id, _work_scope(issue),
                          job["task_id"] if review else None))
            conn.execute("UPDATE channel_message_tasks SET task_id = ?, state = 'in_progress' WHERE issue_id = ?",
                         (execution_id, issue_id))
            self._intake_stage(conn, issue_id, "in_progress")
            yield

    def _intake_stage(self, conn, issue_id, stage):
        # A new attempt supersedes any unresolved failure, including a reserved batch of additions.
        if stage == "in_progress":
            conn.execute("DELETE FROM channel_intake_blocks WHERE issue_id = ?", (issue_id,))
        conn.execute("UPDATE issues SET status = ?, column_id = ?, updated = ? WHERE id = ?",
                     (stage, self._column_for(conn, stage), _now(), issue_id))

    def _restore_review(self, conn, issue_id, prior_task_id):
        conn.execute("UPDATE channel_message_tasks SET state = 'in_review', task_id = ? WHERE issue_id = ?",
                     (prior_task_id, issue_id))
        self._intake_stage(conn, issue_id, "in_review")

    def finish_intake(self, execution_id, issue_id, *, restore, canceled, quota_round=None, blocked_round=None):
        with self._db(write=True) as conn:
            row = conn.execute(
                "SELECT r.prior_task_id FROM channel_intakes r JOIN channel_message_tasks j "
                "ON j.task_id = r.execution_id AND j.issue_id = r.issue_id "
                "WHERE j.follow_dispatch = 1 AND j.state = 'in_progress' AND r.execution_id = ? AND r.issue_id = ?",
                (execution_id, issue_id)).fetchone()
            if not row:
                return False
            if quota_round is not None and restore and not canceled:
                conn.execute(
                    "UPDATE channel_additions SET awaiting_quota = 1 "
                    "WHERE issue_id = ? AND source_task = ? AND source_round = ? "
                    "AND next_task IS NULL AND withdrawn = 0 AND applied_revision IS NULL",
                    (issue_id, execution_id, quota_round))
            if restore and row["prior_task_id"]:
                self._restore_review(conn, issue_id, row["prior_task_id"])
            else:
                conn.execute("UPDATE channel_message_tasks SET state = ? WHERE issue_id = ?",
                             ("canceled" if canceled else "failed", issue_id))
                self._intake_stage(conn, issue_id, "canceled" if canceled else "todo")

            if restore and not canceled and quota_round is None and blocked_round is not None:
                # A failed revision restores the previous delivery pointer. Keep only the attempt
                # which actually caused the stop, so an older failure can never resurface.
                conn.execute("INSERT OR REPLACE INTO channel_intake_blocks(issue_id, execution_id, round) VALUES (?, ?, ?)",
                             (issue_id, execution_id, blocked_round))
            return True

    def blocked_intakes(self, actor_id, *, issue_id=None):
        """Only the requester's current failed attempt or the failed update to their open review."""
        from src.workflow.board.channel_tasks import _work_scope

        with self._readonly() as conn:
            if conn is None or not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'channel_intake_blocks'").fetchone():
                return []
            rows = conn.execute(
                "SELECT i.*, r.project, r.thread_id, r.execution_id, r.scope, b.round "
                "FROM channel_intake_blocks b JOIN channel_intakes r ON r.execution_id = b.execution_id "
                "AND r.issue_id = b.issue_id JOIN issues i ON i.id = r.issue_id AND i.channel_id = r.channel_id "
                "JOIN channel_message_tasks j ON j.issue_id = i.id WHERE j.follow_dispatch = 1 "
                "AND j.review_actor_id = ? AND (? IS NULL OR i.id = ?) AND "
                "((r.prior_task_id IS NULL AND j.state = 'failed' AND j.task_id = r.execution_id AND i.status = 'todo') "
                "OR (r.prior_task_id = j.task_id AND j.state = 'in_review' AND i.status = 'in_review'))",
                (actor_id, issue_id, issue_id))
            result = []
            for row in rows:
                issue = self._row(row)
                if (issue["audience"] == {"mode": "people", "userIds": [], "channelId": row["channel_id"]}
                        and row["scope"] == _work_scope(issue)):
                    result.append((issue, row["execution_id"], row["round"], row["thread_id"], row["project"]))
            return result

    def read_work_predecessor(self, execution_id, actor_id, prior_task_id, card):
        """Resolve the review displaced by this execution, never a sibling or older revision."""
        from src.workflow.board.channel_tasks import _work_scope

        with self._readonly() as conn:
            if conn is None:
                return None
            row = conn.execute(
                "SELECT i.*, r.scope, d.revision FROM channel_intakes r "
                "JOIN issues i ON i.id = r.issue_id AND i.channel_id = r.channel_id "
                "JOIN channel_message_tasks j ON j.issue_id = i.id AND j.task_id = r.execution_id "
                "JOIN channel_delivery_reviews d ON d.issue_id = i.id AND d.revision = j.revision "
                "AND d.channel_id = r.channel_id AND d.thread_id = r.thread_id AND d.project = r.project "
                "WHERE r.execution_id = ? AND r.prior_task_id = ? AND j.review_actor_id = ? "
                "AND j.state = 'in_progress' AND i.status = 'in_progress' AND j.follow_dispatch = 1 "
                "AND d.delivery_id = ? AND d.execution_id = ? AND d.execution_round = ? "
                "AND d.channel_id = ? AND d.thread_id = ? AND d.project = ? AND d.branch = ?",
                (execution_id, prior_task_id, actor_id, card["id"], card["task"], card["round"],
                 card["channel"], card["thread"], card["project"], card["branch"])).fetchone()
            if row:
                issue = self._row(row)
                if (issue["audience"] == {"mode": "people", "userIds": [], "channelId": card["channel"]}
                        and issue["assignee"] == {"type": "agent", "id": card["agent"]}
                        and _work_scope(issue) == row["scope"]):
                    return {"issueId": issue["id"], "revision": row["revision"]}

    def read_channel_delivery(self, delivery_id):
        """Resolve a public delivery only within its original channel audience."""
        with self._readonly() as conn:
            if conn is None or not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'channel_delivery_reviews'").fetchone():
                return None
            row = conn.execute(
                "SELECT d.issue_id, d.revision, d.channel_id, j.task_id, j.follow_dispatch, j.state, "
                "j.review_actor_id, j.revision AS current_revision, i.number, i.title, i.audience "
                "FROM channel_delivery_reviews d JOIN channel_message_tasks j ON j.issue_id = d.issue_id "
                "JOIN issues i ON i.id = d.issue_id AND i.channel_id = d.channel_id WHERE d.delivery_id = ?",
                (delivery_id,)).fetchone()
            if row and json.loads(row["audience"]) == {"mode": "people", "userIds": [], "channelId": row["channel_id"]}:
                return dict(row)

    def channel_delivery_history(self, issue_id, revision):
        with self._readonly() as conn:
            return [{"revision": row["revision"], "channelDeliveryId": row["delivery_id"], "result": row["summary"],
                     "requestedChanges": ""} for row in conn.execute(
                "SELECT revision, delivery_id, summary FROM channel_delivery_reviews "
                "WHERE issue_id = ? AND revision < ? ORDER BY revision", (issue_id, revision))]

    @contextmanager
    def channel_delivery_write(self, card, author, body, source):
        """Follow the exact predecessor branch, never the last issue in a thread.

        Retain delivery IDs after issue deletion so replay cannot recreate deleted work.
        """
        with self._db(write=True) as conn:
            if conn.execute("SELECT 1 FROM channel_delivery_reviews WHERE delivery_id = ?", (card["id"],)).fetchone():
                yield None
                return
            # A pending issue has no decision rights. Only a real, authorized
            # delivery may replace the execution with a review-only task.
            from src.workflow.board.channel_tasks import _work_scope
            pending = conn.execute("SELECT * FROM channel_intakes WHERE execution_id = ?", (card["task"],)).fetchone()
            # A reserved continuation has one immutable predecessor. Never fall through to
            # standalone issue creation if the branch, revision or review pointer changed.
            reserved = conn.execute(
                "SELECT a.issue_id, d.delivery_id FROM channel_additions a LEFT JOIN channel_delivery_reviews d "
                "ON d.execution_id = a.source_task AND d.execution_round = a.source_round AND d.issue_id = a.issue_id "
                "WHERE a.next_task = ? AND a.applied_revision IS NULL AND a.withdrawn = 0 LIMIT 1", (card["task"],)).fetchone()
            if reserved and (not pending or not pending["prior_task_id"] or pending["issue_id"] != reserved["issue_id"]):
                raise WorkChanged("补充要求已失去原工作绑定")
            if pending:
                job = conn.execute("SELECT * FROM channel_message_tasks WHERE issue_id = ?",
                                   (pending["issue_id"],)).fetchone()
                if (not job or job["task_id"] != card["task"] or not job["follow_dispatch"]
                        or job["review_actor_id"] != author["id"] or job["state"] not in {"in_progress", "failed"}
                        or any(pending[key] != card[field] for key, field in (
                            ("project", "project"), ("channel_id", "channel"), ("thread_id", "thread")))
                        or not conn.execute("SELECT 1 FROM issues WHERE id = ?", (pending["issue_id"],)).fetchone()):
                    yield None
                    return
                issue = self._issue(conn, pending["issue_id"])
                if _work_scope(issue) != pending["scope"] or issue["assignee"] != body["assignee"]:
                    raise WorkChanged("任务范围已变化，请重新确认")
                if not pending["prior_task_id"]:
                    yield conn, issue, None
                    return
                # Temporarily restore the review inside this transaction. The
                # actual predecessor branch below still decides whether to reuse it.
                self._restore_review(conn, issue["id"], pending["prior_task_id"])
            prior = conn.execute(
                "SELECT d.issue_id, d.delivery_id, d.revision, j.task_id, i.assignee "
                "FROM channel_delivery_reviews d JOIN channel_message_tasks j "
                "ON j.issue_id = d.issue_id AND j.revision = d.revision JOIN issues i ON i.id = d.issue_id "
                "WHERE d.channel_id = ? AND d.thread_id = ? AND d.project = ? AND d.branch = ? "
                "AND j.follow_dispatch = 1 AND j.state = 'in_review' AND j.review_actor_id = ? AND i.status = 'in_review'",
                (card["channel"], card["thread"], card["project"], card["continues"], author["id"])).fetchall()
            if reserved and (len(prior) != 1 or prior[0]["delivery_id"] != reserved["delivery_id"]
                             or prior[0]["task_id"] != pending["prior_task_id"]
                             or json.loads(prior[0]["assignee"] or "null") != body["assignee"]):
                raise WorkChanged("补充要求所依据的交付已变化")
            if len(prior) == 1 and json.loads(prior[0]["assignee"] or "null") == body["assignee"]:
                previous = dict(prior[0])
                issue = self._issue(conn, previous["issue_id"])
            else:
                previous = None
                # A retry after the ledger save must resolve to the same non-executable task.
                issue_id = uuid.uuid5(uuid.NAMESPACE_URL, "vortoone:delivery:" + card["id"]).hex
                audience = {"mode": "people", "userIds": [], "channelId": card["channel"]}
                issue = self._insert_issue(conn, author, body, audience, stage="in_review",
                                           source=source, issue_id=issue_id)
            if pending and issue["id"] != pending["issue_id"]:
                conn.execute("UPDATE channel_intakes SET issue_id = ? WHERE execution_id = ?", (issue["id"], card["task"]))
            yield conn, issue, previous

    def attach_channel_review(self, conn, card, issue, task_id, revision, actor_id, summary):
        self.attach_managed_review(conn, issue, task_id, revision, actor_id)
        conn.execute(
            "INSERT INTO channel_delivery_reviews(delivery_id, summary, execution_id, execution_round, channel_id, "
            "thread_id, project, branch, issue_id, revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (card["id"], summary, card["task"], card["round"], card["channel"], card["thread"], card["project"],
             card["branch"], issue["id"], revision))
        conn.execute("UPDATE channel_additions SET applied_revision = ? WHERE issue_id = ? AND next_task = ? "
                     "AND applied_revision IS NULL AND withdrawn = 0", (revision, issue["id"], card["task"]))

    def attach_managed_review(self, conn, issue, task_id, revision, actor_id):
        """Attach an owner-confirmed public revision without altering who created the issue."""
        issue_id = issue["id"]
        conn.execute(
            "INSERT INTO channel_message_tasks(actor_id, client_id, fingerprint, issue_id, task_id, state, "
            "submitted, follow_dispatch, revision, review_actor_id) VALUES (?, ?, ?, ?, ?, 'in_review', 1, 1, ?, ?) "
            "ON CONFLICT(issue_id) DO UPDATE SET task_id = excluded.task_id, state = 'in_review', submitted = 1, "
            "follow_dispatch = 1, revision = excluded.revision, review_actor_id = excluded.review_actor_id",
            (actor_id, f"managed-review:{issue_id}", task_id, issue_id, task_id, revision, actor_id),
        )
        criteria = [{**item, "done": False, "doneBy": None} for item in issue["criteria"]]
        conn.execute("UPDATE issues SET criteria = ?, status = 'in_review', column_id = ?, updated = ? WHERE id = ?",
                     (json.dumps(criteria), self._column_for(conn, "in_review"), _now(), issue_id))

    def message_task_progress(self, issue_id, task_id, state, *, revision=1):
        """Record the real run without resetting a later explicit board move or reassignment."""
        with self._db() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            found = conn.execute("SELECT * FROM channel_message_tasks WHERE issue_id = ? AND task_id = ?",
                                 (issue_id, task_id)).fetchone()
            if found is None or revision < found["revision"]:
                return
            conn.execute("UPDATE channel_message_tasks SET state = ?, submitted = 1, revision = ? WHERE issue_id = ?",
                         (state, revision, issue_id))
            if found["follow_dispatch"]:
                if revision > found["revision"]:
                    # A report with pending inputs can only advance through its authorized
                    # batch. Project their consumption atomically, including after restart.
                    if task_id.startswith("task-report-"):
                        conn.execute("UPDATE channel_additions SET applied_revision = ? WHERE source_task = ? "
                                     "AND issue_id = ? AND source_round = ? AND withdrawn = 0 AND applied_revision IS NULL",
                                     (revision, task_id, issue_id, revision - 1))
                    criteria = self._issue(conn, issue_id)["criteria"]
                    for item in criteria:
                        item["done"] = False
                        item["doneBy"] = None
                    conn.execute("UPDATE issues SET criteria = ? WHERE id = ?", (json.dumps(criteria), issue_id))
                stage = "in_progress" if state == "paused" else state if state in STAGES else "todo"
                conn.execute("UPDATE issues SET status = ?, column_id = ?, updated = ? WHERE id = ? AND status != ?",
                             (stage, self._column_for(conn, stage), _now(), issue_id, stage))

    def channel_dispatch(self, dispatch_id: str) -> tuple[dict, dict | None] | None:
        if not self.path.is_file():
            return None
        with self._db() as conn:
            row = conn.execute("SELECT plan, receipt FROM channel_recommendation_dispatches WHERE id = ?",
                               (dispatch_id,)).fetchone()
        if row is None:
            return None
        return json.loads(row["plan"]), json.loads(row["receipt"]) if row["receipt"] else None

    def channel_work(self, channel_id, *, actor_id, actor_kind, can_see, limit):
        """Read channel-linked issues and the viewer's own receipt metadata without opening a writer."""
        if self.path.is_symlink():
            raise BoardError("看板记录不能是符号链接")
        if not self.path.is_file():
            return [], {}
        try:
            with _LOCK, closing(sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
                conn.row_factory = sqlite3.Row
                has_dispatches = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                                              "AND name = 'channel_recommendation_dispatches'").fetchone()
                dispatch_filter = "json_extract(plan, '$.channel') = :channel"
                linked = (" OR id IN (SELECT json_extract(receipt, '$.issueId') "
                          "FROM channel_recommendation_dispatches WHERE " + dispatch_filter + ")"
                          if has_dispatches else "")
                rows = conn.execute("SELECT * FROM issues WHERE channel_id = :channel" + linked
                                    + " ORDER BY status IN ('todo', 'in_progress', 'in_review') DESC, "
                                    "updated DESC, id DESC", {"channel": channel_id})
                issues = []
                for row in rows:
                    issue = self._row(row)
                    if can_see(issue):
                        issues.append(issue)
                        if len(issues) == limit:
                            break
                has_message_tasks = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                                                 "AND name = 'channel_message_tasks'").fetchone()
                if issues and has_message_tasks:
                    marks = ",".join("?" for _ in issues)
                    jobs = {row["issue_id"]: dict(row) for row in conn.execute(
                        f"SELECT * FROM channel_message_tasks WHERE task_id IS NOT NULL AND issue_id IN ({marks})",
                        [issue["id"] for issue in issues])}
                    for issue in issues:
                        if issue["id"] in jobs:
                            issue["_channel_task"] = jobs[issue["id"]]
                receipts = {}
                if has_dispatches:
                    rows = conn.execute(
                        "SELECT id, COALESCE(json_extract(plan, '$.assistant.work'), "
                        "json_extract(plan, '$.primary.work')) AS title, json_extract(receipt, '$.status') AS status, "
                        "json_extract(receipt, '$.issueId') AS issue_id, "
                        "CASE WHEN json_extract(receipt, '$.status') = 'agent_completed' "
                        "AND json_extract(receipt, '$.issueId') IS NULL "
                        "THEN substr(json_extract(receipt, '$.result'), 1, 500) END AS preview "
                        "FROM channel_recommendation_dispatches WHERE " + dispatch_filter
                        + " AND json_extract(plan, '$.actor.id') = :actor "
                        "AND json_extract(plan, '$.actor.kind') = :kind",
                        {"channel": channel_id, "actor": actor_id, "kind": actor_kind},
                    )
                    receipts = {row["id"]: dict(row) for row in rows}
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                                "AND name = 'channel_delivery_reviews'").fetchone():
                    receipts.update({row["execution_id"]: {"channel_delivery": True} for row in conn.execute(
                        "SELECT execution_id FROM channel_delivery_reviews WHERE channel_id = ?", (channel_id,))})
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                                "AND name = 'channel_intakes'").fetchone():
                    receipts.update({row["execution_id"]: {"channel_delivery": True} for row in conn.execute(
                        "SELECT execution_id FROM channel_intakes WHERE channel_id = ?", (channel_id,))})
                return issues, receipts
        except sqlite3.Error as error:
            raise OSError("频道看板记录不可用") from error

    def reserve_channel_dispatch(self, dispatch_id: str, plan: dict) -> None:
        with self._db() as conn:
            conn.execute("INSERT OR IGNORE INTO channel_recommendation_dispatches(id, plan) VALUES(?, ?)",
                         (dispatch_id, json.dumps(plan, ensure_ascii=False)))

    def finish_channel_dispatch(self, dispatch_id: str, receipt: dict, *,
                                issue: tuple[dict, dict, dict, str] | None = None) -> dict:
        """Store terminal state and its review card in the same transaction."""
        with self._db() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT receipt FROM channel_recommendation_dispatches WHERE id = ?",
                               (dispatch_id,)).fetchone()
            if row is None:
                raise NotFound("没有这次派发")
            if row["receipt"]:
                return json.loads(row["receipt"])
            if issue is not None:
                card = self._insert_issue(conn, *issue)
                receipt = {**receipt, "issueId": card["id"], "issueNumber": card["number"]}
            conn.execute("UPDATE channel_recommendation_dispatches SET receipt = ? WHERE id = ?",
                         (json.dumps(receipt, ensure_ascii=False), dispatch_id))
            return receipt

    @staticmethod
    def _original_channel_assignment(conn, issue, author, patch):
        # A confirmed one-person suggestion looks like a manual card. Only its
        # immutable dispatch receipt and untouched handoff history distinguish it.
        if (patch != {"status": "done"} or issue["status"] != "todo" or issue["criteria"]
                or issue["assignee"] != author or author.get("type") != "person"):
            return False
        return conn.execute(
            "SELECT 1 FROM channel_recommendation_dispatches "
            "WHERE json_extract(receipt, '$.issueId') = :issue "
            "AND json_extract(receipt, '$.status') = 'assigned' "
            "AND json_extract(plan, '$.kind') = 'person' "
            "AND json_extract(plan, '$.primary.id') = :member "
            "AND NOT EXISTS (SELECT 1 FROM activity WHERE issue_id = :issue "
            "AND event IN ('assigned', 'unassigned', 'status_changed')) LIMIT 1",
            {"issue": issue["id"], "member": author["id"]},
        ).fetchone() is not None

    def update(self, issue_id: str, author: Dict[str, str], patch: Dict[str, Any], *, authorize=None) -> Dict[str, Any]:
        allowed = {"title", "description", "status", "priority", "assignee", "dueDate", "labels", "boardRank",
                   "githubUrl", "columnId", "projectId", "criteria", "criterionChange"}
        if "criteria" in patch and "criterionChange" in patch:
            raise BoardError("请分别更新验收清单或单条验收项")
        if set(patch) - allowed:
            raise BoardError(f"这些字段这里不能改：{sorted(set(patch) - allowed)}")
        changes: Dict[str, Any] = {}
        events: List[tuple] = []
        with TASK_STATE_LOCK, self._db(write=True) as conn:
            current = self._issue(conn, issue_id)
            if "title" in patch:
                changes["title"] = _text(patch["title"], MAX_TITLE, "标题", required=True)
            if "description" in patch:
                changes["description"] = _text(patch["description"] or "", MAX_DESCRIPTION, "说明")
            if "priority" in patch:
                changes["priority"] = _priority(patch["priority"])
            if "assignee" in patch:
                assignee = _actor(patch["assignee"]) if patch["assignee"] else None
                changes["assignee"] = json.dumps(assignee) if assignee else None
                if assignee != current["assignee"]:
                    events.append(("assigned" if assignee else "unassigned",
                                   "assigned" if assignee else "removed the assignee", assignee or {}))
            if "dueDate" in patch:
                changes["due_date"] = _due(patch["dueDate"])
            if "labels" in patch:
                changes["labels"] = json.dumps(_labels(patch["labels"]))
            if "boardRank" in patch:
                if type(patch["boardRank"]) not in (int, float):
                    raise BoardError("boardRank 要是数字")
                changes["board_rank"] = float(patch["boardRank"])
            if "githubUrl" in patch:
                changes["github_url"] = _url(patch["githubUrl"])
            if "projectId" in patch:
                changes["project_id"] = self._check_project(conn, patch["projectId"])
            if "criteria" in patch:
                changes["criteria"] = json.dumps(self._criteria(patch["criteria"], current["criteria"]))
            if "criterionChange" in patch:
                change = patch["criterionChange"]
                if not isinstance(change, dict) or set(change) not in ({"text"}, {"id", "text"}, {"id", "text", "expectedText"}):
                    raise BoardError("验收项需要文字和可选的编号")
                criteria = current["criteria"]
                if "id" not in change:
                    criteria.extend(self._criteria([change]))
                else:
                    criterion = next((row for row in criteria if row["id"] == change["id"]), None)
                    if criterion is None:
                        raise NotFound("没有这条验收项")
                    _check_criterion_text(criterion, change.get("expectedText"))
                    if change["text"] is None:
                        criteria.remove(criterion)
                    else:
                        criterion["text"] = _text(change["text"], MAX_CRITERION, "验收项", required=True)
                if len(criteria) > MAX_CRITERIA:
                    raise BoardError(f"验收项最多 {MAX_CRITERIA} 条")
                changes["criteria"] = json.dumps(criteria)
            stage = None
            if "columnId" in patch:
                row = conn.execute("SELECT stage FROM columns WHERE id = ?", (patch["columnId"],)).fetchone()
                if row is None:
                    raise BoardError("没有这一列")
                changes["column_id"], stage = patch["columnId"], row["stage"]
            if "status" in patch:
                if patch["status"] not in STAGES:
                    raise BoardError("状态无效")
                if stage is not None and stage != patch["status"]:
                    raise BoardError("列和状态不一致")
                stage = patch["status"]
                if "columnId" not in patch:
                    changes["column_id"] = self._column_for(conn, stage)
            if stage is not None:
                if stage == "done" and current["status"] != "done" and conn.execute(
                    "SELECT 1 FROM channel_message_tasks WHERE issue_id = ? AND task_id IS NOT NULL"
                    " AND follow_dispatch = 1 AND state != 'done'", (issue_id,)
                ).fetchone():
                    raise BoardError("请先在任务详情中验收智能体交回的结果")
                changes["status"] = stage
                if stage != current["status"]:
                    events.append(("status_changed", f"moved it to {stage}", {"from": current["status"], "to": stage}))
            if not changes:
                return current
            reassigning = "assignee" in patch and patch["assignee"] != current["assignee"]
            if authorize and (reassigning or stage is not None or "criteria" in patch or "criterionChange" in patch):
                authorize(current, self.workbench_meta([current], conn=conn)[issue_id], stage, reassigning,
                          self._original_channel_assignment(conn, current, author, patch))
            # A rank-only drag also submits the existing column. Keep its review attached.
            detaching = reassigning or (stage is not None and stage != current["status"])
            if detaching:
                managed_review = conn.execute(
                    "SELECT review_actor_id FROM channel_message_tasks WHERE issue_id = ? "
                    "AND follow_dispatch = 1 AND review_actor_id IS NOT NULL AND state != 'done'", (issue_id,),
                ).fetchone()
                if managed_review and author["id"] != managed_review["review_actor_id"]:
                    raise BoardError("只有确认交付的所有者能移交待验收的工作")
            changes["updated"] = _after(current["updatedAt"])
            assignments = ", ".join(f"{key} = ?" for key in changes)
            conn.execute(f"UPDATE issues SET {assignments} WHERE id = ?", (*changes.values(), issue_id))
            if detaching:
                conn.execute("UPDATE channel_message_tasks SET follow_dispatch = 0, "
                             "task_id = CASE WHEN EXISTS (SELECT 1 FROM channel_intakes WHERE execution_id = task_id) "
                             "THEN NULL ELSE task_id END WHERE issue_id = ?", (issue_id,))
            for event, text, params in events:
                self._event(conn, issue_id, author, event, text,
                            {key: str(value) for key, value in params.items()})
            return self._issue(conn, issue_id)

    def set_audience(self, issue_id: str, audience: Dict[str, Any]) -> Dict[str, Any]:
        self.issue(issue_id)
        with self._db() as conn:
            conn.execute("UPDATE issues SET audience = ?, updated = ? WHERE id = ?",
                         (json.dumps(audience), _now(), issue_id))
        return self.issue(issue_id)

    def set_criterion(self, issue_id: str, criterion_id: str, done: bool, author: Dict[str, str], *,
                      expected_text: Any = None, authorize=None) -> Dict[str, Any]:
        if type(done) is not bool:
            raise BoardError("done 要是布尔值")
        with TASK_STATE_LOCK, self._db(write=True) as conn:
            issue = self._issue(conn, issue_id)
            if authorize:
                authorize(issue, self.workbench_meta([issue], conn=conn)[issue_id])
            self._tick(conn, issue, criterion_id, done, author, expected_text, _after(issue["updatedAt"]))
            return self._issue(conn, issue_id)

    @staticmethod
    def _tick(conn, issue, criterion_id, done, author, expected_text, at):
        criteria = issue["criteria"]
        found = next((item for item in criteria if item["id"] == criterion_id), None)
        if found is None:
            raise NotFound("没有这条验收项")
        _check_criterion_text(found, expected_text)
        found["done"], found["doneBy"] = done, author if done else None
        conn.execute("UPDATE issues SET criteria = ?, updated = ? WHERE id = ?",
                     (json.dumps(criteria), at, issue["id"]))

    def delete(self, issue_id: str) -> None:
        with TASK_STATE_LOCK, self._db(write=True) as conn:
            # An upgraded board may delete its highest legacy number before allocating a new one.
            self._keep_issue_number(conn, self._issue(conn, issue_id)["number"])
            conn.execute("UPDATE issues SET parent_id = NULL WHERE parent_id = ?", (issue_id,))
            conn.execute("DELETE FROM issues WHERE id = ?", (issue_id,))

    def comment(self, issue_id: str, author: Dict[str, str], text: Any) -> Dict[str, Any]:
        body = _text(text, MAX_COMMENT, "评论", required=True)
        with self._db(write=True) as conn:
            at = _after(self._issue(conn, issue_id)["updatedAt"])
            comment_id = self._comment(conn, issue_id, author, body, at)
            conn.execute("UPDATE issues SET updated = ? WHERE id = ?", (at, issue_id))
        return next(item for item in self.activity(issue_id) if item["id"] == comment_id)

    @staticmethod
    def _comment(conn, issue_id, author, body, at):
        comment_id = uuid.uuid4().hex
        conn.execute("INSERT INTO activity(id, issue_id, kind, author, text, created) "
                     "VALUES(?, ?, 'comment', ?, ?, ?)", (comment_id, issue_id, json.dumps(author), body, at))
        return comment_id

    def record(self, issue_id: str, author: Dict[str, str], event: str, text: str,
               params: Optional[Dict[str, str]] = None, *, auto: bool = False) -> None:
        with self._db() as conn:
            self._event(conn, issue_id, author, event, text, params, auto=auto)

    # ── 写：列与项目 ─────────────────────────────────────────────────────────
    def add_column(self, body: Dict[str, Any]) -> List[Dict[str, Any]]:
        if body.get("stage") not in STAGES:
            raise BoardError("要选这一列属于哪个阶段")
        name = _text(body.get("name") or "", 60, "列名") or None
        with self._db() as conn:
            position = conn.execute("SELECT coalesce(max(position), -1) + 1 FROM columns").fetchone()[0]
            if conn.execute("SELECT count(*) FROM columns").fetchone()[0] >= 30:
                raise BoardError("看板最多 30 列")
            conn.execute("INSERT INTO columns(id, stage, name, position) VALUES(?, ?, ?, ?)",
                         ("col-" + uuid.uuid4().hex[:10], body["stage"], name, position))
        return self.columns()

    def update_column(self, column_id: str, patch: Dict[str, Any]) -> List[Dict[str, Any]]:
        if set(patch) - {"name", "position"}:
            raise BoardError("列只能改名字和位置")
        with self._db() as conn:
            if conn.execute("SELECT 1 FROM columns WHERE id = ?", (column_id,)).fetchone() is None:
                raise NotFound("没有这一列")
            if "name" in patch:
                name = _text(patch["name"] or "", 60, "列名") or None
                conn.execute("UPDATE columns SET name = ? WHERE id = ?", (name, column_id))
            if "position" in patch:
                if type(patch["position"]) is not int or patch["position"] < 0:
                    raise BoardError("位置要是非负整数")
                ids = [row["id"] for row in conn.execute("SELECT id FROM columns ORDER BY position, id")]
                ids.remove(column_id)
                ids.insert(min(patch["position"], len(ids)), column_id)
                conn.executemany("UPDATE columns SET position = ? WHERE id = ?",
                                 [(index, cid) for index, cid in enumerate(ids)])
        return self.columns()

    def delete_column(self, column_id: str, move_to: Optional[str]) -> List[Dict[str, Any]]:
        with self._db() as conn:
            row = conn.execute("SELECT stage FROM columns WHERE id = ?", (column_id,)).fetchone()
            if row is None:
                raise NotFound("没有这一列")
            same_stage = conn.execute("SELECT id FROM columns WHERE stage = ? AND id != ? ORDER BY position",
                                      (row["stage"], column_id)).fetchall()
            if not same_stage:
                raise BoardError("每个阶段至少留一列")
            target = move_to or same_stage[0]["id"]
            moved = conn.execute("SELECT stage FROM columns WHERE id = ?", (target,)).fetchone()
            if moved is None or target == column_id:
                raise BoardError("没有要挪去的那一列")
            conn.execute("UPDATE issues SET column_id = ?, status = ? WHERE column_id = ?",
                         (target, moved["stage"], column_id))
            conn.execute("DELETE FROM columns WHERE id = ?", (column_id,))
        return self.columns()

    def create_project(self, body: Dict[str, Any]) -> Dict[str, Any]:
        name = _text(body.get("name"), 80, "项目名", required=True)
        color = body.get("color") or "gray"
        if not isinstance(color, str) or len(color) > 20:
            raise BoardError("颜色无效")
        project_id = "proj-" + uuid.uuid4().hex[:10]
        with self._db() as conn:
            conn.execute("INSERT INTO projects(id, name, color, archived, created) VALUES(?, ?, ?, 0, ?)",
                         (project_id, name, color, _now()))
        return next(item for item in self.projects() if item["id"] == project_id)

    def update_project(self, project_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        if set(patch) - {"name", "color", "archived"}:
            raise BoardError("项目只能改名字、颜色和归档")
        with self._db() as conn:
            if conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
                raise NotFound("没有这个项目")
            if "name" in patch:
                conn.execute("UPDATE projects SET name = ? WHERE id = ?",
                             (_text(patch["name"], 80, "项目名", required=True), project_id))
            if "color" in patch:
                if not isinstance(patch["color"], str) or len(patch["color"]) > 20:
                    raise BoardError("颜色无效")
                conn.execute("UPDATE projects SET color = ? WHERE id = ?", (patch["color"], project_id))
            if "archived" in patch:
                if type(patch["archived"]) is not bool:
                    raise BoardError("archived 要是布尔值")
                conn.execute("UPDATE projects SET archived = ? WHERE id = ?", (int(patch["archived"]), project_id))
        return next(item for item in self.projects() if item["id"] == project_id)

    def delete_project(self, project_id: str) -> None:
        with self._db() as conn:
            if conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
                raise NotFound("没有这个项目")
            conn.execute("UPDATE issues SET project_id = NULL WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
