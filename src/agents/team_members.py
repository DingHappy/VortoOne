"""agent 写代码的一次执行与提示词（原任务小组成员执行；任务小组已按 ADR-034 第 3 批删除）。

- ``member_prompt``：agent 的要求；返工轮附上上一轮交回的内容和返工意见。
- ``execute_development``：在一次性副本里改代码 → VortoOne 验证 → 落本地分支，见 ``team_delivery``。
- ``continued_branch``：私聊里接着上一件交回的分支改。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from typing import Any, Optional

logger = logging.getLogger(__name__)


def member_prompt(task: Any, *, assignment: str | None = None) -> str:
    """成员的要求。返工轮附上上一轮交回的内容和返工意见：成员每轮都是全新会话，记不得上一轮。
    真机 2026-11-04：返工时只给了最初的要求，研究员每轮从头重查、反复超时。"""
    expected = "；".join(task.collaboration.get("acceptance") or [])
    request = task.prompt if assignment is None else assignment
    base = f"{request}\n\n要交回：{expected}" if expected else request
    dispatch = task.collaboration.get('dispatch', {})
    if dispatch.get('materials'):
        import json
        base += '\n【本任务的只读交接材料】用 read_delivery 逐页读取，不能只看摘要就声称读完：\n' + json.dumps([
            {key: item.get(key) for key in ('task_id', 'round', 'part', 'characters', 'sha256')}
            for item in dispatch['materials']], ensure_ascii=False)
    number = int(task.collaboration.get("round") or 1)
    if number <= 1:
        return base
    if dispatch.get('personal_codex_owner'):
        from src.workflow.staff.initiators import is_personal_codex_retry
        if is_personal_codex_retry(task):
            return base
    messages = list(task.collaboration.get("messages") or [])
    last = lambda kinds, rounds: next((item for item in reversed(messages)           # noqa: E731
                                       if item.get("kind") in kinds and item.get("round") in rounds), None)
    previous = last(("submitted", "failed", "interrupted"), (number - 1,))
    saved = next((item for item in reversed(messages)
                  if item.get("kind") == "submitted"
                  and type(item.get("round")) is int and 0 < item["round"] < number
                  and str(item.get("body") or "").strip()), None)
    note = last(("followup",), (number,))
    parts = [base, f"\n\n这是第 {number} 轮（返工）。你记不得上一轮，下面是上一轮的情况。"]
    if previous and previous.get("kind") == "submitted" and str(previous.get("body") or "").strip():
        parts.append(f"【你上一轮交回的】\n{previous['body']}")
    else:
        parts.append("【上一轮没有交回内容】" + (f"：{previous.get('body')}" if previous and previous.get("body") else ""))
        if saved:
            parts.append(f"【最近可用的保存稿 · 第 {saved['round']} 轮】\n{saved['body']}")
    if saved and (saved.get("truncated") is True or "truncated" not in saved):
        parts.append("【保存稿完整性待核对】这是服务端保留的文本，可能被截断；缺失部分没有恢复，不要编造或声称已复原全文。")
    if note and str(note.get("body") or "").strip():
        parts.append(f"【这次要改的】\n{note['body']}")
    parts.append("以最近可用的保存稿为基础修改，不要从头重做；直接交回修订内容。"
                 "没有保存稿或正文有缺口时明确说明，不能假设还记得其他任务或旧会话的全文。")
    return "\n\n".join(parts)


def continued_branch(root: str, repo_root: str, member_id: str, viewer: Optional[str], current_task: str, *,
                     codex_session: str | None = None) -> str:
    """私聊里这个人上一件交回的分支，能接着改就返回它（还在、还没合进项目），否则空串。

    只看最近一件交回了分支的：它被删了（表示不要）或已经合进项目，就从项目最新的代码开始，不再往前找。"""
    from src.agents import team_delivery
    from src.workflow.staff.conversations import StaffConversations
    if not repo_root:
        return ""
    try:
        scope = {"codex_session": codex_session} if codex_session is not None else {}
        tasks = StaffConversations(root).read(member_id, limit=20, initiator=viewer, **scope)["tasks"]
    except (ValueError, OSError):
        return ""
    for task in tasks:                                   # 新的在前
        collaboration = task.get("collaboration") or {}
        if task.get("id") == current_task or (collaboration.get("dispatch") or {}).get("source") != "staff":
            continue
        branch = str((collaboration.get("delivery") or {}).get("branch") or "")
        if branch:
            return branch if team_delivery.continuable(repo_root, branch) else ""
    return ""


def _previous_branch(child: Any) -> str:
    delivery = child.collaboration.get("delivery") or {}
    return str(delivery.get("branch") or "")


async def execute_development(work, child, dispatch, engine, project, tainted, *, record_delivery,
                              check=None, run_external=None, run_tests=None, execution_ref=None, on_snapshot=None,
                              execute_backend=None, continue_from: str = "", lead: str = "",
                              codex_session=None, checkpoint: str = "", on_quota=None, verify=None,
                              topic_base: str = "", topic_head: str = "", context_scope: str | None = None,
                              context_reuse=None):
    """Shared isolated-copy execution; no coordinator or second task is required.

    continue_from：私聊里接着上一件交回的分支改（第一轮才用；返工轮用本任务自己的上一轮分支）。
    lead：放在要求前面的开头（之前的对话）。
    checkpoint：上一位额度用完时做到一半的改动（diff），先放到新副本上再接着改（ADR-038 第 5 步）。
    on_quota：引擎额度用完时，副本清掉之前拿到副本里已有的改动（diff），由调用方存成检查点。
    verify：要不要跑项目测试。默认个人 Codex 不跑（私聊里由主人自己检查）；频道话题里一律跑，交付卡和测试结论靠它。"""
    from src.agents import team_delivery, team_engines
    from src.utils.async_ops import await_thread

    number = child.collaboration['round']
    repo_root = str(project.get("repo_root") or "")
    if not repo_root:
        return work.finish(child.id, number, "", error="小组没有登记项目，开发成员无处可改", tainted=tainted)
    runner = run_external or team_engines.run_external
    personal = engine == "codex"
    # Channel expectation is not a permission. Other engines retain their own contracts.
    expected = dispatch.get("channel_expectation") if personal and topic_base else None
    consult = expected == "answer"
    references = bool(personal and topic_base and not consult and dispatch.get("channel_mention_by")
                      and not dispatch.get("channel_mention_agent") and not dispatch.get("mission"))
    if consult and (not personal or not topic_base or not execute_backend or on_quota or checkpoint):
        raise ValueError("无法确认频道只读咨询的执行环境")
    # A channel quota retry is another attempt at the same request. Its checkpoint
    # already includes the inherited topic patch, so never apply both on top of main.
    retry_topic = bool(personal and topic_base and topic_head and continue_from and number > 1
                       and dispatch.get("channel_mention_by") and not _previous_branch(child))
    cumulative = retry_topic and bool(checkpoint.strip())
    base = _previous_branch(child) or (continue_from if number == 1 or (retry_topic and not cumulative) else "")
    continuing = retry_topic or bool(continue_from and number == 1 and base == continue_from)
    copy_options = {"codex_session": codex_session} if codex_session is not None else {}
    if topic_base:
        if _previous_branch(child):
            topic_head = child.collaboration["delivery"].get("head") or ""
        copy_options.update(topic_base=topic_base, topic_head=topic_head)
    pinned_copy = codex_session is not None or bool(topic_base)
    delivery = {}

    def save_delivery():
        if continuing and delivery.get("branch"):
            delivery["continues"] = continue_from
        record_delivery(delivery)

    try:
        if check is not None:
            check()
        async with team_delivery.worktree_copy(repo_root, child.id, number, base, personal=personal,
                                               **copy_options) as path:
            prompt = lead
            if pinned_copy:
                from src.agents.worktree import personal_git
                pinned = (await await_thread(personal_git, path, "rev-parse", "--verify", "HEAD")).stdout.strip()
                if topic_base and pinned != topic_base:
                    raise ValueError("话题项目副本与本轮主线起点不符")
                prompt += f"本轮项目副本基于提交 {pinned[:12]}，以副本中的实际文件为准。\n"
            if continuing:
                action = "在它的基础上接着改"
                if expected in {"answer", "open"}:
                    action = "这是话题背景，不代表要求继续改动"
                prompt += f"【副本里已经放上你上一件交回的改动（分支 {continue_from}），{action}】\n"
            inherited = None
            if cumulative:
                if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", topic_head):
                    raise ValueError("无法核对上一轮交付的提交")
                previous = await await_thread(personal_git, path, "diff", "--binary", "--no-ext-diff",
                                              "--no-textconv", f"{topic_head}^", topic_head, "--")
                inherited = hashlib.sha256(previous.stdout.encode()).digest()
            elif personal and topic_base and continuing and not consult:
                # The previous patch is applied on the current mainline. Compare that
                # exact starting point before replaying any new, in-flight checkpoint.
                from src.agents.worktree import collect_diff
                inherited = hashlib.sha256((await await_thread(collect_diff, path, personal=True)).encode()).digest()
            if checkpoint.strip():
                from src.agents.worktree import _apply_diff
                applied, why = await await_thread(_apply_diff, path, checkpoint, personal=personal)
                if applied:
                    prompt += "【副本里已经放上这件事之前做到一半的改动（上一位的额度用完了），在它的基础上接着做，不要从头重写】\n"
                elif cumulative:
                    raise ValueError("无法在当前主线上恢复上次交付和未完成的改动，请核对后再试")
                else:
                    logger.info("检查点没能放到新副本上，从头做：%s", str(why)[:200])
            assignment = child.prompt
            if references:
                from src.agents.channel_references import INSTRUCTION
                prompt += INSTRUCTION
                if expected == "result" and codex_session is None:
                    from src.agents.channel_project_context import enrich_assignment
                    assignment = await await_thread(enrich_assignment, path, assignment,
                                                    scope=None if checkpoint.strip() else context_scope,
                                                    reuse=context_reuse)
            prompt += member_prompt(child, assignment=assignment)
            options = {'check': check} if check is not None else {}
            if execution_ref is not None:
                options.update(execution_ref=execution_ref, on_snapshot=on_snapshot)
            if execute_backend is not None:
                result = await execute_backend(prompt,
                    timeout=dispatch["timeout_seconds"], child_id=child.id, workdir=str(path), **options)
            else:
                result = await runner(engine, "developer", dispatch.get("model", ""), prompt,
                    timeout=dispatch["timeout_seconds"], child_id=child.id, workdir=str(path), **options)
            tainted = tainted or result.networked
            worker_note = str(result.text or "").strip()
            if references:
                from src.agents.channel_references import split_references
                worker_note, proposed = split_references(worker_note)
            if getattr(result, "rate_limited", False) and on_quota is not None:
                from src.agents.worktree import collect_diff
                try:
                    partial = await await_thread(collect_diff, path, personal=personal)
                except Exception:  # noqa: BLE001 —— 存不下半成品不挡后面的换席位
                    logger.warning("额度用完时没能取出副本里的改动", exc_info=True)
                    partial = ""
                await await_thread(on_quota, partial)
            if check is not None:
                check()
            if not result.error and not consult:
                diff, delivery = await await_thread(team_delivery.collect_round, repo_root, path, number=number,
                                                    run_tests=run_tests,
                                                    verify=(not personal) if verify is None else bool(verify),
                                                    personal=personal)
                if diff and pinned_copy and delivery.get("base") != pinned:
                    raise ValueError("执行期间项目副本基线发生变化，未生成交付分支")
                if inherited is not None and diff and hashlib.sha256(diff.encode()).digest() == inherited:
                    # Merely loading an old submission must not supersede it with an identical revision.
                    diff, delivery = "", {"round": number, "files": [], "error": team_delivery.NO_CHANGES}
                if diff and codex_session is not None and codex_session.delivered(diff):
                    diff, delivery = "", {"round": number, "files": []}
                if diff:
                    if check is not None:
                        check()
                    await await_thread(team_delivery.land_round, repo_root, diff, delivery, child_id=child.id,
                                       objective=child.prompt, personal=personal,
                                       private_copy=pinned_copy)
                    if references and delivery.get("head"):
                        from src.agents.channel_references import record_locations
                        await await_thread(record_locations, repo_root, delivery, proposed, len(diff),
                                           ledger=work.ledger, where=dispatch["channel"], project=project.get("name"),
                                           branch=continue_from if continuing else "", head=topic_head)
                    if codex_session is not None and delivery.get("branch"):
                        codex_session.remember_delivery(diff, delivery)
        if result.error:
            return work.finish(child.id, number, worker_note, tainted=tainted,
                               error=f"{team_engines.ENGINE_LABELS.get(engine, engine)}：{result.error}")
        # A useful answer or clarification in an open conversation needs no patch.
        # A promised change still requires real evidence, even if the agent says it is done.
        if consult or (expected == "open" and delivery.get("error") == team_delivery.NO_CHANGES):
            return work.finish(child.id, number, worker_note, tainted=tainted,
                               error="" if worker_note else "Codex 没有返回回答，请重试")
        save_delivery()
        receipt = team_delivery.describe(delivery, project.get("name", ""))
        if dispatch.get("source") == "staff" and not personal and delivery.get("branch"):
            full_result = f"{receipt}\n\n专员原始说明\n\n{worker_note}" if worker_note else receipt
            return work.finish(child.id, number, full_result, tainted=tainted, result_summary=receipt)
        text = (worker_note + "\n\n" + receipt).strip()
        return work.finish(child.id, number, text, error=delivery.get("error", ""), tainted=tainted)
    except team_engines.EngineUnavailable as error:
        return work.finish(child.id, number, "", error=str(error)[:300], tainted=tainted)
    except asyncio.CancelledError:
        branch = delivery.get("branch")
        error = ""
        if branch:
            # Git had already started publishing. The thread has finished and the local branch is real.
            save_delivery()
            error = f"任务已停止。停止生效前已生成本地分支 {branch}，可自行检查。"
        work.finish(child.id, number, "", error=error, cancelled=True, tainted=tainted)
        raise
    except Exception as error:  # noqa: BLE001
        return work.finish(child.id, number, "", error=f"{type(error).__name__}: {str(error)[:300]}", tainted=tainted)
