"""一次明确的 GitHub Actions 构建跟进。绑定在话题目标上，永远不派 Agent。"""
from src.workflow.members import channel_threads, inbox_events
from src.workflow.members.mission_drafts import _has_table
from src.workflow.members.registry import Missing, Refused


CONCLUSIONS = {
    "success": "构建成功", "failure": "构建失败", "cancelled": "构建已取消", "timed_out": "构建超时",
    "action_required": "构建需要人工处理", "skipped": "构建已跳过", "stale": "构建已过期",
    "neutral": "构建无明确结论", "startup_failure": "构建启动失败",
}


def get(conn, mission_id):
    if _has_table(conn, "mission_ci"):
        return conn.execute("SELECT * FROM mission_ci WHERE mission_id = ?", (mission_id,)).fetchone()


def check_control(conn, actor, mission_id):
    watch = get(conn, mission_id)
    if watch and watch["recipient"] != actor.id:
        raise Refused("只有订阅者可以控制这次 CI 跟进")
    return watch


def _scope(drafts, conn, state, actor, mission_id):
    drafts._owner(actor)
    row = drafts._get_visible(conn, state, actor, mission_id)
    channel = row["channel_id"]
    if state["channels"][channel].get("local_only"):
        raise Refused("本机频道不可订阅外部构建")
    drafts.channels.history.find(conn, channel, row["thread_id"])
    channel_threads.read(conn, row["thread_id"]).allow_reply()
    return row


def start(drafts, actor, mission_id, *, repository, headSha, workflowId, runId, runAttempt, recipientId):
    """所有者只可为自己订阅。用已有的目标生命周期，聊天、重启都不自动继续。"""
    from src.workflow.members.mission_runs import WrongStatus, _now

    channels = drafts.channels
    with channels.registry._locked_state() as state, channels.history.database(write=True) as conn:
        row = _scope(drafts, conn, state, actor, mission_id)
        if recipientId != actor.id:
            raise Refused("只可为自己订阅")
        if row["current_status"] != "proposed":
            raise WrongStatus("只可在目标开始之前选择跟进 CI")
        repo = repository.lower()
        if conn.execute("SELECT 1 FROM mission_ci WHERE repository = ? AND run_id = ? AND attempt = ?",
                        (repo, runId, runAttempt)).fetchone():
            raise WrongStatus("这次构建已关联到一个目标")
        conn.execute("INSERT INTO mission_runs (mission_id, status, started_at) VALUES (?, 'active', ?)",
                     (mission_id, _now()))
        conn.execute("INSERT INTO mission_ci (mission_id, recipient, repository, head_sha, workflow_id, run_id,"
                     " attempt) VALUES (?, ?, ?, ?, ?, ?, ?)", (mission_id, actor.id, repo, headSha,
                                                                workflowId, runId, runAttempt))


def detail(drafts, actor, mission_id):
    """只向收件人返回可核验的结果。频道消息、团队背景和模型上下文都不写入。"""
    channels = drafts.channels
    with channels.registry._locked_state() as state, channels.history.database() as conn:
        watch = get(conn, mission_id)
        if not watch or watch["recipient"] != actor.id:
            return None
        try:
            _scope(drafts, conn, state, actor, mission_id)
        except (Missing, Refused, channel_threads.ThreadArchived):
            return None
        return {"repository": watch["repository"], "headSha": watch["head_sha"], "workflowId": watch["workflow_id"],
                "runId": watch["run_id"], "runAttempt": watch["attempt"], "runNumber": watch["run_number"],
                "recipientId": watch["recipient"], "conclusion": watch["conclusion"], "summary": watch["summary"],
                "receivedAt": watch["received"], "payloadSha256": watch["digest"]}


def receive(drafts, actor, mission_id, *, repository, head_sha, workflow_id, run_id, attempt,
            run_number, conclusion, digest):
    """签名由入口校验。核对绑定与目标状态、记录一次结果、移交人工收尾在同一事务。"""
    from src.workflow.members.mission_runs import WrongStatus, _now

    channels = drafts.channels
    with channels.registry._locked_state() as state, channels.history.database(write=True) as conn:
        row = _scope(drafts, conn, state, actor, mission_id)
        watch = get(conn, mission_id)
        if not watch or watch["recipient"] != actor.id:
            raise Missing("没有这个订阅")
        expected = tuple(watch[key] for key in ("repository", "head_sha", "workflow_id", "run_id", "attempt"))
        if expected != (repository.lower(), head_sha, workflow_id, run_id, attempt):
            return {"status": "ignored"}
        if watch["received"]:
            if (watch["conclusion"], watch["run_number"]) != (conclusion, run_number):
                raise WrongStatus("同一次构建已有不同结果")
            return {"status": "duplicate"}
        if row["current_status"] != "active":
            raise WrongStatus("目标当前不接受构建结果")
        result = CONCLUSIONS[conclusion]
        summary = f'{result} · {watch["repository"]} #{run_number} · 提交 {head_sha}'
        recorded = conn.execute(
            "UPDATE mission_ci SET run_number = ?, conclusion = ?, summary = ?, received = ?, digest = ?"
            " WHERE mission_id = ? AND received IS NULL", (run_number, conclusion, summary, _now(), digest, mission_id))
        if not recorded.rowcount:
            return {"status": "duplicate"}
        if not conn.execute("UPDATE mission_runs SET status = 'awaiting_close' WHERE mission_id = ? AND status = 'active'",
                            (mission_id,)).rowcount:
            raise WrongStatus("构建结果到达前目标已停止")
    if conclusion != "success":
        inbox_events.notify_member(channels.registry.root, actor.id)
    return {"status": "recorded", "conclusion": conclusion}
