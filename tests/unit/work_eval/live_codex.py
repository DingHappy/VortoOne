"""Private subprocess for evals.work.codex. Not collected by pytest or offline replay."""
from __future__ import annotations

import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from unittest.mock import patch

from evals.work.codex import CASES, selection

SOURCE = "def total(price, quantity):\n    return price + quantity\n"
FIXED = SOURCE.replace("+", "*")
FIRST = "@alex 请修改 app.txt，保留原文，末尾追加一行 mobile=enabled，保留末尾换行。"
SECOND = "@alex 请在刚才交付的 app.txt 末尾再追加一行 tablet=enabled，保留已有内容和末尾换行。"
CONTEXT = "订单金额的计算有误。请仅把 total.py 的 total 函数中的加号改成乘号，保留其余内容。"
DISTRACTOR = "另一个话题，稍后再讨论移动端。"
REPLY = "@alex 请按我回复的消息修复代码并交付。"


class Rejected(Exception):
    """Only fixed diagnostic codes can be exposed in the report."""


def require(ok, reason):
    if not ok:
        raise Rejected(reason)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=10).stdout


def project(root):
    repo = root / "project"
    repo.mkdir()
    (root / ".gitconfig").write_text("[user]\n name = Tester\n email = tester@example.invalid\n")
    (repo / ".gitignore").write_text(".vortoone/\n")
    (repo / "app.txt").write_text("original\n")
    (repo / "total.py").write_text(SOURCE)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "fixture")
    config = root / "projects.json"
    config.write_text(json.dumps({"projects": [{"name": "Example", "repo_root": str(repo), "port": 8099}]}))
    os.environ["VORTOONE_RESIDENT_PROJECTS"] = str(config)
    return repo


def verify(repo, base, head, case, messages, review, facts):
    """Compare Git objects, including mode and exact bytes. Never run a generated program."""
    filename = "total.py" if case == "L02" else "app.txt"
    expected = FIXED if case == "L02" else "original\nmobile=enabled\n"
    if len(messages) == 2:
        expected += "tablet=enabled\n"
    require(re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", head), "invalid_commit")
    facts.update(commit=head, file=filename)
    require(git(repo, "show", "-s", "--format=%P", head).decode().strip() == base, "wrong_base")
    require(git(repo, "diff", "--name-only", "-z", base, head) == filename.encode() + b"\0"
            and git(repo, "ls-tree", head, "--", filename).startswith(b"100644 blob "), "unexpected_files")
    actual = git(repo, "cat-file", "blob", f"{head}:{filename}")
    facts.update(sha256=sha256(actual).hexdigest(), content_matches=actual == expected.encode())
    require(facts["content_matches"], "content_mismatch")
    items = review.get("items", [])
    locations = {item["messageId"]: item.get("evidence") for item in items}
    facts["matched_lines"] = [i for i, mid in enumerate(messages, 2)
                              if locations.get(mid) == {"file": filename, "line": i}]
    require(review.get("revision") == len(messages) and len(items) == len(messages)
            and len(facts["matched_lines"]) == len(messages) and not any(i.get("concern") for i in items),
            "evidence_mismatch")


def prompt_facts(case, prompt, write):
    facts = {"read_only": not write}
    if case == "L02":
        facts.update(quote_present=CONTEXT in prompt, distractor_present=DISTRACTOR in prompt)
    return facts


async def delivery(client, channel, root, thread, message, turn):
    from src.web.app_channel_tasks import delivery_work
    from src.workflow.tasks.tasks import TaskLedger

    ledger = TaskLedger(root)
    while True:
        await asyncio.sleep(0.25)
        if turn.get("failure"):
            raise Rejected(turn["failure"])
        for task in ledger.list(limit=50):
            dispatch = (task.collaboration or {}).get("dispatch", {})
            if dispatch.get("source") != "staff" or dispatch.get("channel", {}).get("message") != message:
                continue
            diagnostics = turn["diagnostics"]
            expected = dispatch.get("channel_expectation")
            diagnostics["expectation"] = expected if expected in ("answer", "open", "result") else "unknown"
            if task.status in {"done", "failed", "blocked", "cancelled", "interrupted"}:
                diagnostics["task_status"] = task.status
                diagnostics["has_commit"] = bool((task.collaboration.get("delivery") or {}).get("head"))
            require(task.status not in {"failed", "blocked", "cancelled", "interrupted"}, "task_failed")
            if task.status != "done":
                continue
            head = (task.collaboration.get("delivery") or {}).get("head")
            require(head, "no_delivery")
            rows = (await client.get(f"{channel}/messages", params={"threadId": thread})).json()["messages"]
            for row in rows:
                meta = row.get("meta") or {}
                if row["author"]["type"] == "agent" and meta.get("replyTo") == message and meta.get("specCard"):
                    card = meta["specCard"]["id"]
                    work = delivery_work(root, card)
                    if work and work["current"] and work["state"] == "in_review":
                        return work, card, head


async def scenario(case, repo, settings, result, timeout):
    from src.agents import external_workers as workers
    from src.agents.principal import OWNER, Principal
    from src.gateway.main_conversation import claim_main_chat
    from src.scheduling.staff_runner import set_staff_service
    from src.web import app_channel_agents, app_views
    from src.web.server import app
    from src.workflow.board.store import Board
    from src.workflow.staff.agent_lifecycle import create_personal_codex
    from src.workflow.tasks.tasks import TaskRunner
    import httpx

    root = str(repo.parent)
    claim_main_chat(root, "sid-eval-owner")
    set_staff_service(root, TaskRunner(root, None, max_concurrent=1),
                      on_update=lambda task: app_channel_agents.on_update(root, task))
    base = git(repo, "rev-parse", "main").decode().strip()
    result.update(base=base, turns=[], accepted=False)
    real = workers.run_personal_codex
    seen = set()

    async def observe(prompt, cwd, **kwargs):
        diagnostics = turn["diagnostics"]
        diagnostics.update(prompt_facts(case, prompt, kwargs.get("write")))
        # Refuse extra paid calls, private resumes or a checkout outside the synthetic repo.
        if (turn.get("started") or kwargs.get("resume_session_id") is not None
                or not kwargs.get("persist_session") or not kwargs.get("write")
                or not Path(cwd).resolve().is_relative_to(repo / ".vortoone" / "worktrees")
                or kwargs.get("model") != settings["model"] or kwargs.get("reasoning_effort") != settings["effort"]):
            turn["failure"] = "unexpected_invocation"
            raise Rejected("unexpected_invocation")
        turn["started"] = True
        kwargs["timeout"] = min(kwargs["timeout"], timeout)
        start = time.monotonic()
        run = await real(prompt, cwd, **kwargs)
        turn["seconds"] = round(time.monotonic() - start, 2)
        diagnostics["answered"] = bool(run.final_text)
        # Measure the disposable checkout before VortoOne collects and removes it.
        # Do not retain filenames, file contents or the reply.
        from src.agents.worktree import personal_git
        status = await asyncio.to_thread(personal_git, cwd, "status", "--porcelain", "-z", binary=True, check=False)
        diagnostics["checkout_changed"] = bool(status.stdout) if status.returncode == 0 else None
        turn["usage"] = {k: v for k, v in run.usage.items() if k in
                         ("input_tokens", "output_tokens", "cached_input_tokens") and type(v) is int}
        if run.rate_limited:
            turn["failure"] = "quota"
        elif not (run.started and run.ok and run.session_id and run.session_id not in seen and
                  run.resolved_model == settings["model"] and run.resolved_effort == settings["effort"]):
            turn["failure"] = "codex_execution"
        else:
            seen.add(run.session_id)
            turn["new_session"] = True
        return run

    headers = {"Authorization": "Bearer " + os.environ["VORTOONE_API_TOKEN"], "Origin": "http://testserver"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                                 headers=headers) as client:
        result["stage"] = "channel"
        org = (await client.get("/api/app/me")).json()["organizations"][0]["id"]
        api = f"/api/app/organizations/{org}"
        channel_id = (await client.post(f"{api}/channels", json={"name": "eval"})).json()["id"]
        channel = f"{api}/channels/{channel_id}"
        result["stage"] = "alex"
        actor = Principal(OWNER, app_views.owner_id(root), root)
        handle = create_personal_codex(root, actor, name="Alex", handle="alex", project="Example", **settings)
        agent = app_views.member_agent_id(root, handle)
        require((await client.post(f"{channel}/members", json={"agentId": agent})).status_code == 204, "membership")

        async def say(body, **extra):
            response = await client.post(f"{channel}/messages", json={"body": body, **extra})
            require(response.status_code == 200, "send")
            return response.json()["id"]

        messages = []
        prior = None
        with patch.object(workers, "run_personal_codex", observe):
            for number in range(1, 3 if case == "L03" else 2):
                turn = {"revision": number, "diagnostics": {}}
                result["turns"].append(turn)
                result["stage"] = "dispatch"
                if case == "L02":
                    reference = await say(CONTEXT)
                    await say(DISTRACTOR)
                    message = await say(REPLY, replyTo=reference)
                else:
                    message = await say(SECOND, threadId=messages[0]) if messages else await say(FIRST)
                messages.append(message)
                result["stage"] = "delivery"
                work, card, head = await delivery(client, channel, root, messages[0], message, turn)
                require(turn.get("new_session"), "no_real_session")
                if case == "L02":
                    require(turn["diagnostics"]["quote_present"] and not turn["diagnostics"]["distractor_present"],
                            "reply_context")
                result["stage"] = "review"
                issue = (await client.get(f"{api}/issues/by-number/{work['issueNumber']}")).json()
                dispatch = issue["channelDispatch"]
                require(issue["id"] == work["issueId"] and issue["assignee"] == {"type": "agent", "id": agent}
                        and dispatch["channelDeliveryId"] == card and dispatch["revision"] == number
                        and dispatch["canAccept"], "review_unavailable")
                review_url = f"{api}/issues/{issue['id']}/review"
                if prior:
                    require(review_url == prior[0], "split_work")
                    turn["stale_http"] = (await client.post(review_url, json=prior[1])).status_code
                    require(turn["stale_http"] == 409, "stale_accepted")
                prior = review_url, {"action": "accept", "revision": number, "taskId": dispatch["taskId"]}
                result["stage"] = "verify"
                verify(repo, base, head, case, messages, dispatch.get("requirementReview", {}), turn)
                require(git(repo, "rev-parse", "main").decode().strip() == base, "main_changed")
            result["stage"] = "accept"
            result["review_http"] = (await client.post(review_url, json=prior[1])).status_code
            result["accepted"] = Board(root).issue(issue["id"])["status"] == "done"
            require(result["review_http"] == 200 and result["accepted"], "accept_failed")
            result["main_unchanged"] = (git(repo, "rev-parse", "main").decode().strip() == base
                                        and not git(repo, "status", "--porcelain") and not git(repo, "remote"))
            require(result["main_unchanged"], "main_changed")
            require(len(seen) == len(messages) and not turn.get("failure"), "unexpected_invocation")


def main():
    mode, tmp, case, model, effort, seconds = sys.argv[1:]
    root = Path(tmp).resolve()
    if (mode not in ("--live", "--check") or case not in (*CASES, "check") or
            root != Path.home().resolve() or not root.name.startswith("work-codex-") or any(root.iterdir())):
        raise SystemExit(2)
    os.chdir(root)
    os.environ["VORTOONE_API_TOKEN"] = secrets.token_hex(24)
    result = {"stage": "preflight", "status": "error"}
    try:
        from src.agents import external_workers as workers
        state = workers.personal_codex_status()
        if state != "ready":
            result["reason"] = state
            return
        catalog = workers.personal_codex_models()
        settings = selection(catalog, workers.personal_codex_default(catalog), model, effort)
        if not settings:
            result["reason"] = "unsupported_model_or_effort"
            return
        result.update(settings)
        if mode == "--check":
            result["status"] = "ready"
            return
        result["stage"] = "project"
        repo = project(root)
        asyncio.run(asyncio.wait_for(scenario(case, repo, settings, result, int(seconds)), int(seconds)))
        for turn in result["turns"]:
            turn.pop("diagnostics")
        result.update(status="pass", stage="done")
    except Rejected as exc:
        reason = str(exc)
        result.update(status="error" if reason in {"quota", "codex_execution", "unexpected_invocation"} else "fail",
                      reason=reason)
    except asyncio.TimeoutError:
        result["reason"] = "timeout"
    except Exception as exc:
        # Keep only code locations from this repository. No exception text, paths, user data or raw output.
        import traceback
        code = Path(__file__).resolve().parents[3]
        result["reason"] = "unexpected_error"
        result["locations"] = [f"{Path(frame.filename).name}:{frame.lineno}"
                               for frame in traceback.extract_tb(exc.__traceback__)
                               if Path(frame.filename).is_absolute() and Path(frame.filename).is_relative_to(code)][-4:]
    finally:
        (root / "result.json").write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    main()
