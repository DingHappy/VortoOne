"""个人工具聚合空间 SQLite WAL 持久化层（ADR-043 D5）。

设计约束：
- 全量状态落在 ``<state_dir(root)>/workbench/workbench.sqlite3``（0o600，WAL + foreign_keys），
  不新增 JSON 文件与 ``fcntl`` 全局锁。
- 所有读写显式绑定 ``owner_subject``，保证 Phase 3 开启 ``server_hosted`` 后天然按主体隔离。
- 原始 PTY 字节流不入库，独立滚动存于 ``pty_logs/<session_id>.log``（上限 4 MB，重连读尾 128 KB）。
- 进程重启恢复时，遗留的活动态会话一律转为 ``unknown``，绝不自动重放副作用。
"""

from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Iterator, Mapping, Optional, Sequence
import uuid

from src.utils.state_dir import state_dir
from src.workflow.workbench_space.models import (
    ACTIVE_SESSION_STATES,
    ANNOTATION_SIDES,
    ANNOTATION_STATUSES,
    DESK_KINDS,
    DESK_STATUSES,
    ENTERPRISE_RESOURCE_TYPES,
    EXECUTION_HOSTS,
    SESSION_STATES,
    STAGING_PUSH_STATES,
    TOOL_KINDS,
    VIEW_MODES,
    AnnotationSide,
    AnnotationStatus,
    AuditLogRecord,
    DeskKind,
    DeskRecord,
    DeskStatus,
    DiffAnnotationRecord,
    EnterpriseLinkRecord,
    EnterpriseResourceType,
    ExecutionHost,
    SessionEventRecord,
    SessionExecutionState,
    StagingBundleRecord,
    StagingPushState,
    ToolKind,
    ToolSessionRecord,
    ViewMode,
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchNotFound,
)

SCHEMA_VERSION = 4
DEFAULT_PTY_LOG_MAX_BYTES = 4 * 1024 * 1024
DEFAULT_PTY_TAIL_BYTES = 128 * 1024
_SAFE_ID_RE = re.compile(r"^[a-z]+_[a-f0-9]{16,32}$")
_CUSTOM_TOOL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,47}$")
_SAFE_BINARY_RE = re.compile(r"^[A-Za-z0-9._/@:+-]{1,256}$")
_RESERVED_TOOL_IDS = frozenset(
    {
        "claude-code",
        "codex",
        "gemini-cli",
        "antigravity",
        "opencode",
        "qwen-code",
        "deepseek-harness",
        "cursor-agent",
        "pi",
        "aider",
        "goose",
        "builtin",
        "terminal",
        "browser",
    }
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS desks (
    id              TEXT PRIMARY KEY,
    owner_subject   TEXT NOT NULL,
    title           TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('code', 'general')),
    execution_host  TEXT NOT NULL DEFAULT 'local_sidecar'
                    CHECK (execution_host IN ('local_sidecar', 'server_hosted')),
    repo_root       TEXT,
    base_branch     TEXT,
    working_dir     TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    org_id          TEXT,
    linked_work_id  TEXT,
    policy_revision INTEGER NOT NULL DEFAULT 0,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_desks_owner ON desks(owner_subject, status, updated_at DESC);

CREATE TABLE IF NOT EXISTS tool_sessions (
    id                  TEXT PRIMARY KEY,
    desk_id             TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    tool_id             TEXT NOT NULL,
    tool_kind           TEXT NOT NULL CHECK (tool_kind IN ('agent_cli', 'terminal', 'interactive')),
    title               TEXT NOT NULL,
    worktree_path       TEXT,
    worktree_branch     TEXT,
    base_commit         TEXT,
    native_session_id   TEXT,
    view_mode           TEXT NOT NULL DEFAULT 'structured'
                        CHECK (view_mode IN ('structured', 'terminal', 'browser')),
    execution_state     TEXT NOT NULL DEFAULT 'idle'
                        CHECK (execution_state IN ('idle', 'queued', 'running', 'waiting_user', 'quota_limited', 'finished', 'failed', 'cancelled', 'unknown')),
    execution_ref_json  TEXT,
    usage_json          TEXT,
    last_exit_code      INTEGER,
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tool_sessions_desk ON tool_sessions(desk_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS coordinator_sessions (
    session_id TEXT PRIMARY KEY REFERENCES tool_sessions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS fanout_requests (
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    request_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    reserved INTEGER NOT NULL CHECK (reserved >= 0),
    expires_at REAL NOT NULL,
    outcomes_json TEXT NOT NULL DEFAULT '[]',
    done INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (desk_id, request_id)
);

CREATE TABLE IF NOT EXISTS managed_worktrees (
    path            TEXT PRIMARY KEY,
    owner_subject   TEXT NOT NULL,
    repo_root       TEXT NOT NULL,
    branch          TEXT NOT NULL,
    directory_id    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worktree_local_paths (
    worktree_path TEXT NOT NULL REFERENCES managed_worktrees(path) ON DELETE CASCADE,
    relative_path TEXT NOT NULL,
    PRIMARY KEY (worktree_path, relative_path)
);
CREATE INDEX IF NOT EXISTS idx_sessions_worktree ON tool_sessions(worktree_path);

CREATE TABLE IF NOT EXISTS session_events (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      TEXT NOT NULL REFERENCES tool_sessions(id) ON DELETE CASCADE,
    turn_id         TEXT,
    event_type      TEXT NOT NULL,
    payload_json    TEXT NOT NULL,
    tainted         INTEGER NOT NULL DEFAULT 0,
    created_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_session_events_sid ON session_events(session_id, seq);

CREATE TABLE IF NOT EXISTS diff_annotations (
    id              TEXT PRIMARY KEY,
    desk_id         TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    session_id      TEXT NOT NULL REFERENCES tool_sessions(id) ON DELETE CASCADE,
    file_path       TEXT NOT NULL,
    side            TEXT NOT NULL CHECK (side IN ('old', 'new')),
    start_line      INTEGER NOT NULL,
    end_line        INTEGER NOT NULL,
    line_snippet    TEXT NOT NULL,
    comment         TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'sent', 'resolved', 'outdated')),
    sent_turn_id    TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_diff_annotations_session ON diff_annotations(session_id, status);

CREATE TABLE IF NOT EXISTS staging_bundles (
    id                  TEXT PRIMARY KEY,
    desk_id             TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    source_session_id   TEXT REFERENCES tool_sessions(id) ON DELETE SET NULL,
    summary             TEXT NOT NULL DEFAULT '',
    branch_name         TEXT,
    head_commit         TEXT,
    diff_stat_json      TEXT,
    evidence_json       TEXT NOT NULL DEFAULT '[]',
    selected_items_json TEXT NOT NULL DEFAULT '[]',
    push_state          TEXT NOT NULL DEFAULT 'draft'
                        CHECK (push_state IN ('draft', 'pushed_pr', 'pushed_enterprise')),
    pushed_ref          TEXT,
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_staging_bundles_desk ON staging_bundles(desk_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS enterprise_links (
    id              TEXT PRIMARY KEY,
    desk_id         TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    org_id          TEXT NOT NULL,
    resource_type   TEXT NOT NULL CHECK (resource_type IN ('work', 'channel_thread', 'wiki_page')),
    resource_id     TEXT NOT NULL,
    title           TEXT NOT NULL,
    snapshot_json   TEXT NOT NULL,
    pulled_at       REAL NOT NULL,
    UNIQUE(desk_id, org_id, resource_type, resource_id)
);

CREATE TABLE IF NOT EXISTS workbench_policies (
    org_id          TEXT PRIMARY KEY,
    policy_json     TEXT NOT NULL,
    revision        INTEGER NOT NULL DEFAULT 1,
    updated_by      TEXT NOT NULL,
    updated_at      REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS workbench_audit_log (
    id              TEXT PRIMARY KEY,
    owner_subject   TEXT NOT NULL,
    org_id          TEXT NOT NULL,
    action          TEXT NOT NULL,
    desk_id         TEXT,
    resource_ref    TEXT,
    metadata_json   TEXT NOT NULL DEFAULT '{}',
    created_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workbench_audit_org ON workbench_audit_log(org_id, created_at DESC);

CREATE TABLE IF NOT EXISTS custom_tools (
    tool_id         TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    vendor          TEXT NOT NULL DEFAULT 'Custom',
    protocol        TEXT NOT NULL CHECK (protocol IN ('acp', 'stream_json', 'cli_text')),
    binary_name     TEXT NOT NULL,
    args_json       TEXT NOT NULL DEFAULT '[]',
    prompt_flag     TEXT NOT NULL DEFAULT '-p',
    summary         TEXT NOT NULL DEFAULT '',
    install_url     TEXT NOT NULL DEFAULT '',
    auth_command    TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS repo_bootstrap_trust (
    repo_root       TEXT PRIMARY KEY,
    script_hash     TEXT NOT NULL,
    trusted_by      TEXT NOT NULL,
    trusted_at      REAL NOT NULL
);
"""


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def _nonempty(value: str, label: str, *, max_len: int = 200) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise WorkbenchError(f"{label}不能为空")
    if len(cleaned) > max_len:
        raise WorkbenchError(f"{label}长度不能超过 {max_len} 字符")
    return cleaned


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_loads_dict(raw: Optional[str]) -> Optional[dict[str, Any]]:
    if not raw:
        return None
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else None


def _json_loads_list(raw: Optional[str]) -> list[Any]:
    if not raw:
        return []
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, list) else []


def _chmod_private(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class WorkbenchStore:
    """SQLite WAL 驱动的个人工具聚合空间存储。"""

    def __init__(self, root: str | Path) -> None:
        self.root = str(Path(root).resolve())
        self.base_dir = state_dir(self.root) / "workbench"
        self.db_path = self.base_dir / "workbench.sqlite3"
        self.pty_logs_dir = self.base_dir / "pty_logs"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as conn:
            yield conn

    def _init_db(self) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA_SQL)
            row = conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            else:
                found = int(row["value"])
                if found in (1, 2, 3):
                    conn.execute(
                        "UPDATE schema_meta SET value = ? WHERE key = 'schema_version'",
                        (str(SCHEMA_VERSION),),
                    )
                elif found != SCHEMA_VERSION:
                    raise WorkbenchError(
                        f"不兼容的工作台存储版本：发现 v{found}，当前支持 v{SCHEMA_VERSION}"
                    )
        _chmod_private(self.db_path)

    # ── 行映射 ─────────────────────────────────────────────────────────────

    @staticmethod
    def _desk(row: sqlite3.Row) -> DeskRecord:
        return DeskRecord(
            id=str(row["id"]),
            owner_subject=str(row["owner_subject"]),
            title=str(row["title"]),
            kind=row["kind"],
            execution_host=row["execution_host"],
            repo_root=row["repo_root"],
            base_branch=row["base_branch"],
            working_dir=str(row["working_dir"]),
            status=row["status"],
            org_id=row["org_id"],
            linked_work_id=row["linked_work_id"],
            policy_revision=int(row["policy_revision"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def _session(row: sqlite3.Row) -> ToolSessionRecord:
        return ToolSessionRecord(
            id=str(row["id"]),
            desk_id=str(row["desk_id"]),
            tool_id=str(row["tool_id"]),
            tool_kind=row["tool_kind"],
            title=str(row["title"]),
            worktree_path=row["worktree_path"],
            worktree_branch=row["worktree_branch"],
            base_commit=row["base_commit"],
            native_session_id=row["native_session_id"],
            view_mode=row["view_mode"],
            execution_state=row["execution_state"],
            execution_ref=_json_loads_dict(row["execution_ref_json"]),
            usage=_json_loads_dict(row["usage_json"]),
            last_exit_code=row["last_exit_code"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def _event(row: sqlite3.Row) -> SessionEventRecord:
        payload = _json_loads_dict(row["payload_json"])
        return SessionEventRecord(
            seq=int(row["seq"]),
            session_id=str(row["session_id"]),
            turn_id=row["turn_id"],
            event_type=str(row["event_type"]),
            payload=payload if payload is not None else {},
            tainted=bool(row["tainted"]),
            created_at=float(row["created_at"]),
        )

    @staticmethod
    def _annotation(row: sqlite3.Row) -> DiffAnnotationRecord:
        return DiffAnnotationRecord(
            id=str(row["id"]),
            desk_id=str(row["desk_id"]),
            session_id=str(row["session_id"]),
            file_path=str(row["file_path"]),
            side=row["side"],
            start_line=int(row["start_line"]),
            end_line=int(row["end_line"]),
            line_snippet=str(row["line_snippet"]),
            comment=str(row["comment"]),
            status=row["status"],
            sent_turn_id=row["sent_turn_id"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def _staging(row: sqlite3.Row) -> StagingBundleRecord:
        evidence = tuple(
            item for item in _json_loads_list(row["evidence_json"]) if isinstance(item, dict)
        )
        selected = tuple(
            str(item) for item in _json_loads_list(row["selected_items_json"]) if isinstance(item, str)
        )
        return StagingBundleRecord(
            id=str(row["id"]),
            desk_id=str(row["desk_id"]),
            source_session_id=row["source_session_id"],
            summary=str(row["summary"]),
            branch_name=row["branch_name"],
            head_commit=row["head_commit"],
            diff_stat=_json_loads_dict(row["diff_stat_json"]),
            evidence=evidence,
            selected_items=selected,
            push_state=row["push_state"],
            pushed_ref=row["pushed_ref"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def _link(row: sqlite3.Row) -> EnterpriseLinkRecord:
        snapshot = _json_loads_dict(row["snapshot_json"])
        return EnterpriseLinkRecord(
            id=str(row["id"]),
            desk_id=str(row["desk_id"]),
            org_id=str(row["org_id"]),
            resource_type=row["resource_type"],
            resource_id=str(row["resource_id"]),
            title=str(row["title"]),
            snapshot=snapshot if snapshot is not None else {},
            pulled_at=float(row["pulled_at"]),
        )

    def _require_desk_row(
        self, conn: sqlite3.Connection, owner_subject: str, desk_id: str
    ) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM desks WHERE id = ? AND owner_subject = ?",
            (desk_id, owner_subject),
        ).fetchone()
        if row is None:
            raise WorkbenchNotFound(f"工作桌不存在或无权访问：{desk_id}")
        return row

    def _require_session_row(
        self, conn: sqlite3.Connection, owner_subject: str, session_id: str
    ) -> sqlite3.Row:
        row = conn.execute(
            """
            SELECT s.*
            FROM tool_sessions s
            JOIN desks d ON d.id = s.desk_id
            WHERE s.id = ? AND d.owner_subject = ?
            """,
            (session_id, owner_subject),
        ).fetchone()
        if row is None:
            raise WorkbenchNotFound(f"工具会话不存在或无权访问：{session_id}")
        return row

    # ── Desks ──────────────────────────────────────────────────────────────

    def create_desk(
        self,
        *,
        owner_subject: str,
        title: str,
        kind: DeskKind,
        working_dir: str,
        execution_host: ExecutionHost = "local_sidecar",
        repo_root: Optional[str] = None,
        base_branch: Optional[str] = None,
        org_id: Optional[str] = None,
        linked_work_id: Optional[str] = None,
        policy_revision: int = 0,
    ) -> DeskRecord:
        owner = _nonempty(owner_subject, "主体标识", max_len=128)
        clean_title = _nonempty(title, "工作桌名称", max_len=120)
        if kind not in DESK_KINDS:
            raise WorkbenchError(f"不支持的工作桌类型：{kind!r}")
        if execution_host not in EXECUTION_HOSTS:
            raise WorkbenchError(f"不支持的运行位置：{execution_host!r}")
        clean_dir = _nonempty(working_dir, "工作目录", max_len=1024)
        if kind == "code" and not (repo_root and repo_root.strip()):
            raise WorkbenchError("代码型工作桌必须提供 repo_root")
        now = time.time()
        desk_id = _new_id("desk")
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO desks (
                    id, owner_subject, title, kind, execution_host, repo_root, base_branch,
                    working_dir, status, org_id, linked_work_id, policy_revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)
                """,
                (
                    desk_id,
                    owner,
                    clean_title,
                    kind,
                    execution_host,
                    repo_root.strip() if repo_root else None,
                    base_branch.strip() if base_branch else None,
                    clean_dir,
                    org_id.strip() if org_id else None,
                    linked_work_id.strip() if linked_work_id else None,
                    int(policy_revision),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM desks WHERE id = ?", (desk_id,)).fetchone()
            assert row is not None
            return self._desk(row)

    def get_desk(self, owner_subject: str, desk_id: str) -> DeskRecord:
        with self._read() as conn:
            return self._desk(self._require_desk_row(conn, owner_subject, desk_id))

    def list_desks(
        self, owner_subject: str, *, status: Optional[DeskStatus] = None
    ) -> list[DeskRecord]:
        if status is not None and status not in DESK_STATUSES:
            raise WorkbenchError(f"无效的工作桌状态：{status!r}")
        with self._read() as conn:
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM desks WHERE owner_subject = ? ORDER BY updated_at DESC",
                    (owner_subject,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM desks WHERE owner_subject = ? AND status = ? ORDER BY updated_at DESC",
                    (owner_subject, status),
                ).fetchall()
            return [self._desk(row) for row in rows]

    def update_desk(
        self,
        owner_subject: str,
        desk_id: str,
        *,
        title: Optional[str] = None,
        status: Optional[DeskStatus] = None,
        policy_revision: Optional[int] = None,
    ) -> DeskRecord:
        updates: dict[str, Any] = {}
        if title is not None:
            updates["title"] = _nonempty(title, "工作桌名称", max_len=120)
        if status is not None:
            if status not in DESK_STATUSES:
                raise WorkbenchError(f"无效的工作桌状态：{status!r}")
            updates["status"] = status
        if policy_revision is not None:
            updates["policy_revision"] = int(policy_revision)
        with self._tx() as conn:
            row = self._require_desk_row(conn, owner_subject, desk_id)
            if not updates:
                return self._desk(row)
            updates["updated_at"] = time.time()
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE desks SET {cols} WHERE id = ? AND owner_subject = ?",
                (*updates.values(), desk_id, owner_subject),
            )
            updated = self._require_desk_row(conn, owner_subject, desk_id)
            return self._desk(updated)

    def delete_desk(self, owner_subject: str, desk_id: str, *, force: bool = False) -> None:
        session_ids: list[str] = []
        with self._tx() as conn:
            self._require_desk_row(conn, owner_subject, desk_id)
            rows = conn.execute(
                "SELECT id, execution_state, worktree_path FROM tool_sessions WHERE desk_id = ?",
                (desk_id,),
            ).fetchall()
            if not force:
                active = [r["id"] for r in rows if r["execution_state"] in ACTIVE_SESSION_STATES]
                if active:
                    raise WorkbenchConflict("工作桌仍有运行中或等待确认的会话，请先停止再删除")
            session_ids = [str(r["id"]) for r in rows]
            conn.execute(
                "DELETE FROM desks WHERE id = ? AND owner_subject = ?",
                (desk_id, owner_subject),
            )
            for row in rows:
                self._forget_missing_worktree(conn, row["worktree_path"])
        for sid in session_ids:
            self._remove_pty_log(sid)

    def _forget_missing_worktree(self, conn: sqlite3.Connection, path: Optional[str]) -> None:
        if path and self._directory_id(path) is None:
            conn.execute("DELETE FROM managed_worktrees WHERE path = ?", (path,))

    # ── Tool Sessions ──────────────────────────────────────────────────────

    @staticmethod
    def _directory_id(path: str) -> Optional[str]:
        directory = Path(path)
        try:
            if not directory.is_dir() or directory.is_symlink() or str(directory.resolve()) != path:
                return None
            stat = directory.stat()
            return f"{stat.st_dev}:{stat.st_ino}" if stat.st_ino else None
        except (OSError, RuntimeError):
            return None

    @staticmethod
    def _record_local_paths(conn: sqlite3.Connection, path: str, local_paths: Sequence[str]) -> None:
        conn.executemany(
            "INSERT OR IGNORE INTO worktree_local_paths (worktree_path, relative_path) VALUES (?, ?)",
            [(path, item) for item in local_paths],
        )

    def worktree_local_paths(
        self, owner_subject: str, session: ToolSessionRecord, repo_root: str, *, add: Sequence[str] = ()
    ) -> tuple[str, ...]:
        """按工作树而非会话记录本机产物。交接、重启或配置删除后仍须排除。"""
        with (self._tx() if add else self._read()) as conn:
            row = conn.execute(
                """
                SELECT w.directory_id FROM managed_worktrees w
                JOIN tool_sessions s ON s.worktree_path = w.path
                JOIN desks d ON s.desk_id = d.id AND d.owner_subject = w.owner_subject
                WHERE w.owner_subject = ? AND w.repo_root = ? AND w.path = ? AND w.branch = ?
                  AND s.id = ? AND s.worktree_branch = w.branch AND d.repo_root = w.repo_root
                """,
                (owner_subject, repo_root, session.worktree_path, session.worktree_branch, session.id),
            ).fetchone()
            path = session.worktree_path
            if not path or row is None or self._directory_id(path) != row["directory_id"]:
                raise WorkbenchConflict("工作树归属或目录身份已变化，已停止操作")
            if add:
                self._record_local_paths(conn, path, add)
            return tuple(r["relative_path"] for r in conn.execute(
                "SELECT relative_path FROM worktree_local_paths WHERE worktree_path = ? ORDER BY relative_path",
                (path,),
            ))

    def released_worktrees(self, owner_subject: str, repo_root: str) -> dict[str, str]:
        """只返回本库、本主体创建且所有会话均已解绑的原始目录。"""
        with self._read() as conn:
            rows = conn.execute(
                """
                SELECT * FROM managed_worktrees w WHERE owner_subject = ? AND repo_root = ?
                  AND NOT EXISTS (SELECT 1 FROM tool_sessions WHERE worktree_path = w.path)
                """,
                (owner_subject, repo_root),
            ).fetchall()
        return {
            row["path"]: row["branch"] for row in rows
            if self._directory_id(row["path"]) == row["directory_id"]
        }

    @contextmanager
    def claim_released_worktree(
        self, owner_subject: str, repo_root: str, path: str, branch: str
    ) -> Iterator[None]:
        # 在仓库锁内占住 SQLite 写事务，防止清单生成后目录被重新引用。
        with self._tx() as conn:
            row = conn.execute(
                """
                SELECT directory_id FROM managed_worktrees
                WHERE owner_subject = ? AND repo_root = ? AND path = ? AND branch = ?
                  AND NOT EXISTS (SELECT 1 FROM tool_sessions WHERE worktree_path = ?)
                """,
                (owner_subject, repo_root, path, branch, path),
            ).fetchone()
            if row is None or self._directory_id(path) != row["directory_id"]:
                raise WorkbenchConflict("工作树归属或引用已改变，保留目录")
            yield
            conn.execute("DELETE FROM managed_worktrees WHERE path = ?", (path,))

    def is_coordinator(self, owner_subject: str, session_id: str) -> bool:
        with self._read() as conn:
            self._require_session_row(conn, owner_subject, session_id)
            return conn.execute(
                "SELECT 1 FROM coordinator_sessions WHERE session_id = ?", (session_id,)
            ).fetchone() is not None

    MAX_FANOUT_WORKERS_PER_DESK = 6
    _RESERVATION_SECONDS = 600

    @staticmethod
    def _capacity(conn: sqlite3.Connection, desk_id: str) -> tuple[int, int]:
        active = conn.execute(
            "SELECT COUNT(*) FROM tool_sessions WHERE desk_id = ? AND tool_kind = 'agent_cli'", (desk_id,)
        ).fetchone()[0]
        reserved = conn.execute(
            "SELECT COALESCE(SUM(reserved), 0) FROM fanout_requests WHERE desk_id = ? AND expires_at > ?",
            (desk_id, time.time()),
        ).fetchone()[0]
        return active, reserved

    def reserve_fanout(
        self, owner_subject: str, desk_id: str, request_id: str, fingerprint: str, count: int,
    ) -> Optional[dict[str, Any]]:
        """BEGIN IMMEDIATE 内同时检查去重键、已建会话与未兑现的预留。返回既有请求或预留成功。"""
        with self._tx() as conn:
            self._require_desk_row(conn, owner_subject, desk_id)
            row = conn.execute(
                "SELECT * FROM fanout_requests WHERE desk_id = ? AND request_id = ?", (desk_id, request_id)
            ).fetchone()
            if row:
                if row["fingerprint"] != fingerprint:
                    raise WorkbenchConflict("请求编号已用于其他任务，请核对请求内容")
                return {
                    "pending": not row["done"] and row["expires_at"] > time.time(),
                    "outcomes": json.loads(row["outcomes_json"]),
                }
            active, reserved = self._capacity(conn, desk_id)
            if active + reserved + count > self.MAX_FANOUT_WORKERS_PER_DESK:
                raise WorkbenchConflict(
                    f"工作桌助手会话及预留不可超过 {self.MAX_FANOUT_WORKERS_PER_DESK} 个，请先清理已完成会话"
                )
            conn.execute(
                """INSERT INTO fanout_requests (desk_id, request_id, fingerprint, reserved, expires_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (desk_id, request_id, fingerprint, count, time.time() + self._RESERVATION_SECONDS),
            )
            return None

    def record_fanout(
        self, owner_subject: str, desk_id: str, request_id: str,
        outcomes: Sequence[dict[str, Any]], *, done: bool = False,
    ) -> None:
        """按项落盘受理回执及审计，保留幂等记录但不存指令或标题。"""
        with self._tx() as conn:
            desk = self._require_desk_row(conn, owner_subject, desk_id)
            conn.execute(
                """UPDATE fanout_requests SET outcomes_json = ?, done = ?, reserved = 0
                   WHERE desk_id = ? AND request_id = ?""",
                (_json_dumps(list(outcomes)), int(done), desk_id, request_id),
            )
            if not done:
                item = outcomes[-1]
                conn.execute(
                    """INSERT INTO workbench_audit_log
                       (id, owner_subject, org_id, action, desk_id, resource_ref, metadata_json, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (_new_id("aud"), owner_subject, desk["org_id"] or "local",
                     "fanout_spawned" if item.get("turnId") else "fanout_failed", desk_id,
                     f"fanout:{request_id}:{item['taskIndex']}", _json_dumps(item), time.time()),
                )

    def create_session(
        self,
        *,
        owner_subject: str,
        desk_id: str,
        tool_id: str,
        tool_kind: ToolKind,
        title: str,
        worktree_path: Optional[str] = None,
        worktree_branch: Optional[str] = None,
        base_commit: Optional[str] = None,
        native_session_id: Optional[str] = None,
        view_mode: ViewMode = "structured",
        source_session_id: Optional[str] = None,
        created_worktree: bool = False,
        local_paths: Sequence[str] = (),
        coordinator: bool = False,
        fanout_id: Optional[str] = None,
    ) -> ToolSessionRecord:
        clean_tool = _nonempty(tool_id, "工具标识", max_len=64)
        if tool_kind not in TOOL_KINDS:
            raise WorkbenchError(f"不支持的工具类别：{tool_kind!r}")
        if view_mode not in VIEW_MODES:
            raise WorkbenchError(f"不支持的视图模式：{view_mode!r}")
        clean_title = _nonempty(title, "会话标题", max_len=120)
        now = time.time()
        session_id = _new_id("ts")
        with self._tx() as conn:
            desk = self._require_desk_row(conn, owner_subject, desk_id)
            if fanout_id:
                changed = conn.execute(
                    """UPDATE fanout_requests SET reserved = reserved - 1, expires_at = ?
                       WHERE desk_id = ? AND request_id = ? AND reserved > 0 AND expires_at > ? AND done = 0""",
                    (now + self._RESERVATION_SECONDS, desk_id, fanout_id, now),
                )
                if not changed.rowcount:
                    raise WorkbenchConflict("任务预留已失效，请检查工作桌")
            elif tool_kind == "agent_cli":
                active, reserved = self._capacity(conn, desk_id)
                if reserved and active + reserved >= self.MAX_FANOUT_WORKERS_PER_DESK:
                    raise WorkbenchConflict("工作桌正在为并行任务预留助手名额")
            if source_session_id:
                source = self._require_session_row(conn, owner_subject, source_session_id)
                if source["desk_id"] != desk_id or source["worktree_path"] != worktree_path:
                    raise WorkbenchConflict("交接源已变化")
            # 仅记录本次确实新建的目录。既有目录不凭名称或某次扫描认领。
            if created_worktree and worktree_path and worktree_branch and desk["repo_root"]:
                identity = self._directory_id(worktree_path)
                if identity:
                    conn.execute(
                        """INSERT INTO managed_worktrees (path, owner_subject, repo_root, branch, directory_id)
                           VALUES (?, ?, ?, ?, ?)""",
                        (worktree_path, owner_subject, desk["repo_root"], worktree_branch, identity),
                    )
                    self._record_local_paths(conn, worktree_path, local_paths)
            conn.execute(
                """
                INSERT INTO tool_sessions (
                    id, desk_id, tool_id, tool_kind, title, worktree_path, worktree_branch,
                    base_commit, native_session_id, view_mode, execution_state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'idle', ?, ?)
                """,
                (
                    session_id,
                    desk_id,
                    clean_tool,
                    tool_kind,
                    clean_title,
                    worktree_path,
                    worktree_branch,
                    base_commit,
                    native_session_id,
                    view_mode,
                    now,
                    now,
                ),
            )
            if coordinator:
                conn.execute("INSERT INTO coordinator_sessions (session_id) VALUES (?)", (session_id,))
            conn.execute("UPDATE desks SET updated_at = ? WHERE id = ?", (now, desk_id))
            row = conn.execute("SELECT * FROM tool_sessions WHERE id = ?", (session_id,)).fetchone()
            assert row is not None
            return self._session(row)

    def get_session(self, owner_subject: str, session_id: str) -> ToolSessionRecord:
        with self._read() as conn:
            return self._session(self._require_session_row(conn, owner_subject, session_id))

    def list_sessions(self, owner_subject: str, desk_id: str) -> list[ToolSessionRecord]:
        with self._read() as conn:
            self._require_desk_row(conn, owner_subject, desk_id)
            rows = conn.execute(
                "SELECT * FROM tool_sessions WHERE desk_id = ? ORDER BY created_at ASC",
                (desk_id,),
            ).fetchall()
            return [self._session(row) for row in rows]

    def update_session(
        self,
        owner_subject: str,
        session_id: str,
        *,
        title: Optional[str] = None,
        native_session_id: Optional[str] = None,
        view_mode: Optional[ViewMode] = None,
        execution_state: Optional[SessionExecutionState] = None,
        execution_ref: Optional[Mapping[str, Any]] = None,
        usage: Optional[Mapping[str, Any]] = None,
        last_exit_code: Optional[int] = None,
    ) -> ToolSessionRecord:
        updates: dict[str, Any] = {}
        if title is not None:
            updates["title"] = _nonempty(title, "会话标题", max_len=120)
        if native_session_id is not None:
            updates["native_session_id"] = native_session_id.strip() or None
        if view_mode is not None:
            if view_mode not in VIEW_MODES:
                raise WorkbenchError(f"不支持的视图模式：{view_mode!r}")
            updates["view_mode"] = view_mode
        if execution_state is not None:
            if execution_state not in SESSION_STATES:
                raise WorkbenchError(f"不支持的会话状态：{execution_state!r}")
            updates["execution_state"] = execution_state
        if execution_ref is not None:
            updates["execution_ref_json"] = _json_dumps(dict(execution_ref))
        if usage is not None:
            updates["usage_json"] = _json_dumps(dict(usage))
        if last_exit_code is not None:
            updates["last_exit_code"] = int(last_exit_code)
        with self._tx() as conn:
            row = self._require_session_row(conn, owner_subject, session_id)
            if not updates:
                return self._session(row)
            now = time.time()
            updates["updated_at"] = now
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE tool_sessions SET {cols} WHERE id = ?",
                (*updates.values(), session_id),
            )
            conn.execute("UPDATE desks SET updated_at = ? WHERE id = ?", (now, row["desk_id"]))
            updated = self._require_session_row(conn, owner_subject, session_id)
            return self._session(updated)

    def delete_session(self, owner_subject: str, session_id: str, *, force: bool = False) -> None:
        with self._tx() as conn:
            row = self._require_session_row(conn, owner_subject, session_id)
            if not force and row["execution_state"] in ACTIVE_SESSION_STATES:
                raise WorkbenchConflict("会话仍在运行或等待确认，请先停止再删除")
            conn.execute("DELETE FROM tool_sessions WHERE id = ?", (session_id,))
            self._forget_missing_worktree(conn, row["worktree_path"])
        self._remove_pty_log(session_id)

    def mark_interrupted_sessions_unknown(self) -> int:
        """进程重启恢复：将上次遗留的运行/排队/等待态保守标记为 unknown，不自动重放。"""
        now = time.time()
        placeholders = ",".join("?" for _ in ACTIVE_SESSION_STATES)
        with self._tx() as conn:
            cursor = conn.execute(
                f"UPDATE tool_sessions SET execution_state = 'unknown', updated_at = ? "
                f"WHERE execution_state IN ({placeholders})",
                (now, *sorted(ACTIVE_SESSION_STATES)),
            )
            return int(cursor.rowcount)

    # ── Session Events ─────────────────────────────────────────────────────

    def append_event(
        self,
        *,
        owner_subject: str,
        session_id: str,
        event_type: str,
        payload: Mapping[str, Any],
        turn_id: Optional[str] = None,
        tainted: bool = False,
    ) -> SessionEventRecord:
        clean_type = _nonempty(event_type, "事件类型", max_len=64)
        now = time.time()
        with self._tx() as conn:
            self._require_session_row(conn, owner_subject, session_id)
            cursor = conn.execute(
                """
                INSERT INTO session_events (session_id, turn_id, event_type, payload_json, tainted, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, turn_id, clean_type, _json_dumps(dict(payload)), int(bool(tainted)), now),
            )
            seq = int(cursor.lastrowid or 0)
            return SessionEventRecord(
                seq=seq,
                session_id=session_id,
                turn_id=turn_id,
                event_type=clean_type,
                payload=dict(payload),
                tainted=bool(tainted),
                created_at=now,
            )

    def session_has_taint(self, owner_subject: str, session_id: str) -> bool:
        with self._read() as conn:
            self._require_session_row(conn, owner_subject, session_id)
            return conn.execute(
                "SELECT 1 FROM session_events WHERE session_id = ? AND tainted = 1 LIMIT 1",
                (session_id,),
            ).fetchone() is not None

    def recent_messages(self, owner_subject: str, session_id: str) -> list[SessionEventRecord]:
        """先筛选正文再取最后四条，避免工具事件淹没交接上下文。"""
        with self._read() as conn:
            self._require_session_row(conn, owner_subject, session_id)
            rows = conn.execute(
                """
                SELECT * FROM session_events
                WHERE session_id = ? AND event_type IN ('user_prompt', 'assistant_text')
                  AND trim(json_extract(payload_json, '$.text')) != ''
                  AND coalesce(json_extract(payload_json, '$.error'), '') = ''
                ORDER BY seq DESC LIMIT 4
                """,
                (session_id,),
            ).fetchall()
            return [self._event(row) for row in reversed(rows)]

    def list_recent_events(
        self, owner_subject: str, session_id: str, *, limit: int = 32
    ) -> list[SessionEventRecord]:
        """按时间顺序返回会话末尾一页，避免长对话从头遍历所有事件。"""
        with self._read() as conn:
            self._require_session_row(conn, owner_subject, session_id)
            rows = conn.execute(
                "SELECT * FROM session_events WHERE session_id = ? ORDER BY seq DESC LIMIT ?",
                (session_id, max(1, min(int(limit), 1000))),
            ).fetchall()
            return [self._event(row) for row in reversed(rows)]

    def list_events(
        self,
        owner_subject: str,
        session_id: str,
        *,
        after_seq: int = 0,
        limit: int = 200,
    ) -> list[SessionEventRecord]:
        capped = max(1, min(int(limit), 1000))
        with self._read() as conn:
            self._require_session_row(conn, owner_subject, session_id)
            rows = conn.execute(
                """
                SELECT * FROM session_events
                WHERE session_id = ? AND seq > ?
                ORDER BY seq ASC
                LIMIT ?
                """,
                (session_id, int(after_seq), capped),
            ).fetchall()
            return [self._event(row) for row in rows]

    # ── Diff Annotations ───────────────────────────────────────────────────

    def create_annotation(
        self,
        *,
        owner_subject: str,
        session_id: str,
        file_path: str,
        side: AnnotationSide,
        start_line: int,
        end_line: int,
        line_snippet: str,
        comment: str,
    ) -> DiffAnnotationRecord:
        if side not in ANNOTATION_SIDES:
            raise WorkbenchError(f"无效的批注侧：{side!r}")
        clean_path = _nonempty(file_path, "文件路径", max_len=512).replace("\\", "/")
        if clean_path.startswith("/") or ".." in Path(clean_path).parts:
            raise WorkbenchError("批注路径必须为工作树内相对路径")
        if int(start_line) < 1 or int(end_line) < int(start_line):
            raise WorkbenchError("批注行号范围无效")
        clean_comment = _nonempty(comment, "批注内容", max_len=4000)
        snippet = str(line_snippet or "")[:4000]
        now = time.time()
        ann_id = _new_id("ann")
        with self._tx() as conn:
            session_row = self._require_session_row(conn, owner_subject, session_id)
            desk_id = str(session_row["desk_id"])
            conn.execute(
                """
                INSERT INTO diff_annotations (
                    id, desk_id, session_id, file_path, side, start_line, end_line,
                    line_snippet, comment, status, sent_turn_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', NULL, ?, ?)
                """,
                (
                    ann_id,
                    desk_id,
                    session_id,
                    clean_path,
                    side,
                    int(start_line),
                    int(end_line),
                    snippet,
                    clean_comment,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM diff_annotations WHERE id = ?", (ann_id,)).fetchone()
            assert row is not None
            return self._annotation(row)

    def list_annotations(
        self,
        owner_subject: str,
        session_id: str,
        *,
        status: Optional[AnnotationStatus] = None,
    ) -> list[DiffAnnotationRecord]:
        if status is not None and status not in ANNOTATION_STATUSES:
            raise WorkbenchError(f"无效的批注状态：{status!r}")
        with self._read() as conn:
            self._require_session_row(conn, owner_subject, session_id)
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM diff_annotations WHERE session_id = ? ORDER BY created_at ASC",
                    (session_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM diff_annotations WHERE session_id = ? AND status = ? ORDER BY created_at ASC",
                    (session_id, status),
                ).fetchall()
            return [self._annotation(row) for row in rows]

    def update_annotation(
        self,
        owner_subject: str,
        annotation_id: str,
        *,
        comment: Optional[str] = None,
        status: Optional[AnnotationStatus] = None,
        sent_turn_id: Optional[str] = None,
    ) -> DiffAnnotationRecord:
        updates: dict[str, Any] = {}
        if comment is not None:
            updates["comment"] = _nonempty(comment, "批注内容", max_len=4000)
        if status is not None:
            if status not in ANNOTATION_STATUSES:
                raise WorkbenchError(f"无效的批注状态：{status!r}")
            updates["status"] = status
        if sent_turn_id is not None:
            updates["sent_turn_id"] = sent_turn_id.strip() or None
        with self._tx() as conn:
            row = conn.execute(
                """
                SELECT a.* FROM diff_annotations a
                JOIN desks d ON d.id = a.desk_id
                WHERE a.id = ? AND d.owner_subject = ?
                """,
                (annotation_id, owner_subject),
            ).fetchone()
            if row is None:
                raise WorkbenchNotFound(f"批注不存在或无权访问：{annotation_id}")
            if not updates:
                return self._annotation(row)
            updates["updated_at"] = time.time()
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE diff_annotations SET {cols} WHERE id = ?",
                (*updates.values(), annotation_id),
            )
            updated = conn.execute(
                "SELECT * FROM diff_annotations WHERE id = ?", (annotation_id,)
            ).fetchone()
            assert updated is not None
            return self._annotation(updated)

    def delete_annotation(self, owner_subject: str, annotation_id: str) -> None:
        with self._tx() as conn:
            cursor = conn.execute(
                """
                DELETE FROM diff_annotations
                WHERE id = ? AND desk_id IN (SELECT id FROM desks WHERE owner_subject = ?)
                """,
                (annotation_id, owner_subject),
            )
            if cursor.rowcount == 0:
                raise WorkbenchNotFound(f"批注不存在或无权访问：{annotation_id}")

    def mark_annotations_status(
        self,
        owner_subject: str,
        session_id: str,
        annotation_ids: Sequence[str],
        *,
        status: AnnotationStatus,
        sent_turn_id: Optional[str] = None,
    ) -> list[DiffAnnotationRecord]:
        if status not in ANNOTATION_STATUSES:
            raise WorkbenchError(f"无效的批注状态：{status!r}")
        ids = [aid for aid in annotation_ids if aid]
        if not ids:
            return []
        now = time.time()
        placeholders = ",".join("?" for _ in ids)
        with self._tx() as conn:
            self._require_session_row(conn, owner_subject, session_id)
            if sent_turn_id is not None:
                conn.execute(
                    f"UPDATE diff_annotations SET status = ?, sent_turn_id = ?, updated_at = ? "
                    f"WHERE session_id = ? AND id IN ({placeholders})",
                    (status, sent_turn_id, now, session_id, *ids),
                )
            else:
                conn.execute(
                    f"UPDATE diff_annotations SET status = ?, updated_at = ? "
                    f"WHERE session_id = ? AND id IN ({placeholders})",
                    (status, now, session_id, *ids),
                )
            rows = conn.execute(
                f"SELECT * FROM diff_annotations WHERE session_id = ? AND id IN ({placeholders}) ORDER BY created_at ASC",
                (session_id, *ids),
            ).fetchall()
            return [self._annotation(row) for row in rows]

    # ── Staging Bundles ────────────────────────────────────────────────────

    def create_staging_bundle(
        self,
        *,
        owner_subject: str,
        desk_id: str,
        source_session_id: Optional[str] = None,
        summary: str = "",
        branch_name: Optional[str] = None,
        head_commit: Optional[str] = None,
        diff_stat: Optional[Mapping[str, Any]] = None,
        evidence: Sequence[Mapping[str, Any]] = (),
        selected_items: Sequence[str] = (),
    ) -> StagingBundleRecord:
        now = time.time()
        bundle_id = _new_id("stg")
        with self._tx() as conn:
            self._require_desk_row(conn, owner_subject, desk_id)
            if source_session_id is not None:
                srow = self._require_session_row(conn, owner_subject, source_session_id)
                if str(srow["desk_id"]) != desk_id:
                    raise WorkbenchError("来源会话不属于当前工作桌")
            conn.execute(
                """
                INSERT INTO staging_bundles (
                    id, desk_id, source_session_id, summary, branch_name, head_commit,
                    diff_stat_json, evidence_json, selected_items_json, push_state, pushed_ref,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', NULL, ?, ?)
                """,
                (
                    bundle_id,
                    desk_id,
                    source_session_id,
                    str(summary or "")[:8000],
                    branch_name,
                    head_commit,
                    _json_dumps(dict(diff_stat)) if diff_stat is not None else None,
                    _json_dumps([dict(item) for item in evidence]),
                    _json_dumps([str(item) for item in selected_items]),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM staging_bundles WHERE id = ?", (bundle_id,)).fetchone()
            assert row is not None
            return self._staging(row)

    def list_staging_bundles(self, owner_subject: str, desk_id: str) -> list[StagingBundleRecord]:
        with self._read() as conn:
            self._require_desk_row(conn, owner_subject, desk_id)
            rows = conn.execute(
                "SELECT * FROM staging_bundles WHERE desk_id = ? ORDER BY updated_at DESC",
                (desk_id,),
            ).fetchall()
            return [self._staging(row) for row in rows]

    def update_staging_bundle(
        self,
        owner_subject: str,
        bundle_id: str,
        *,
        summary: Optional[str] = None,
        selected_items: Optional[Sequence[str]] = None,
        push_state: Optional[StagingPushState] = None,
        pushed_ref: Optional[str] = None,
        expected_bundle: Optional[StagingBundleRecord] = None,
    ) -> StagingBundleRecord:
        updates: dict[str, Any] = {}
        if summary is not None:
            updates["summary"] = str(summary)[:8000]
        if selected_items is not None:
            updates["selected_items_json"] = _json_dumps([str(item) for item in selected_items])
        if push_state is not None:
            if push_state not in STAGING_PUSH_STATES:
                raise WorkbenchError(f"无效的交付推送状态：{push_state!r}")
            updates["push_state"] = push_state
        if pushed_ref is not None:
            updates["pushed_ref"] = pushed_ref.strip() or None
        with self._tx() as conn:
            row = conn.execute(
                """
                SELECT b.* FROM staging_bundles b
                JOIN desks d ON d.id = b.desk_id
                WHERE b.id = ? AND d.owner_subject = ?
                """,
                (bundle_id, owner_subject),
            ).fetchone()
            if row is None:
                raise WorkbenchNotFound(f"暂存交付包不存在或无权访问：{bundle_id}")
            if expected_bundle is not None and self._staging(row) != expected_bundle:
                raise WorkbenchConflict("交付包在创建 PR 时发生变化，未覆盖最新记录")
            if not updates:
                return self._staging(row)
            updates["updated_at"] = time.time()
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE staging_bundles SET {cols} WHERE id = ?",
                (*updates.values(), bundle_id),
            )
            updated = conn.execute(
                "SELECT * FROM staging_bundles WHERE id = ?", (bundle_id,)
            ).fetchone()
            assert updated is not None
            return self._staging(updated)

    # ── Enterprise Links (Phase 2 写入，Phase 1 预留契约) ──────────────────

    def upsert_enterprise_link(
        self,
        *,
        owner_subject: str,
        desk_id: str,
        org_id: str,
        resource_type: EnterpriseResourceType,
        resource_id: str,
        title: str,
        snapshot: Mapping[str, Any],
    ) -> EnterpriseLinkRecord:
        if resource_type not in ENTERPRISE_RESOURCE_TYPES:
            raise WorkbenchError(f"不支持的企业上下文类型：{resource_type!r}")
        clean_org = _nonempty(org_id, "组织 ID", max_len=128)
        clean_res = _nonempty(resource_id, "资源 ID", max_len=128)
        clean_title = _nonempty(title, "资源标题", max_len=200)
        now = time.time()
        link_id = _new_id("lnk")
        with self._tx() as conn:
            self._require_desk_row(conn, owner_subject, desk_id)
            conn.execute(
                """
                INSERT INTO enterprise_links (
                    id, desk_id, org_id, resource_type, resource_id, title, snapshot_json, pulled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(desk_id, org_id, resource_type, resource_id)
                DO UPDATE SET title = excluded.title,
                              snapshot_json = excluded.snapshot_json,
                              pulled_at = excluded.pulled_at
                """,
                (
                    link_id,
                    desk_id,
                    clean_org,
                    resource_type,
                    clean_res,
                    clean_title,
                    _json_dumps(dict(snapshot)),
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT * FROM enterprise_links
                WHERE desk_id = ? AND org_id = ? AND resource_type = ? AND resource_id = ?
                """,
                (desk_id, clean_org, resource_type, clean_res),
            ).fetchone()
            assert row is not None
            return self._link(row)

    def list_enterprise_links(self, owner_subject: str, desk_id: str) -> list[EnterpriseLinkRecord]:
        with self._read() as conn:
            self._require_desk_row(conn, owner_subject, desk_id)
            rows = conn.execute(
                "SELECT * FROM enterprise_links WHERE desk_id = ? ORDER BY pulled_at DESC",
                (desk_id,),
            ).fetchall()
            return [self._link(row) for row in rows]

    def get_staging_bundle(self, owner_subject: str, bundle_id: str) -> StagingBundleRecord:
        with self._read() as conn:
            row = conn.execute(
                """
                SELECT b.* FROM staging_bundles b
                JOIN desks d ON d.id = b.desk_id
                WHERE b.id = ? AND d.owner_subject = ?
                """,
                (bundle_id, owner_subject),
            ).fetchone()
            if row is None:
                raise WorkbenchNotFound(f"暂存交付包不存在或无权访问：{bundle_id}")
            return self._staging(row)

    def find_desk_by_linked_work(
        self,
        owner_subject: str,
        *,
        org_id: str,
        linked_work_id: str,
        execution_host: ExecutionHost = "local_sidecar",
    ) -> Optional[DeskRecord]:
        with self._read() as conn:
            row = conn.execute(
                """
                SELECT * FROM desks
                WHERE owner_subject = ? AND org_id = ? AND linked_work_id = ? AND execution_host = ?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (owner_subject, org_id, linked_work_id, execution_host),
            ).fetchone()
            return self._desk(row) if row is not None else None

    # ── Enterprise PolicyEnvelope 持久化（ADR-043 Phase 2 / D5） ────────────

    def get_policy(self, org_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        # 一个工作区只有一套生效策略，不能让请求者用工作桌的 orgId 改选策略。
        # 旧库没有指针，延续重启前最后一次成功保存的策略。
        with self._read() as conn:
            if org_id is None:
                row = conn.execute(
                    """SELECT policy_json, revision FROM workbench_policies
                       ORDER BY (org_id = (SELECT value FROM schema_meta WHERE key='active_policy')) DESC,
                                updated_at DESC, rowid DESC LIMIT 1"""
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT policy_json, revision FROM workbench_policies WHERE org_id = ?",
                    (org_id.strip() or "_default",),
                ).fetchone()
            if row is None:
                return None
            parsed = _json_loads_dict(row["policy_json"])
            if parsed is None:
                raise WorkbenchError("工作台策略损坏，请联系管理员修复")
            parsed["revision"] = int(row["revision"])
            return parsed

    def save_policy(
        self,
        policy_dict: Mapping[str, Any],
        *,
        org_id: str = "",
        updated_by: str,
    ) -> dict[str, Any]:
        key = str(org_id or "").strip() or "_default"
        now = time.time()
        with self._tx() as conn:
            prev = conn.execute(
                "SELECT revision FROM workbench_policies WHERE org_id = ?",
                (key,),
            ).fetchone()
            next_rev = (int(prev["revision"]) + 1) if prev is not None else max(1, int(policy_dict.get("revision", 0)) + 1)
            stored = dict(policy_dict)
            stored["revision"] = next_rev
            stored["orgId"] = org_id or stored.get("orgId") or ""
            conn.execute(
                """
                INSERT INTO workbench_policies (org_id, policy_json, revision, updated_by, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(org_id) DO UPDATE SET
                    policy_json = excluded.policy_json,
                    revision = excluded.revision,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
                """,
                (key, _json_dumps(stored), next_rev, str(updated_by or "owner")[:128], now),
            )
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('active_policy', ?)", (key,)
            )
            return stored

    # ── 元数据审计日志（ADR-043 铁律 #2：仅元信息，不含提示词/源码） ─────────

    def append_audit(
        self,
        *,
        owner_subject: str,
        org_id: str,
        action: str,
        desk_id: Optional[str] = None,
        resource_ref: Optional[str] = None,
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> AuditLogRecord:
        audit_id = _new_id("aud")
        clean_action = _nonempty(action, "审计动作", max_len=64)
        now = time.time()
        meta_clean = dict(metadata or {})
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO workbench_audit_log (
                    id, owner_subject, org_id, action, desk_id, resource_ref, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    owner_subject,
                    str(org_id or "").strip(),
                    clean_action,
                    desk_id,
                    resource_ref,
                    _json_dumps(meta_clean),
                    now,
                ),
            )
        return AuditLogRecord(
            id=audit_id,
            owner_subject=owner_subject,
            org_id=str(org_id or "").strip(),
            action=clean_action,
            desk_id=desk_id,
            resource_ref=resource_ref,
            metadata=meta_clean,
            created_at=now,
        )

    def list_audit(self, *, org_id: Optional[str] = None, limit: int = 50) -> list[AuditLogRecord]:
        cap = max(1, min(int(limit), 1000))
        with self._read() as conn:
            if org_id:
                rows = conn.execute(
                    "SELECT * FROM workbench_audit_log WHERE org_id = ? ORDER BY created_at DESC LIMIT ?",
                    (org_id, cap),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM workbench_audit_log ORDER BY created_at DESC LIMIT ?",
                    (cap,),
                ).fetchall()
            return [self._audit_record(r) for r in rows]

    @staticmethod
    def _audit_record(r: sqlite3.Row) -> AuditLogRecord:
        return AuditLogRecord(
            id=str(r["id"]),
            owner_subject=str(r["owner_subject"]),
            org_id=str(r["org_id"]),
            action=str(r["action"]),
            desk_id=r["desk_id"],
            resource_ref=r["resource_ref"],
            metadata=_json_loads_dict(r["metadata_json"]) or {},
            created_at=float(r["created_at"]),
        )

    def admin_usage_overview(
        self, *, org_id: Optional[str] = None, days: int = 30
    ) -> dict[str, Any]:
        """企业级个人工具台纯元数据用量聚合（绝不读取源码、Diff、Prompt 或终端原文）。"""
        window_days = max(1, min(int(days), 365))
        cutoff = time.time() - window_days * 86400.0
        clean_org = str(org_id or "").strip()
        active_states = tuple(sorted(ACTIVE_SESSION_STATES))
        active_placeholders = ",".join("?" for _ in active_states)

        with self._read() as conn:
            desk_where = "WHERE (org_id = ? OR org_id IS NULL OR org_id = '' OR org_id = 'local')" if clean_org else ""
            desk_params: tuple[Any, ...] = (clean_org,) if clean_org else ()

            desk_rows = conn.execute(
                f"""
                SELECT id, owner_subject, execution_host, status, updated_at
                FROM desks
                {desk_where}
                """,
                desk_params,
            ).fetchall()

            desk_ids = [str(r["id"]) for r in desk_rows]
            total_desks = len(desk_rows)
            active_desks = sum(1 for r in desk_rows if r["status"] == "active")
            local_desks = sum(1 for r in desk_rows if r["execution_host"] == "local_sidecar")
            hosted_desks = sum(1 for r in desk_rows if r["execution_host"] == "server_hosted")

            subject_stats: dict[str, dict[str, Any]] = {}
            for r in desk_rows:
                sub = str(r["owner_subject"])
                entry = subject_stats.setdefault(
                    sub,
                    {
                        "ownerSubject": sub,
                        "deskCount": 0,
                        "activeDeskCount": 0,
                        "localDeskCount": 0,
                        "hostedDeskCount": 0,
                        "sessionCount": 0,
                        "activeSessionCount": 0,
                        "pushedCount": 0,
                        "lastActivityAt": 0.0,
                    },
                )
                entry["deskCount"] += 1
                if r["status"] == "active":
                    entry["activeDeskCount"] += 1
                if r["execution_host"] == "server_hosted":
                    entry["hostedDeskCount"] += 1
                else:
                    entry["localDeskCount"] += 1
                entry["lastActivityAt"] = max(entry["lastActivityAt"], float(r["updated_at"]))

            by_tool: list[dict[str, Any]] = []
            total_sessions = 0
            active_sessions = 0
            total_bundles = 0
            pushed_bundles = 0

            if desk_ids:
                desk_ph = ",".join("?" for _ in desk_ids)
                tool_rows = conn.execute(
                    f"""
                    SELECT tool_id, tool_kind,
                           COUNT(*) AS total_cnt,
                           SUM(CASE WHEN execution_state IN ({active_placeholders}) THEN 1 ELSE 0 END) AS active_cnt
                    FROM tool_sessions
                    WHERE desk_id IN ({desk_ph})
                    GROUP BY tool_id, tool_kind
                    ORDER BY total_cnt DESC, tool_id ASC
                    """,
                    (*active_states, *desk_ids),
                ).fetchall()
                for tr in tool_rows:
                    cnt = int(tr["total_cnt"])
                    act = int(tr["active_cnt"] or 0)
                    total_sessions += cnt
                    active_sessions += act
                    by_tool.append(
                        {
                            "toolId": str(tr["tool_id"]),
                            "toolKind": str(tr["tool_kind"]),
                            "sessionCount": cnt,
                            "activeCount": act,
                        }
                    )

                sess_by_sub = conn.execute(
                    f"""
                    SELECT d.owner_subject AS owner_subject,
                           COUNT(s.id) AS total_cnt,
                           SUM(CASE WHEN s.execution_state IN ({active_placeholders}) THEN 1 ELSE 0 END) AS active_cnt,
                           MAX(s.updated_at) AS max_updated
                    FROM tool_sessions s
                    JOIN desks d ON d.id = s.desk_id
                    WHERE s.desk_id IN ({desk_ph})
                    GROUP BY d.owner_subject
                    """,
                    (*active_states, *desk_ids),
                ).fetchall()
                for sr in sess_by_sub:
                    sub = str(sr["owner_subject"])
                    if sub in subject_stats:
                        subject_stats[sub]["sessionCount"] = int(sr["total_cnt"])
                        subject_stats[sub]["activeSessionCount"] = int(sr["active_cnt"] or 0)
                        if sr["max_updated"] is not None:
                            subject_stats[sub]["lastActivityAt"] = max(
                                subject_stats[sub]["lastActivityAt"], float(sr["max_updated"])
                            )

                bundle_rows = conn.execute(
                    f"""
                    SELECT d.owner_subject AS owner_subject,
                           COUNT(b.id) AS total_cnt,
                           SUM(CASE WHEN b.push_state = 'pushed_enterprise' THEN 1 ELSE 0 END) AS pushed_cnt,
                           MAX(b.updated_at) AS max_updated
                    FROM staging_bundles b
                    JOIN desks d ON d.id = b.desk_id
                    WHERE b.desk_id IN ({desk_ph})
                    GROUP BY d.owner_subject
                    """,
                    tuple(desk_ids),
                ).fetchall()
                for br in bundle_rows:
                    cnt = int(br["total_cnt"])
                    pushed = int(br["pushed_cnt"] or 0)
                    total_bundles += cnt
                    pushed_bundles += pushed
                    sub = str(br["owner_subject"])
                    if sub in subject_stats:
                        subject_stats[sub]["pushedCount"] = pushed
                        if br["max_updated"] is not None:
                            subject_stats[sub]["lastActivityAt"] = max(
                                subject_stats[sub]["lastActivityAt"], float(br["max_updated"])
                            )

            audit_filter = (
                "WHERE created_at >= ? AND (org_id = ? OR org_id = '' OR org_id = 'local')"
                if clean_org
                else "WHERE created_at >= ?"
            )
            audit_params: tuple[Any, ...] = (cutoff, clean_org) if clean_org else (cutoff,)
            audit_counts = conn.execute(
                f"""
                SELECT action, COUNT(*) AS cnt
                FROM workbench_audit_log
                {audit_filter}
                GROUP BY action
                """,
                audit_params,
            ).fetchall()
            action_map = {str(r["action"]): int(r["cnt"]) for r in audit_counts}
            recent_rows = conn.execute(
                f"SELECT * FROM workbench_audit_log {audit_filter} ORDER BY created_at DESC LIMIT 20",
                audit_params,
            ).fetchall()
            recent_audit = [self._audit_record(row).to_dict() for row in recent_rows]

        by_subject = sorted(
            subject_stats.values(),
            key=lambda x: (-float(x["lastActivityAt"]), x["ownerSubject"]),
        )

        return {
            "windowDays": window_days,
            "metadataOnly": True,
            "totals": {
                "subjects": len(by_subject),
                "desks": total_desks,
                "activeDesks": active_desks,
                "localDesks": local_desks,
                "hostedDesks": hosted_desks,
                "sessions": total_sessions,
                "activeSessions": active_sessions,
                "stagingBundles": total_bundles,
                "pushedBundles": pushed_bundles,
                "pullCount": action_map.get("enterprise_pull", 0),
                "pushCount": action_map.get("enterprise_push", 0),
                "auditEventsInWindow": sum(action_map.values()),
            },
            "byTool": by_tool,
            "bySubject": by_subject,
            "recentAudit": recent_audit,
        }

    # ── 自定义多平台 Agent 引擎注册（Phase 7） ────────────────────────────

    def list_custom_tools(self) -> list[dict[str, Any]]:
        with self._read() as conn:
            rows = conn.execute("SELECT * FROM custom_tools ORDER BY updated_at DESC, tool_id ASC").fetchall()
            return [
                {
                    "toolId": str(r["tool_id"]),
                    "name": str(r["name"]),
                    "vendor": str(r["vendor"]),
                    "protocol": str(r["protocol"]),
                    "binaryName": str(r["binary_name"]),
                    "extraArgs": [str(a) for a in _json_loads_list(r["args_json"])],
                    "promptFlag": str(r["prompt_flag"]),
                    "summary": str(r["summary"]),
                    "installUrl": str(r["install_url"]),
                    "authCommand": str(r["auth_command"]),
                    "createdAt": float(r["created_at"]),
                    "updatedAt": float(r["updated_at"]),
                }
                for r in rows
            ]

    def upsert_custom_tool(
        self,
        *,
        tool_id: str,
        name: str,
        vendor: str = "Custom",
        protocol: str = "acp",
        binary_name: str,
        extra_args: Sequence[str] = (),
        prompt_flag: str = "-p",
        summary: str = "",
        install_url: str = "",
        auth_command: str = "",
    ) -> dict[str, Any]:
        clean_id = str(tool_id or "").strip().lower()
        if not _CUSTOM_TOOL_ID_RE.fullmatch(clean_id):
            raise WorkbenchError("自定义工具 ID 仅支持 2–48 位小写字母、数字、连字符或下划线")
        if clean_id in _RESERVED_TOOL_IDS:
            raise WorkbenchError(f"不能覆盖内置保留引擎 ID：{clean_id}")
        clean_name = _nonempty(name, "引擎名称", max_len=64)
        clean_vendor = str(vendor or "Custom").strip()[:64] or "Custom"
        if protocol not in ("acp", "stream_json", "cli_text"):
            raise WorkbenchError("协议类型仅支持 acp、stream_json 或 cli_text")
        clean_bin = str(binary_name or "").strip()
        if not _SAFE_BINARY_RE.fullmatch(clean_bin) or ".." in clean_bin:
            raise WorkbenchError("可执行文件名或路径包含非法字符")
        clean_args: list[str] = []
        for arg in extra_args:
            s = str(arg).strip()
            if not s:
                continue
            if len(s) > 128 or any(ch in s for ch in ("\n", "\r", "\x00")):
                raise WorkbenchError("启动参数格式无效")
            clean_args.append(s)
        if len(clean_args) > 20:
            raise WorkbenchError("自定义启动参数最多 20 项")
        clean_flag = str(prompt_flag or "").strip()[:32]
        if any(ch in clean_flag for ch in ("\n", "\r", "\x00", " ")):
            raise WorkbenchError("promptFlag 不能包含空格或控制字符")
        now = time.time()
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT created_at FROM custom_tools WHERE tool_id = ?", (clean_id,)
            ).fetchone()
            created_at = float(existing["created_at"]) if existing is not None else now
            conn.execute(
                """
                INSERT INTO custom_tools (
                    tool_id, name, vendor, protocol, binary_name, args_json, prompt_flag,
                    summary, install_url, auth_command, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tool_id) DO UPDATE SET
                    name = excluded.name,
                    vendor = excluded.vendor,
                    protocol = excluded.protocol,
                    binary_name = excluded.binary_name,
                    args_json = excluded.args_json,
                    prompt_flag = excluded.prompt_flag,
                    summary = excluded.summary,
                    install_url = excluded.install_url,
                    auth_command = excluded.auth_command,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_id,
                    clean_name,
                    clean_vendor,
                    protocol,
                    clean_bin,
                    _json_dumps(clean_args),
                    clean_flag,
                    str(summary or "").strip()[:240],
                    str(install_url or "").strip()[:256],
                    str(auth_command or "").strip()[:128],
                    created_at,
                    now,
                ),
            )
        return {
            "toolId": clean_id,
            "name": clean_name,
            "vendor": clean_vendor,
            "protocol": protocol,
            "binaryName": clean_bin,
            "extraArgs": clean_args,
            "promptFlag": clean_flag,
            "summary": str(summary or "").strip()[:240],
            "installUrl": str(install_url or "").strip()[:256],
            "authCommand": str(auth_command or "").strip()[:128],
            "createdAt": created_at,
            "updatedAt": now,
        }

    def delete_custom_tool(self, tool_id: str) -> None:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM custom_tools WHERE tool_id = ?", (tool_id,))
            if cur.rowcount == 0:
                raise WorkbenchNotFound(f"自定义引擎不存在：{tool_id}")

    # ── 仓库引导脚本信任表（vorto.yaml / orca.yaml，按精确内容 SHA-256 授权） ──

    def get_repo_bootstrap_trust(self, repo_root: str) -> Optional[dict[str, Any]]:
        clean = str(Path(repo_root).expanduser().resolve())
        with self._read() as conn:
            row = conn.execute(
                "SELECT repo_root, script_hash, trusted_by, trusted_at FROM repo_bootstrap_trust WHERE repo_root = ?",
                (clean,),
            ).fetchone()
            if row is None:
                return None
            return {
                "repoRoot": str(row["repo_root"]),
                "scriptHash": str(row["script_hash"]),
                "trustedBy": str(row["trusted_by"]),
                "trustedAt": float(row["trusted_at"]),
            }

    def set_repo_bootstrap_trust(
        self, repo_root: str, *, script_hash: str, trusted_by: str
    ) -> dict[str, Any]:
        clean = str(Path(repo_root).expanduser().resolve())
        clean_hash = _nonempty(script_hash, "script_hash", max_len=128)
        now = time.time()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO repo_bootstrap_trust (repo_root, script_hash, trusted_by, trusted_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(repo_root) DO UPDATE SET
                    script_hash = excluded.script_hash,
                    trusted_by = excluded.trusted_by,
                    trusted_at = excluded.trusted_at
                """,
                (clean, clean_hash, str(trusted_by or "owner")[:128], now),
            )
        return {
            "repoRoot": clean,
            "scriptHash": clean_hash,
            "trustedBy": str(trusted_by or "owner")[:128],
            "trustedAt": now,
        }

    def revoke_repo_bootstrap_trust(self, repo_root: str) -> bool:
        clean = str(Path(repo_root).expanduser().resolve())
        with self._tx() as conn:
            cur = conn.execute(
                "DELETE FROM repo_bootstrap_trust WHERE repo_root = ?",
                (clean,),
            )
            return cur.rowcount > 0

    # ── PTY 滚动日志（不入 SQLite，防大输出撑爆库文件） ───────────────────

    def pty_log_path(self, session_id: str) -> Path:
        if not _SAFE_ID_RE.fullmatch(session_id):
            raise WorkbenchError("无效的会话标识")
        return self.pty_logs_dir / f"{session_id}.log"

    def append_pty_log(
        self,
        session_id: str,
        chunk: bytes,
        *,
        max_bytes: int = DEFAULT_PTY_LOG_MAX_BYTES,
    ) -> None:
        if not chunk:
            return
        path = self.pty_log_path(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "ab") as fh:
            fh.write(chunk)
        _chmod_private(path)
        size = path.stat().st_size
        if size > max_bytes:
            # 保留最新尾部（原子替换，防止截断写一半损坏）
            with open(path, "rb") as fh:
                fh.seek(-max_bytes, os.SEEK_END)
                tail = fh.read()
            tmp = path.with_suffix(".log.tmp")
            with open(tmp, "wb") as fh:
                fh.write(tail)
            _chmod_private(tmp)
            os.replace(tmp, path)

    def read_pty_tail(
        self, session_id: str, *, max_bytes: int = DEFAULT_PTY_TAIL_BYTES
    ) -> bytes:
        path = self.pty_log_path(session_id)
        if not path.is_file():
            return b""
        size = path.stat().st_size
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(-max_bytes, os.SEEK_END)
            return fh.read()

    def _remove_pty_log(self, session_id: str) -> None:
        try:
            path = self.pty_log_path(session_id)
            if path.exists():
                path.unlink()
        except (WorkbenchError, OSError):
            pass
