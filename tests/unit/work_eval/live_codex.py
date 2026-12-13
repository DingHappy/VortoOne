"""Private subprocess for evals.work.codex. Not collected by pytest or offline replay."""
from __future__ import annotations

import ast
import asyncio
from collections import Counter
from contextlib import ExitStack, nullcontext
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

from evals.work.codex import (
    BACKGROUNDS, CASES, DEVELOPMENT, LIFECYCLE, MILESTONES, REPO, SESSION_EXPECTATIONS, STRATEGIES, TWO_TURNS, selection,
)

SOURCE = "def total(price, quantity):\n    return price + quantity\n"
FIXED = SOURCE.replace("+", "*")
FIRST = "@alex 请修改 app.txt，保留原文，末尾追加一行 mobile=enabled，保留末尾换行。"
SECOND = "@alex 请在刚才交付的 app.txt 末尾再追加一行 tablet=enabled，保留已有内容和末尾换行。"
CONTEXT = "订单金额的计算有误。请仅把 total.py 的 total 函数中的加号改成乘号，保留其余内容。"
DISTRACTOR = "另一个话题，稍后再讨论移动端。"
REPLY = "@alex 请按我回复的消息修复代码并交付。"


PRICING = """def subtotal(unit_price, *, units=1):
    return unit_price * units


def line_amount(unit_price, *, units=1):
    return unit_price * units
"""
CHECKOUT = """from pricing import line_amount as charge


def checkout(price, count):
    return charge(price, units=count)
"""
CLEANUP = ("@alex 请修改 pricing.py，清理两个重复的公开函数，删除项目中没有调用的那个。"
           "为保留的函数补一句用途文档字符串，保持签名和逻辑不变。只改这个文件，只做静态检查，不运行代码或测试。")


FLAGS = "ENABLED = True\nMOBILE_ENABLED = False\nTABLET_ENABLED = False\n"
MOBILE = FLAGS.replace("MOBILE_ENABLED = False", "MOBILE_ENABLED = True")
BOTH = MOBILE.replace("TABLET_ENABLED = False", "TABLET_ENABLED = True")
CALLER = """from flags import MOBILE_ENABLED, TABLET_ENABLED


def available():
    return MOBILE_ENABLED, TABLET_ENABLED
"""
ENABLE_MOBILE = "@alex 请修改 flags.py，仅将 MOBILE_ENABLED 从 False 改为 True，其余内容保持不变。"
ENABLE_TABLET = "@alex 请继续修改 flags.py，仅将 TABLET_ENABLED 从 False 改为 True，保留上一版改动和其余内容。"


class Rejected(Exception):
    """Only fixed diagnostic codes can be exposed in the report."""


def require(ok, reason):
    if not ok:
        raise Rejected(reason)


def git(repo, *args, env=None):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=10, env=env).stdout


def lifecycle_flags(completed):
    return "# Feature switches\n" + "".join(f"FEATURE_{n:02d} = {n <= completed}\n" for n in range(1, 21))


def project(root, case=None):
    repo = root / "project"
    repo.mkdir()
    (root / ".gitconfig").write_text("[user]\n name = Tester\n email = tester@example.invalid\n")
    (repo / ".gitignore").write_text(".vortoone/\n")
    if case == DEVELOPMENT:
        from tests.unit.work_eval.checkout_flow import FILES
        for name, source in FILES.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
    elif case == "L04":
        (repo / "pricing.py").write_text(PRICING)
        (repo / "checkout.py").write_text(CHECKOUT)
    elif case == "L05":
        (repo / "flags.py").write_text(FLAGS)
        (repo / "checkout.py").write_text(CALLER)
    elif case == LIFECYCLE:
        (repo / "flags.py").write_text(lifecycle_flags(0))
        (repo / "checkout.py").write_text("from flags import FEATURE_01, FEATURE_20\n\n\n"
                                         "def available():\n    return FEATURE_01, FEATURE_20\n")
    else:
        (repo / "app.txt").write_text("original\n")
        (repo / "total.py").write_text(SOURCE)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    # Stabilize the pinned base (and its prompt prefix) without overriding dates on deliveries.
    stamp = "2026-01-01T00:00:00+0000"
    git(repo, "commit", "-qm", "fixture", env=dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp))
    config = root / "projects.json"
    config.write_text(json.dumps({"projects": [{"name": "Example", "repo_root": str(repo), "port": 8099}]}))
    os.environ["VORTOONE_RESIDENT_PROJECTS"] = str(config)
    return repo


def called_symbol(caller):
    """Only parse the fixed two-file fixture, not arbitrary project imports."""
    tree = ast.parse(caller)
    calls = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    [name] = [alias.name for node in tree.body if isinstance(node, ast.ImportFrom) and node.module == "pricing"
              for alias in node.names if (alias.asname or alias.name) in calls]
    return name


def check_cleanup(repo, base, actual, facts):
    """Derive the function from the original caller. No generated module is imported or executed."""
    name = called_symbol(git(repo, "cat-file", "blob", f"{base}:checkout.py").decode())
    source = ast.parse(git(repo, "cat-file", "blob", f"{base}:pricing.py").decode())
    [original] = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == name]
    facts["content_matches"] = False
    require(len(actual) <= 16_384, "unexpected_size")
    try:
        tree = ast.parse(actual.decode("utf-8"))
    except (ValueError, SyntaxError, RecursionError):
        raise Rejected("invalid_source") from None
    kept = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name]
    facts["required_function_kept"] = len(kept) == 1
    require(facts["required_function_kept"], "missing_public_function")
    require(len(tree.body) == 1, "unexpected_definition")
    function = kept[0]
    require((ast.get_docstring(function) or "").strip(), "missing_docstring")
    doc = function.body.pop(0)
    facts["content_matches"] = ast.dump(function) == ast.dump(original)
    require(facts["content_matches"], "function_changed")
    return range(doc.lineno, doc.end_lineno + 1)


def checkout_evidence(repo, base, head, revision, facts):
    """Compare the full cumulative patch with a fixed checkout fixture. Never import its code."""
    from tests.unit.work_eval.checkout_flow import FILES, TARGETS, check
    paths = set(TARGETS[:revision])
    changed = git(repo, "diff", "--no-renames", "--name-only", "-z", base, head).split(b"\0")
    require(set(changed) == {b"", *(path.encode() for path in paths)}, "unexpected_files")
    files = FILES.copy()
    for name in sorted(paths):
        require(git(repo, "ls-tree", head, "--", name).startswith(b"100644 blob "), "unexpected_files")
        require(int(git(repo, "cat-file", "-s", f"{head}:{name}")) <= 16_384, "unexpected_size")
        files[name] = git(repo, "cat-file", "blob", f"{head}:{name}").decode("utf-8")
    facts.update(file=TARGETS[revision - 1], content_matches=False,
                 sha256=sha256(json.dumps(files, sort_keys=True).encode()).hexdigest())
    try:
        targets = check(files, revision)
    except (ValueError, SyntaxError, RecursionError):
        raise Rejected("content_mismatch") from None
    facts["content_matches"] = True
    return targets


def verify(repo, base, head, case, messages, review, facts):
    """Compare Git objects, including mode and exact bytes. Never run a generated program."""
    filename = {"L02": "total.py", "L04": "pricing.py"}.get(case, "app.txt")
    expected = FIXED if case == "L02" else "original\nmobile=enabled\n"
    if len(messages) == 2:
        expected += "tablet=enabled\n"
    if case == "L05":
        filename, expected = "flags.py", (MOBILE if len(messages) == 1 else BOTH)
    if case == LIFECYCLE:
        filename, expected = "flags.py", lifecycle_flags(len(messages))
    require(re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", head), "invalid_commit")
    facts.update(commit=head, file=filename)
    require(git(repo, "show", "-s", "--format=%P", head).decode().strip() == base, "wrong_base")
    if case == DEVELOPMENT:
        targets = checkout_evidence(repo, base, head, len(messages), facts)
    else:
        require(git(repo, "diff", "--name-only", "-z", base, head) == filename.encode() + b"\0"
                and git(repo, "ls-tree", head, "--", filename).startswith(b"100644 blob "), "unexpected_files")
        actual = git(repo, "cat-file", "blob", f"{head}:{filename}")
        facts["sha256"] = sha256(actual).hexdigest()
        if case == "L04":
            targets = [(filename, check_cleanup(repo, base, actual, facts))]
        else:
            facts["content_matches"] = actual == expected.encode()
            require(facts["content_matches"], "content_mismatch")
            targets = [(filename, [line]) for line in range(2, 2 + len(messages))]
    items = review.get("items", [])
    locations = {item["messageId"]: item.get("evidence") for item in items}
    facts["matched_lines"] = [line for mid, (name, lines) in zip(messages, targets) for line in lines
                              if locations.get(mid) == {"file": name, "line": line}]
    require(review.get("revision") == len(messages) and len(items) == len(messages)
            and len(facts["matched_lines"]) == len(messages) and not any(i.get("concern") for i in items),
            "evidence_mismatch")


def context_metrics(case, prompt, system):
    """Text passed to the adapter. The CLI may add more context of its own."""
    metrics = {"prompt_utf8_bytes": len(prompt.encode()), "system_utf8_bytes": len(system.encode())}
    if case == "L04":
        name = called_symbol(CHECKOUT)
        metrics.update(caller_path_count=prompt.count("checkout.py"),
                       imported_symbol_count=len(re.findall(r"\b" + re.escape(name) + r"\b", prompt)))
    return metrics


def cache_counts():
    from src.agents import channel_project_context

    read = getattr(channel_project_context, "cache_info", None)
    if not callable(read):
        return None
    info = read()
    values = getattr(info, "hits", None), getattr(info, "misses", None)
    return values if all(type(value) is int and value >= 0 for value in values) else None


def project_metrics(case, revision, prompt, before, after):
    """Measure only the actual adapter input. Never persist the snapshot or make it a grading key."""
    from src.agents import channel_project_context

    targets = {"L01": ("app.txt", "original\n"), "L02": ("total.py", SOURCE),
               "L03": ("app.txt", "original\n" if revision == 1 else "original\nmobile=enabled\n"),
               "L04": ("pricing.py", PRICING), "L05": ("flags.py", FLAGS if revision == 1 else MOBILE)}
    if case == LIFECYCLE:
        targets[case] = ("flags.py", lifecycle_flags(revision - 1))
    if case == DEVELOPMENT:
        from tests.unit.work_eval.checkout_flow import TARGETS, expected as reference
        path = TARGETS[revision - 1]
        targets[case] = (path, reference(revision - 1)[path])
    filename, expected = targets[case]
    facts = {"project_utf8_bytes": 0, "target_snapshot_count": 0, "current_snapshot_count": 0,
             "cache_hits": None, "cache_misses": None}
    if before is not None and after is not None and all(x >= y for x, y in zip(after, before)):
        facts.update(cache_hits=after[0] - before[0], cache_misses=after[1] - before[1])
    if case in ("L05", LIFECYCLE):
        facts["caller_path_count"] = 0
    if case == DEVELOPMENT:
        facts.update(reference_full=0, reference_excerpts=0, reference_reused=0)
    guides = [getattr(channel_project_context, k, "") for k in ("_GUIDE", "_MULTI_GUIDE", "_REUSE_GUIDE")]
    for match in re.finditer(r"<vortocode_untrusted_memory>\n([^\n]+)\n</vortocode_untrusted_memory>\n", prompt):
        try:
            item = json.loads(match[1])
        except ValueError:
            continue
        if not isinstance(item, dict) or item.get("path") != filename:
            continue
        start = match.start()
        start -= max((len(g) for g in guides if g and prompt[:start].endswith(g)), default=0)
        if case == DEVELOPMENT:
            from tests.unit.work_eval.checkout_reads import reference_facts
            refs = item.get("references")
            if isinstance(refs, list):
                for key, count in reference_facts(refs).items():
                    facts[key] += count
                # Only the fixture test has an identical full reference across revisions.
                # Reject mixed payloads and numeric 1 (which compares equal to True).
                facts["reference_reused"] += sum(
                    isinstance(ref, dict) and ref.get("unchanged") is True
                    and ref == {"path": "test_checkout.py", "unchanged": True} for ref in refs
                )
        facts["project_utf8_bytes"] += len(prompt[start:match.end()].encode())
        if isinstance(item.get("fullText"), str):
            facts["target_snapshot_count"] += 1
            facts["current_snapshot_count"] += int(item["fullText"] == expected)
        if case in ("L05", LIFECYCLE):
            facts["caller_path_count"] += sum(isinstance(row, list) and len(row) > 0 and row[0] == "checkout.py"
                                              for row in item.get("imports", []))
    return facts


_TOKEN_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens")
_ROLLOUT_KEYS = (*_TOKEN_KEYS, "reasoning_output_tokens", "total_tokens")


def execution_metrics(run):
    tokens = {}
    for key in _TOKEN_KEYS:
        value = run.usage.get(key)
        tokens[key] = value if type(value) is int and value >= 0 else None
    total, cached = tokens["input_tokens"], tokens["cached_input_tokens"]
    tokens["uncached_input_tokens"] = (total - cached if total is not None and cached is not None
                                       and cached <= total else None)
    kinds = ("command", "file", "tool", "message", "error")
    counts = Counter(event.kind for event in run.events)
    events = {key: counts[key] if run.events else None for key in kinds}
    # Personal Codex strips command text and paths before observers. A reading activity
    # can also be a directory listing, so it does not establish a repeat read.
    activities = [getattr(event, "activity", None) for event in run.events if event.kind == "command"]
    for label in ("reading", "searching"):
        events[label] = (sum(activity[0] == label for activity in activities)
                         if run.events and all(activities) else None)
    events["repeat_target_reads"] = None
    return {"usage": tokens, "events": events}


def record_metrics(turn, run):
    """Do not attribute raw resume totals to this turn, even if identity checks fail later."""
    turn.update(execution_metrics(run))
    if turn["resume_requested"]:
        turn["cli_usage"] = turn["usage"]
        turn["usage"] = dict.fromkeys(turn["cli_usage"])
        turn["usage_basis"] = "resume_unverified"
    else:
        turn["usage_basis"] = "cli_fresh"


def _trace_bytes(root, runtime, session):
    """Read only the official writer's single file under this isolated child HOME."""
    from src.agents.codex_work_runtime import _rollout
    from src.agents.external_workers import _SESSION_ID

    root, runtime = Path(root), Path(runtime)
    prefix = root / ".vortoone" / "staff" / "channel-codex"
    if (not root.name.startswith("work-codex-") or root != Path.home().resolve() or runtime.parent.parent != prefix
            or not re.fullmatch("work-[0-9a-f]{64}", runtime.parent.name)
            or not _SESSION_ID.fullmatch(runtime.name) or not _SESSION_ID.fullmatch(session)):
        raise ValueError
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as stack:
        def directory(name, parent=None):
            handle = os.open(name, flags | os.O_DIRECTORY, dir_fd=parent)
            stack.callback(os.close, handle)
            return handle

        handle = directory(root)
        for part in runtime.relative_to(root).parts:
            handle = directory(part, handle)
        # Same owner, link, uniqueness, size and session checks used by production.
        stamp = _rollout(runtime, session)
        path = Path(stamp[0]).relative_to(runtime)
        if stamp[4] > 16 * 1024 * 1024:
            raise ValueError
        for part in path.parent.parts:
            handle = directory(part, handle)
        stream = stack.enter_context(os.fdopen(os.open(path.name, flags | os.O_NONBLOCK, dir_fd=handle), "rb"))

        def current():
            info = os.fstat(stream.fileno())
            return (info.st_nlink == 1 and stamp[1:] == (info.st_dev, info.st_ino, info.st_uid, info.st_size,
                                                        info.st_mtime_ns, info.st_ctime_ns))
        if not current():
            raise ValueError
        data = stream.read(stamp[4] + 1)
        if len(data) != stamp[4] or not current():
            raise ValueError
        return data


def _token_events(raw, cwd, session):
    """No event text, identifier, path or arbitrary keys are exported."""
    totals, latest, contexts = [], [], []
    boundaries, window = [], None

    def numbers(value):
        return [v if type(v) is int and 0 <= v < 2**63 else None
                for v in (value.get(key) for key in _ROLLOUT_KEYS)] if isinstance(value, dict) else [None] * len(_ROLLOUT_KEYS)

    for line in raw.splitlines():
        if not any(key in line for key in (b'"token_count"', b'"turn_context"', b'"session_meta"', b'"compacted"')):
            continue
        event = json.loads(line)
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        if event.get("type") == "compacted":
            boundaries.append(len(totals))
        if event.get("type") == "session_meta" and payload.get("id") != session:
            raise ValueError
        if event.get("type") == "turn_context" and isinstance(payload.get("cwd"), str):
            contexts.append(payload["cwd"] == str(cwd))
        if event.get("type") == "event_msg" and payload.get("type") == "token_count":
            info = payload.get("info")
            if isinstance(info, dict):
                total = numbers(info.get("total_token_usage"))
                if not totals or total[:3] != totals[-1][:3]:
                    value = info.get("model_context_window")
                    window = value if type(value) is int and 0 < value < 2**63 else None
                totals.append(total)
                latest.append(numbers(info.get("last_token_usage")))
    return {"total_token_usage": totals, "last_token_usage": latest,
            "compaction_offsets": boundaries, "context_window": window,
            "turn_cwd_matches": all(contexts) if contexts else None}


def _delta(previous, observations, cli):
    """A larger total alone is insufficient. Check every distinct step against its last usage."""
    current = previous
    for total, last in zip(observations["total_token_usage"], observations["last_token_usage"]):
        if total[:3] == current:
            continue  # repeated quota snapshots
        if (None in total[:3] or None in last[:3] or last[1] > last[0]
                or [a + b for a, b in zip(current, last)] != total[:3]):
            return None
        current = total[:3]
        size = last[0]
    if current == previous or current != cli:
        return None
    return [value - old for value, old in zip(current, previous)], size


def account_usage(turn, root, runtime, session, cwd, proof, reads=None):
    """A per-case prefix digest stays in memory only. An unverifiable resume has no billable estimate."""
    resumed = turn["resumed_session"]
    reported = turn["cli_usage"] if resumed else turn["usage"]
    cli = [reported[key] for key in _TOKEN_KEYS]
    if not runtime:
        return None
    try:
        data = _trace_bytes(root, runtime, session)
        appended = data
        if resumed:
            same = bool(proof and proof[0] == runtime and sha256(data[:proof[1]]).digest() == proof[2])
            turn["prior_prefix_matches"] = same
            if not same:
                return None
            appended = data[proof[1]:]
        observed = _token_events(appended, cwd, session)
        window, boundaries = observed.pop("context_window"), observed.pop("compaction_offsets")
        turn.update(observed)
        # A native marker can exist even if a CLI reports no valid token delta.
        # Keep its position separate from the verified cost of that delivery.
        if boundaries or "compact_limit" in turn:
            turn["compaction_offsets"] = boundaries
        checked = _delta(proof[3] if resumed else [0, 0, 0], observed, cli)
        if not checked:
            return None
        delta, size = checked
        if turn["turn_cwd_matches"] is True:
            turn.update(last_request_input_tokens=size, context_window=window, compactions=len(boundaries))
        if resumed:
            turn["usage"] = dict(zip(_TOKEN_KEYS, delta), uncached_input_tokens=delta[0] - delta[1])
            turn["usage_basis"] = "verified_cumulative_delta"
        if reads is not None and turn["turn_cwd_matches"] is True:
            try:
                turn["reference_reads"] = reads.observe(appended, turn["events"]["command"])
            except (TypeError, ValueError, AttributeError):
                turn["reference_reads"] = None  # A tool format change must not break the usage proof.
            if "session_only" in turn.get("context", {}):
                from tests.unit.work_eval.cache_probe import usage_boundaries
                try:
                    turn["boundaries"] = usage_boundaries(appended)
                except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
                    turn["boundaries"] = None
        return runtime, len(data), sha256(data).digest(), cli
    except (ImportError, OSError, RuntimeError, TypeError, ValueError, AttributeError):
        pass  # Optional telemetry never changes delivery or causes another paid turn.
    return None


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


class SessionTrace:
    """Only the immediate predecessor in this case may be resumed. Never export IDs."""
    def __init__(self, case, rounds=0, rotate_after=0):
        if case == DEVELOPMENT:
            require(rounds == 6 and rotate_after in (0, 3), "invalid_schedule")
        elif case == LIFECYCLE:
            require(rounds in MILESTONES and rotate_after in (0, *MILESTONES[:-1]) and rotate_after < rounds,
                    "invalid_schedule")
        else:
            require(not rounds and not rotate_after, "invalid_schedule")
        self.rounds = rounds or (2 if case in TWO_TURNS else 1)
        self.rotate_after = rotate_after
        self.last = None
        self.seen = set()
        self.completed = 0
        self.pending = False

    def begin(self, turn, resume):
        number = turn["revision"]
        if (turn.get("failure") or turn.get("started") or self.pending
                or number != self.completed + 1 or number > self.rounds
                or (resume is not None and (resume != self.last or self.completed == self.rotate_after))):
            turn["failure"] = "unexpected_invocation"
            raise Rejected(turn["failure"])
        self.pending = True
        turn.update(started=True, resume_requested=resume is not None, new_session=None, resumed_session=None)

    def finish(self, turn, returned):
        from src.agents.external_workers import _SESSION_ID

        if (not self.pending or not isinstance(returned, str) or not _SESSION_ID.fullmatch(returned)
                or (returned != self.last if turn["resume_requested"] else returned in self.seen)):
            turn["failure"] = "session_mismatch"
            raise Rejected(turn["failure"])
        resumed = returned == self.last
        turn.update(new_session=not resumed, resumed_session=resumed)
        self.seen.add(returned)
        self.last = returned
        self.completed += 1
        self.pending = False

    def verify(self, turns, expected):
        require(len(turns) == self.completed == self.rounds and not self.pending
                and all(not turn.get("failure") for turn in turns), "unexpected_invocation")
        if expected != "auto":
            for index, turn in enumerate(turns[1:], 1):
                require(turn["resumed_session"] == (expected == "resume" and index != self.rotate_after),
                        "session_mode_mismatch")


def reference_control(background, strategy, sessions):
    """L07 only. Discard reuse eligibility without changing the authorized session."""
    if background == "off":
        from src.agents import channel_project_context
        return patch.object(channel_project_context, "project_context", return_value="")
    from src.workflow.staff.codex_work_continuity import WorkContinuity
    if background == "full":
        return patch.object(WorkContinuity, "reusable_references", return_value=())
    if strategy != "compact":
        return nullcontext()
    original = WorkContinuity.reusable_references

    def eligible(chain):
        # The test will force native compaction after the prompt is assembled.
        # Only the fourth request is known in advance. Production handles the next one.
        return () if sessions.completed == 3 else original(chain)

    return patch.object(WorkContinuity, "reusable_references", eligible)


def compact_once(workers, turn, previous, runtime, thread):
    """Limit only the fourth development turn, inside the isolated evaluation process."""
    original = workers._run_worker_process
    size = previous.get("last_request_input_tokens")

    async def run(worker, argv, env, *args, **kwargs):
        if (not thread or kwargs.get("durable_codex_session") != thread or argv[-3:] != ["resume", thread, "-"]
                or env.get("HOME") != str(runtime) or env.get("CODEX_HOME") != str(runtime)
                or "compact_limit" in turn or type(size) is not int or size < 18_000):
            turn["failure"] = "invalid_compact_boundary"
            raise Rejected(turn["failure"])
        limit = size * 95 // 100
        turn["compact_limit"] = limit
        flags = ["-c", f"model_auto_compact_token_limit={limit}", "-c", 'model_auto_compact_token_limit_scope="total"']
        return await original(worker, [*argv[:-3], *flags, *argv[-3:]], env, *args, **kwargs)

    return patch.object(workers, "_run_worker_process", run)


async def scenario(case, repo, settings, result, timeout, expect_session="auto", rounds=0, rotate_after=0,
                   strategy=None, background="auto"):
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
    reads = study = None
    if case == DEVELOPMENT:
        from tests.unit.work_eval.checkout_reads import CheckoutReads
        reads = CheckoutReads()
        require(background in BACKGROUNDS, "invalid_schedule")
        result["background"] = background
        if background.startswith("cache-"):
            from tests.unit.work_eval.cache_probe import CacheProbe
            study = CacheProbe(root, background)
            background = "auto" if background == "cache-auto" else "full"
        require(strategy in STRATEGIES and not rounds and not rotate_after and expect_session == "resume",
                "invalid_schedule")
        rounds, rotate_after = 6, 3 if strategy == "rotate" else 0
        result["strategy"] = strategy
    else:
        require(strategy is None and background == "auto", "invalid_schedule")
    sessions = SessionTrace(case, rounds, rotate_after)
    result["expect_session"] = expect_session if sessions.rounds > 1 else "fresh"
    if case in (LIFECYCLE, DEVELOPMENT):
        result.update(rounds=rounds, rotate_after=rotate_after or None, rotation_applied=False)

    usage_proof = None

    async def observe(prompt, cwd, **kwargs):
        nonlocal usage_proof
        diagnostics = turn["diagnostics"]
        diagnostics.update(prompt_facts(case, prompt, kwargs.get("write")))
        # Refuse extra paid calls, private resumes or a checkout outside the synthetic repo.
        if (not kwargs.get("persist_session") or not kwargs.get("write")
                or not Path(cwd).resolve().is_relative_to(repo / ".vortoone" / "worktrees")
                or kwargs.get("model") != settings["model"] or kwargs.get("reasoning_effort") != settings["effort"]):
            turn["failure"] = "unexpected_invocation"
            raise Rejected("unexpected_invocation")
        if case in (LIFECYCLE, DEVELOPMENT):
            profile = kwargs.get("work_profile")
            runtime = getattr(profile, "runtime", None)
            if (not kwargs.get("channel_stages") or not runtime
                    or runtime.resolve().parent.parent != repo.parent / ".vortoone" / "staff" / "channel-codex"
                    or profile.thread != kwargs.get("resume_session_id")
                    or (rotate_after and sessions.completed == rotate_after and not result["rotation_applied"])):
                turn["failure"] = "unexpected_invocation"
                raise Rejected(turn["failure"])
        sessions.begin(turn, kwargs.get("resume_session_id"))
        if (case in (LIFECYCLE, DEVELOPMENT) and expect_session == "resume"
                and sessions.completed not in (0, rotate_after) and not turn["resume_requested"]):
            turn["failure"] = "session_mode_mismatch"
            raise Rejected(turn["failure"])
        parts = {}
        if study:
            prompt, parts = study.prepare(prompt, kwargs.get("system", ""), cwd, result["turns"], strategy)
        context = context_metrics(case, prompt, kwargs.get("system", ""))
        context.update(parts)
        context["vortoone_utf8_bytes"] = context["prompt_utf8_bytes"] + context["system_utf8_bytes"]
        context.update(project_metrics(case, turn["revision"], prompt, before, cache_counts()))
        turn["context"] = context
        kwargs["timeout"] = min(kwargs["timeout"], timeout)
        start = time.monotonic()
        with ExitStack() as intervention:
            if strategy == "compact" and turn["revision"] == 4:
                intervention.enter_context(compact_once(workers, turn, result["turns"][2], runtime, sessions.last))
            run = await real(prompt, cwd, **kwargs)
        turn["seconds"] = round(time.monotonic() - start, 2)
        record_metrics(turn, run)
        diagnostics["answered"] = bool(run.final_text)
        # Measure the disposable checkout before VortoOne collects and removes it.
        # Do not retain filenames, file contents or the reply.
        from src.agents.worktree import personal_git
        status = await asyncio.to_thread(personal_git, cwd, "status", "--porcelain", "-z", binary=True, check=False)
        diagnostics["checkout_changed"] = bool(status.stdout) if status.returncode == 0 else None
        if run.rate_limited:
            turn["failure"] = "quota"
        elif not (run.started and run.ok and
                  run.resolved_model == settings["model"] and run.resolved_effort == settings["effort"]):
            turn["failure"] = "codex_execution"
        else:
            sessions.finish(turn, run.session_id)
            runtime = getattr(kwargs.get("work_profile"), "runtime", None)
            usage_proof = await asyncio.to_thread(account_usage, turn, root, runtime, run.session_id, cwd,
                                                  usage_proof, reads)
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
        with patch.object(workers, "run_personal_codex", observe), ExitStack() as experiment:
            if case == DEVELOPMENT:
                experiment.enter_context(reference_control(background, strategy, sessions))
            if rotate_after:
                # The control may discard one eligible link. Never supply a thread or force a resume.
                from src.workflow.staff.codex_work_continuity import WorkContinuity
                prior_link = WorkContinuity._prior

                def rotate(chain, cwd):
                    link = prior_link(chain, cwd)
                    if sessions.completed == rotate_after and link and link[0]["thread"] == sessions.last:
                        result["rotation_applied"] = True
                        return None
                    return link

                experiment.enter_context(patch.object(WorkContinuity, "_prior", rotate))
            for number in range(1, sessions.rounds + 1):
                before = cache_counts()
                turn = {"revision": number, "diagnostics": {}}
                result["turns"].append(turn)
                result["stage"] = "dispatch"
                if case == "L02":
                    reference = await say(CONTEXT)
                    await say(DISTRACTOR)
                    message = await say(REPLY, replyTo=reference)
                elif case == "L04":
                    message = await say(CLEANUP)
                elif case == DEVELOPMENT:
                    from tests.unit.work_eval.checkout_flow import REQUESTS
                    body = REQUESTS[number - 1]
                    message = await say(body, threadId=messages[0]) if messages else await say(body)
                elif case == LIFECYCLE:
                    body = f"@alex 请修改 flags.py，仅将 FEATURE_{number:02d} 从 False 改为 True，其余内容保持不变。"
                    message = await say(body, threadId=messages[0]) if messages else await say(body)
                elif case == "L05":
                    message = await say(ENABLE_TABLET, threadId=messages[0]) if messages else await say(ENABLE_MOBILE)
                else:
                    message = await say(SECOND, threadId=messages[0]) if messages else await say(FIRST)
                messages.append(message)
                result["stage"] = "delivery"
                work, card, head = await delivery(client, channel, root, messages[0], message, turn)
                require(turn.get("new_session") or turn.get("resumed_session"), "no_real_session")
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
                if case in (LIFECYCLE, DEVELOPMENT):
                    turn["verified"] = True
                    turn.pop("diagnostics")
                    checkpoint = repo.parent / "progress.tmp"
                    checkpoint.write_text(json.dumps(result), encoding="utf-8")
                    checkpoint.replace(repo.parent / "progress.json")
            result["stage"] = "accept"
            result["review_http"] = (await client.post(review_url, json=prior[1])).status_code
            result["accepted"] = Board(root).issue(issue["id"])["status"] == "done"
            require(result["review_http"] == 200 and result["accepted"], "accept_failed")
            result["main_unchanged"] = (git(repo, "rev-parse", "main").decode().strip() == base
                                        and not git(repo, "status", "--porcelain") and not git(repo, "remote"))
            require(result["main_unchanged"], "main_changed")
            result["stage"] = "sessions"
            sessions.verify(result["turns"], expect_session)
            if case == DEVELOPMENT:
                result["strategy_verified"] = all(
                    (t.get("compactions") == 1 and "compact_limit" in t)
                    if strategy == "compact" and t["revision"] == 4 else t.get("compactions") == 0
                    for t in result["turns"])
                require(result["strategy_verified"], "unverified_intervention")


def main():
    mode, tmp, case, model, effort, seconds, expect_session, count, split, *options = sys.argv[1:]
    if len(options) != (2 if case == DEVELOPMENT else 0):
        raise SystemExit(2)
    rounds, rotate_after = int(count), int(split)
    root = Path(tmp).resolve()
    if (mode not in ("--live", "--check") or case not in (*CASES, LIFECYCLE, DEVELOPMENT, "check") or
            expect_session not in SESSION_EXPECTATIONS or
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
        try:
            result["source_head"] = git(REPO, "rev-parse", "--verify", "HEAD").decode().strip()
        except (OSError, subprocess.SubprocessError):
            result["source_head"] = None
        repo = project(root, case)
        task = scenario(case, repo, settings, result, int(seconds), expect_session, rounds, rotate_after, *options)
        asyncio.run(asyncio.wait_for(task, int(seconds)))
        for turn in result["turns"]:
            turn.pop("diagnostics", None)
        result.update(status="pass", stage="done")
    except Rejected as exc:
        reason = str(exc)
        result.update(status="error" if reason in {"quota", "codex_execution", "unexpected_invocation", "session_mismatch"} else "fail",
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
