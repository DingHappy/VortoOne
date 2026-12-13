"""话题目标（原 Mission）的草案，挂在团队频道话题的第一条消息上。

ADR-038 第 7 步（主人 2026-12-10 定）：Mission 并进话题。所有者和成员都能给话题设目标；
成员设的记在 ``mission_setters`` 里，之后每一步都按他的身份办事（办事级别与每月用量封顶）。
负责的 agent 可以是原生 agent，也可以是 Harness Hub 接入的团队 agent；个人 Codex 和写代码的 agent 暂不行。
台账表沿用 ``mission_*`` 的名字。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from src.workflow.members import channel_threads
from src.workflow.members.channel_history import OWNER_KEY, _stamp
from src.workflow.members.channels import TeamChannels
from src.workflow.members.registry import Missing, Refused
from src.workflow.tasks.tasks import TASK_STATE_LOCK


_ROWS = (
    " FROM mission_drafts AS draft"
    " JOIN messages AS root ON root.id = draft.thread_id AND root.thread IS NULL"
)


class DraftConflict(ValueError):
    """The thread already has a draft with different content."""


class DraftClosed(ValueError):
    """A repeated request does not match the recorded draft closure."""


class AgentUnavailable(ValueError):
    """The selected staff member is no longer available for a new draft."""


def check_goal_agent(member, role):
    """负责推进话题目标的 agent：原生 agent，或 Harness Hub 接入的团队 agent（它们有团队工具）。
    个人 Codex 只接所有者在频道里直接叫的事；写代码的 agent 交付走开发流程，都不自动推进。不行抛 ValueError。"""
    from src.workflow.staff.roles import harness_specialist_role
    if role.get("project_binding"):
        raise ValueError("这个 agent 的岗位要写代码，写代码的事请在话题里直接交给它，不能设成自动推进的目标")
    if member["engine"] != "vortocode" and not harness_specialist_role(role):
        raise ValueError("这个 agent 不能负责推进话题目标：请选原生 agent，或从 Harness Hub 接入的团队 agent")


def _has_table(conn, name):
    # Older homes can open their existing history read-only before its first migration.
    return conn is not None and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,),
    ).fetchone() is not None


def setter_of(conn, mission_id):
    """设这个目标的成员 id；所有者设的（或旧的 Mission）返回 None。"""
    if not _has_table(conn, "mission_setters"):
        return None
    row = conn.execute("SELECT person FROM mission_setters WHERE mission_id = ?", (mission_id,)).fetchone()
    return row["person"] if row else None


def _draft_rows(conn):
    # Keep the original draft check constraint; cancelation and execution are recorded beside it.
    closures = _has_table(conn, "mission_draft_closures")
    runs = _has_table(conn, "mission_runs")
    closed_at = ("closure.closed_at" if closures else "NULL")
    note = ("closure.note" if closures else "NULL")
    status = ("CASE WHEN closure.mission_id IS NULL THEN draft.status ELSE 'canceled' END" if closures
              else "draft.status")
    if runs:
        closed_at = f"COALESCE(run.closed_at, {closed_at})"
        note = f"COALESCE(run.close_note, {note})"
        status = f"COALESCE(run.status, {status})"
    joins = (" LEFT JOIN mission_draft_closures AS closure ON closure.mission_id = draft.id" if closures else "")
    if runs:
        joins += " LEFT JOIN mission_runs AS run ON run.mission_id = draft.id"
    started = ("run.started_at, run.paused_at, run.pause_reason, COALESCE(run.resume_tasks, 0) AS resume_tasks,"
               " COALESCE(run.steps, 0) AS run_steps" if runs else
               "NULL AS started_at, NULL AS paused_at, NULL AS pause_reason, 0 AS resume_tasks, 0 AS run_steps")
    return (
        f"WITH drafts AS (SELECT draft.*, root.channel AS channel_id, {closed_at} AS closed_at, {note} AS note,"
        f" {status} AS current_status, {started}" + _ROWS + joins + ") "
    )


OPEN = ("proposed", "active", "paused", "awaiting_close")
CLOSED = ("done", "canceled")


class MissionDrafts:
    def __init__(self, channels: TeamChannels):
        self.channels = channels

    def _owner(self, actor):
        if not actor.is_owner or actor.id != self.channels.owner_id:
            raise Refused("只有所有者可以访问这家的任务草案")

    def _setter_or_owner(self, conn, actor, mission_id, *, approves=False):
        """所有者、设这个目标的人，或持有「批准」的成员（approves，由 web 层判定，ADR-039 决定 6）。"""
        if actor.is_owner and actor.id == self.channels.owner_id:
            return
        if not actor.is_member or (setter_of(conn, mission_id) != actor.id and not approves):
            raise Refused("只有所有者、设这个目标的人和有批准权限的人能这样做")

    def _can_read(self, state, actor, channel_id):
        try:
            self.channels._find(state, actor, channel_id, archived=False, joined=True)
        except (Missing, Refused):
            return False
        return True

    def _load(self, conn, identifier, *, by_thread=False):
        if not _has_table(conn, "mission_drafts"):
            return None
        key = "thread_id" if by_thread else "id"
        return conn.execute(
            _draft_rows(conn) + f"SELECT * FROM drafts WHERE {key} = ?", (identifier,)
        ).fetchone()

    def create(self, actor, thread_id, staff_id, title, goal):
        """Commit a draft while the current channel ACL and staff revisions are stable.

        所有者和成员都能设目标；成员能不能叫这个 agent 由 web 层按频道权限和办事级别先核对。"""
        from src.scheduling.staff_runner import get_staff_service

        if not (actor.is_owner and actor.id == self.channels.owner_id) and not actor.is_member:
            raise Refused("只有所有者和成员能给话题设目标")
        registry = self.channels.registry
        history = self.channels.history
        with TASK_STATE_LOCK, registry._locked_state() as state:
            with history.database() as conn:
                root_message = history.find_by_id(conn, thread_id)
                channel_id = root_message["channel"]
                if root_message["thread"] is not None or not self._can_read(state, actor, channel_id):
                    raise Missing("没有可用的团队频道线程")
                if state["channels"][channel_id].get("local_only"):
                    raise Refused("本机问答频道不支持自动推进目标")
                previous = self._load(conn, thread_id, by_thread=True)
                if previous is not None:
                    if ((previous["staff_id"], previous["title"], previous["goal"]) != (staff_id, title, goal)
                            or setter_of(conn, previous["id"]) != (actor.id if actor.is_member else None)):
                        raise DraftConflict("这个话题已经设了另一个目标")
                    return dict(previous)
                # Thread archive and draft insertion share the outer registry lock.
                channel_threads.read(conn, thread_id).allow_reply()

            try:
                service = get_staff_service(registry.root)
                staff, role = service.assignment({"member": staff_id, "prompt": goal})
                check_goal_agent(staff, role)
                service.executable(role)
            except ValueError as error:
                raise AgentUnavailable(str(error)) from error

            draft_id = "mission-" + uuid.uuid4().hex
            with history.database(write=True) as conn:
                conn.execute(
                    "INSERT INTO mission_drafts"
                    " (id, thread_id, owner, staff_id, staff_revision, role_id, role_revision,"
                    " title, goal, status, revision, created)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'proposed', 1, ?)",
                    (draft_id, thread_id, OWNER_KEY, staff["id"], staff["revision"], role["id"],
                     role["revision"], title, goal, _stamp(datetime.now(timezone.utc))),
                )
                if actor.is_member:
                    conn.execute("INSERT INTO mission_setters (mission_id, person, created) VALUES (?, ?, ?)",
                                 (draft_id, actor.id, _stamp(datetime.now(timezone.utc))))
                # 新代码设的目标都在合并之后（服务启动时先做一次性迁移，见 mission_runs.merge_into_topics）
                conn.execute("INSERT OR IGNORE INTO mission_merges (version, done) VALUES (1, ?)",
                             (_stamp(datetime.now(timezone.utc)),))
                return dict(self._load(conn, draft_id))

    def _get_visible(self, conn, state, actor, identifier, *, by_thread=False):
        draft = self._load(conn, identifier, by_thread=by_thread)
        if draft is None or not self._can_read(state, actor, draft["channel_id"]):
            raise Missing("没有这个任务草案")
        return draft

    def get(self, actor, identifier, *, by_thread=False):
        """能读这个频道的人都能看到（成员能做什么由 Mission 里的身份决定，见 mission_runs）。"""
        with self.channels.registry._locked_state() as state, self.channels.history.database() as conn:
            return dict(self._get_visible(conn, state, actor, identifier, by_thread=by_thread))

    def cancel(self, actor, identifier, note, *, approves=False):
        """Cancel a draft once while the source access remains stable（所有者、设目标的人或有批准权限的人）。"""
        history = self.channels.history
        with self.channels.registry._locked_state() as state:
            with history.database() as conn:
                draft = self._get_visible(conn, state, actor, identifier)
                self._setter_or_owner(conn, actor, identifier, approves=approves)
                if draft["started_at"] is not None:
                    raise DraftClosed("这个任务已经开始，不再是草案")
                if draft["closed_at"] is not None:
                    if draft["note"] != note:
                        raise DraftClosed("这个任务草案已取消")
                    return dict(draft)
            with history.database(write=True) as conn:
                closed_at = _stamp(datetime.now(timezone.utc))
                conn.execute(
                    "INSERT INTO mission_draft_closures (mission_id, closed_at, note) VALUES (?, ?, ?)",
                    (identifier, closed_at, note),
                )
                return dict(self._load(conn, identifier))

    def assigned_model(self, actor, identifier):
        """Read the model while the draft's staff and role revisions still match."""
        from src.workflow.staff.registry import StaffRegistry

        with TASK_STATE_LOCK:
            draft = self.get(actor, identifier)
            registry = StaffRegistry(self.channels.registry.root)
            try:
                staff = registry.member(draft["staff_id"])
                role = registry.role(draft["role_id"])
            except ValueError as error:
                raise AgentUnavailable("草案绑定的专员或岗位登记不可用") from error
            if (staff.get("revision"), staff.get("role"), staff.get("status")) != (
                    draft["staff_revision"], draft["role_id"], "active"):
                raise AgentUnavailable("草案绑定的专员已变更，无法读取原配置")
            if not role["enabled"] or role["revision"] != draft["role_revision"]:
                raise AgentUnavailable("草案绑定的岗位已变更，无法读取原配置")
            model = staff.get("model", "")
            if not isinstance(model, str) or len(model) > 160:
                raise AgentUnavailable("草案绑定的专员模型配置无效")
            return model

    def listing(self, actor, *, channel_id=None, staff_id=None, query="", limit=50, status="open"):
        """所有者看全部；成员看他能读的频道里的（主人 2026-11-23 定：Mission 内容本来就在话题里）。"""
        counts = {"active": 0, "waitingYou": 0, "closed": 0}
        with self.channels.registry._locked_state() as state, self.channels.history.database() as conn:
            if not _has_table(conn, "mission_drafts"):
                return [], counts
            allowed = {channel_id for channel_id in state["channels"] if self._can_read(state, actor, channel_id)}
            conn.create_function("mission_channel_readable", 1, lambda key: key in allowed)
            filters = ["mission_channel_readable(channel_id)"]
            arguments = []
            if channel_id is not None:
                filters.append("channel_id = ?")
                arguments.append(channel_id)
            if staff_id is not None:
                filters.append("staff_id = ?")
                arguments.append(staff_id)
            if query:
                conn.create_function("mission_casefold", 1, str.casefold)
                filters.append("(instr(mission_casefold(title), ?) OR instr(mission_casefold(goal), ?))")
                arguments.extend([query.casefold()] * 2)
            projection = _draft_rows(conn)
            matching = " FROM drafts WHERE " + " AND ".join(filters)
            by_status = dict(conn.execute(
                projection + "SELECT current_status, count(*)" + matching + " GROUP BY current_status", arguments,
            ))
            counts["active"] = sum(by_status.get(name, 0) for name in OPEN)
            counts["waitingYou"] = by_status.get("awaiting_close", 0)
            counts["closed"] = sum(by_status.get(name, 0) for name in CLOSED)
            wanted = {"open": OPEN, "closed": CLOSED, "waiting_you": ("awaiting_close",)}.get(status, (status,))
            marks = ",".join("?" for _ in wanted)
            rows = conn.execute(
                projection + "SELECT *" + matching
                + f" AND current_status IN ({marks}) ORDER BY created DESC, id DESC LIMIT ?",
                [*arguments, *wanted, limit]
            )
            return [dict(row) for row in rows], counts

    def channel_work(self, actor, channel_id, *, limit):
        """Read recent visible missions, with one entry for each mission rather than its steps."""
        with self.channels.registry._locked_state() as state, self.channels.history.database() as conn:
            if not self._can_read(state, actor, channel_id):
                raise Missing("没有这个频道")
            if not _has_table(conn, "mission_drafts"):
                return []
            step_activity = (
                "COALESCE((SELECT max(COALESCE(step.finished, step.created)) FROM mission_steps step "
                "WHERE step.mission_id = drafts.id), '')" if _has_table(conn, "mission_steps") else "''"
            )
            return [dict(row) for row in conn.execute(
                _draft_rows(conn) + "SELECT id, thread_id, staff_id, title, current_status, "
                "max(created, COALESCE(started_at, ''), COALESCE(paused_at, ''), COALESCE(closed_at, ''), "
                + step_activity + ") AS updated FROM drafts WHERE channel_id = ? "
                "ORDER BY current_status IN ('proposed', 'active', 'paused', 'awaiting_close') DESC, "
                "updated DESC, id DESC LIMIT ?", (channel_id, limit),
            )]
