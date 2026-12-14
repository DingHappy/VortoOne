"""离职交接（docs/DEPARTURE_HANDOVER.md）：移出一个成员前，把他手上团队的事交给一个接手人。

交的是团队的事：他设的 Mission、看板上派给他还没完成的卡、他建的例行工作、别人找他还没处理的请求、他建的频道。
云盘只在移出的人勾选时才交（主人 2026-12-14 定，默认不勾）：他云盘里现有的文件整份搬进接手人的云盘。
私人的（个人邮箱、私人助理、人和人之间的私聊）不在这里。

接手人看不到的不交：Mission、卡、请求都要接手人读得到它所在的频道，否则照移出的老规矩处理（请求随他删掉，
Mission 与卡留着原样）。例行工作交过去一律先停下，接手人核对后再打开；接手人是所有者时照旧走「创建者已离开」的
接手。这里只交接，不移出；调用方先核对操作人能移出他，再交接，再移出。
"""
from __future__ import annotations

import json
import os
from contextlib import ExitStack
from typing import Any, Dict, Iterable, List, Tuple

from src.agents.principal import MEMBER, OWNER, Principal
from src.workflow.members.channel_history import OWNER_KEY
from src.workflow.members.mission_drafts import _draft_rows, _has_table
from src.workflow.members.registry import Missing, Refused

KINDS = ("missions", "cards", "routines", "requests", "channels")
OPEN_REQUEST_STATES = ("pending", "accepted")
CLOSED_CARD_STAGES = ("done", "canceled")


def heir_principal(channels, heir_user_id: str) -> Principal:
    """接手人的身份：所有者的 userId 或在册成员的 id。"""
    if heir_user_id == channels.owner_id:
        return Principal(OWNER, channels.owner_id, str(channels.registry.root))
    if heir_user_id not in channels.registry.snapshot()["members"]:
        raise Missing("接手人不在册")
    return Principal(MEMBER, heir_user_id, str(channels.registry.root))


def _key(principal: Principal) -> str:
    return OWNER_KEY if principal.is_owner else principal.id


def _person(channels, principal: Principal) -> Dict[str, str]:
    return {"type": "person", "id": channels.owner_id if principal.is_owner else principal.id}


class _Reader:
    """在同一份登记快照上判断接手人读不读得到一个频道。"""

    def __init__(self, channels, state, heir: Principal):
        self.channels, self.state, self.heir = channels, state, heir
        self._seen: Dict[str, bool] = {}

    def __call__(self, channel_id: str | None) -> bool:
        if not channel_id:
            return False
        if channel_id not in self._seen:
            try:
                self.channels._find(self.state, self.heir, channel_id, archived=False, joined=True)
                self._seen[channel_id] = True
            except (Missing, Refused):
                self._seen[channel_id] = False
        return self._seen[channel_id]


def _missions(conn, leaver: str) -> List[Tuple[str, str]]:
    """他设的、还没结束的 Mission：(id, 频道)。"""
    if not _has_table(conn, "mission_setters"):
        return []
    rows = conn.execute(_draft_rows(conn) + "SELECT drafts.id, drafts.channel_id FROM drafts "
                        "JOIN mission_setters AS setter ON setter.mission_id = drafts.id "
                        "WHERE setter.person = ? AND drafts.closed_at IS NULL", (leaver,)).fetchall()
    return [(row["id"], row["channel_id"]) for row in rows]


def _requests(conn, leaver: str) -> List[Any]:
    """别人找他、还没处理的请求。"""
    if not _has_table(conn, "person_mentions"):
        return []
    marks = ",".join("?" for _ in OPEN_REQUEST_STATES)
    return conn.execute(f"SELECT id, channel, message FROM person_mentions WHERE recipient = ? "
                        f"AND state IN ({marks}) AND done_at IS NULL", (leaver, *OPEN_REQUEST_STATES)).fetchall()


def _cards(board, leaver: str) -> List[Dict[str, Any]]:
    mine = {"type": "person", "id": leaver}
    return [issue for issue in board.issues()
            if issue.get("assignee") == mine and issue.get("status") not in CLOSED_CARD_STAGES]


def _card_visible(issue: Dict[str, Any], heir: Principal, heir_person: Dict[str, str], readable) -> bool:
    """接手人现在看不看得到这张卡：和看板自己的规则一样（web/app_board.can_see），只是不算「派给他」这一条——
    卡交过去以后他就是负责人了，按那一条算等于什么卡都能交。"""
    from src.workflow.board.channel_tasks import message_channel
    channel_id = message_channel(issue)
    if channel_id is not None:
        return readable(channel_id)
    if heir.is_owner:
        return True
    audience = issue.get("audience") or {}
    return (audience.get("mode") == "everyone" or heir_person["id"] in (audience.get("userIds") or [])
            or (issue.get("createdBy") or {}).get("id") == heir_person["id"])


def _split(items: Iterable[Any], keep) -> Tuple[list, int]:
    kept, skipped = [], 0
    for item in items:
        if keep(item):
            kept.append(item)
        else:
            skipped += 1
    return kept, skipped


def _gather(channels, leaver: str, heir: Principal) -> Dict[str, Any]:
    from src.workflow.board.store import Board
    from src.workflow.staff.routines import Routines

    root = str(channels.registry.root)
    heir_person = _person(channels, heir)
    with channels.registry._locked_state() as state:
        readable = _Reader(channels, state, heir)
        try:
            with channels.history.database() as conn:
                missions, requests = _missions(conn, leaver), _requests(conn, leaver)
        except FileNotFoundError:
            missions, requests = [], []
        joined_at = {row["channel"]: (state["channels"].get(row["channel"]) or {}).get("joined", {}).get(_key(heir))
                     for row in requests}
        missions, skipped_missions = _split(missions, lambda item: readable(item[1]))
        requests, skipped_requests = _split(requests, lambda row: readable(row["channel"]) and joined_at[row["channel"]])
        cards, skipped_cards = _split(_cards(Board(root), leaver),
                                      lambda issue: _card_visible(issue, heir, heir_person, readable))
    return {
        "missions": missions, "requests": requests, "joined_at": joined_at, "cards": cards,
        "routines": Routines(root).created_by(leaver),
        "channels": channels.registry.channels_created_by(leaver),
        "skipped": skipped_missions + skipped_requests + skipped_cards,
    }


def _drive_of(root: str, person: Principal | str):
    """一个人的云盘：所有者是家里的私有上传库，成员是他个人空间里那份（web/app_views.member_drive 同一处）。"""
    from src.agents.tools.artifacts import ArtifactStore
    from src.workflow.members import personal_space
    if isinstance(person, Principal) and person.is_owner:
        return ArtifactStore(root, desktop_uploads=True)
    member_id = person.id if isinstance(person, Principal) else person
    return ArtifactStore(personal_space.space_root(root, member_id), desktop_uploads=True)


def _drive_entries(store) -> List[Any]:
    """云盘里现有的文件：每个是一个目录，名字是合法的 id、里面有 meta.json；暂存目录、锁文件和链接都不算。"""
    if not store.root.is_dir() or store.root.is_symlink():
        return []
    return [entry for entry in sorted(store.root.iterdir())
            if store._safe_id(entry.name) == entry.name and entry.is_dir() and not entry.is_symlink()
            and (entry / "meta.json").is_file() and not (entry / "meta.json").is_symlink()]


def drive_files(root: str, leaver: str) -> int:
    """他云盘里现有几个文件（回收站里的不算）。读不到就当没有。"""
    try:
        return len(_drive_entries(_drive_of(root, leaver)))
    except (OSError, ValueError):
        return 0


def _hand_over_drive(root: str, leaver: str, heir: Principal) -> Tuple[int, bool]:
    """把他云盘里现有的文件整份搬进接手人的云盘，返回 (搬了几个, 有没有没搬成的)。

    两边的库都锁上（按路径排序，免得两次交接互相等）再一个个目录改名；接手人那边已有同名的不覆盖。
    回收站不搬：和他的个人空间一起，7 天后删。"""
    source, target = _drive_of(root, leaver), _drive_of(root, heir)
    if source.root.resolve() == target.root.resolve():
        raise ValueError("接手人的云盘就是他自己的")
    moved, missed = 0, False
    with ExitStack() as locks:
        for store in sorted((source, target), key=lambda item: str(item.root)):
            locks.enter_context(store._mutation())
        os.chmod(target.root, 0o700)
        for entry in _drive_entries(source):
            destination = target.root / entry.name
            if destination.exists() or destination.is_symlink():
                missed = True
                continue
            try:
                os.rename(entry, destination)
                moved += 1
            except OSError:
                missed = True
    return moved, missed


def preview(channels, leaver: str, heir: Principal) -> Dict[str, int]:
    """交给这个接手人会交多少：每类几件，以及接手人看不到、所以不交的有几件。"""
    found = _gather(channels, leaver, heir)
    return {**{kind: len(found[kind]) for kind in KINDS}, "skipped": found["skipped"]}


def hand_over(channels, actor: Principal, leaver: str, heir: Principal, *, drive: bool = False) -> Dict[str, Any]:
    """交接，返回每类交了几件；某一类没交成（存储读写失败）记进 failed，其余照交，已交的不回滚。
    ``drive``：移出的人勾了「把云盘交给接手人」。"""
    from src.workflow.board.store import Board, BoardError, NotFound
    from src.workflow.staff.routines import Routines

    if _key(heir) == leaver:
        raise ValueError("接手人不能是被移出的人")
    root = str(channels.registry.root)
    found = _gather(channels, leaver, heir)
    heir_key = _key(heir)
    done: Dict[str, int] = {kind: 0 for kind in KINDS}
    if drive:
        done["drive"] = 0
    failed: List[str] = []

    try:
        with channels.registry._locked_state(), channels.history.database(write=True) as conn:
            for mission_id, _ in found["missions"]:
                if heir.is_owner:            # 所有者设的 Mission 不记 setter
                    conn.execute("DELETE FROM mission_setters WHERE mission_id = ? AND person = ?", (mission_id, leaver))
                else:
                    conn.execute("UPDATE mission_setters SET person = ? WHERE mission_id = ? AND person = ?",
                                 (heir_key, mission_id, leaver))
                done["missions"] += 1
            for row in found["requests"]:
                taken = conn.execute("SELECT 1 FROM person_mentions WHERE channel = ? AND message = ? AND recipient = ?",
                                     (row["channel"], row["message"], heir_key)).fetchone()
                if taken:                    # 同一条消息也找了接手人：他那条还在，不重复
                    continue
                conn.execute("UPDATE person_mentions SET recipient = ?, joined_at = ?, revision = revision + 1 "
                             "WHERE id = ? AND recipient = ?",
                             (heir_key, found["joined_at"][row["channel"]], row["id"], leaver))
                done["requests"] += 1
    except (OSError, ValueError) as error:
        if not isinstance(error, FileNotFoundError) or found["missions"] or found["requests"]:
            failed += ["missions", "requests"]

    board, author = Board(root), _person(channels, actor)
    for issue in found["cards"]:
        try:
            board.update(issue["id"], author, {"assignee": _person(channels, heir)})
            done["cards"] += 1
        except (BoardError, NotFound, OSError, ValueError):
            if "cards" not in failed:
                failed.append("cards")

    if not heir.is_owner and found["routines"]:
        try:
            done["routines"] = Routines(root).hand_over(leaver, heir.id)
        except (OSError, ValueError):
            failed.append("routines")

    if found["channels"]:
        try:
            done["channels"] = channels.registry.hand_over_channels(leaver, heir_key)
        except (OSError, ValueError, Missing):
            failed.append("channels")

    if drive:
        try:
            done["drive"], missed = _hand_over_drive(root, leaver, heir)
            if missed:
                failed.append("drive")
        except (OSError, ValueError):
            failed.append("drive")

    if done["requests"]:
        from src.workflow.members import inbox_events
        try:
            inbox_events.notify_member(root, heir.id if heir.is_member else channels.owner_id)
        except (OSError, ValueError):
            pass
    return {"handed": done, "skipped": found["skipped"], "failed": failed,
            "routinesAwaitingOwner": len(found["routines"]) if heir.is_owner else 0}


def describe(result: Dict[str, Any]) -> str:
    """给审计用的一行：只有数目，不带内容。"""
    return json.dumps({"handed": result["handed"], "skipped": result["skipped"], "failed": result["failed"]},
                      ensure_ascii=False, sort_keys=True)
