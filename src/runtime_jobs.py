"""Internal scheduled-job adapters. No scheduler, new permissions or public CLI imports."""

import argparse
import asyncio
import sys
from pathlib import Path


JOB_COMMANDS = frozenset({"cron", "collect", "stats", "digest", "heartbeat"})


def add_job_commands(commands):
    p = commands.add_parser(
        "cron", help="定时作业（.vortoone/cron.yaml）：list 看表 / run <name> 手动触发一次"
    )
    p.add_argument("action", choices=["list", "run"], help="list 列出作业 / run 手动跑一个")
    p.add_argument("name", nargs="?", help="run 时的作业名")

    p = commands.add_parser(
        "collect",
        help="信号采集：抓 HN/GitHub/RSS/V2EX，落一条 signals 产出物"
        "（确定性、零 LLM，给 cron 的 command: 档用）",
    )
    p.add_argument("-q", "--quiet", action="store_true", help="只报结果，不列条目")

    p = commands.add_parser(
        "stats", help="渠道数据查询：把已登记的发布链接查一遍，落一条 channel_stats"
    )
    p.add_argument("-q", "--quiet", action="store_true", help="只报结果，不列条目")

    p = commands.add_parser(
        "digest", help="把最新一份 signals 渲染成早报（零 LLM，给 cron 的 command: 档用）"
    )
    p.add_argument("-n", "--limit", type=int, default=12, help="最多列几条（默认 12）")

    p = commands.add_parser(
        "heartbeat", help="心跳值班一次（读 .vortoone/HEARTBEAT.md）"
    )
    p.add_argument("action", choices=["run"], help="run：立刻值班一次（隔离会话、便宜模型）")


def validate_job_args(parser: argparse.ArgumentParser, args: argparse.Namespace):
    if args.command == "cron" and args.action == "run" and not args.name:
        parser.error("cron run requires a job name")


def run_job_command(args):
    if args.command == "cron":
        asyncio.run(run_cron(args.action, args.name))
        return 0
    if args.command == "heartbeat":
        asyncio.run(run_heartbeat_cli())
        return 0
    if args.command in {"collect", "stats", "digest"}:
        from src.workflow.pipeline.collect_cli import run_collect_cli, run_stats_cli, run_digest_cli

        if args.command == "collect":
            return run_collect_cli(quiet=args.quiet)
        if args.command == "stats":
            return run_stats_cli(quiet=args.quiet)
        return run_digest_cli(limit=args.limit)
    raise ValueError("unsupported internal job command")


async def run_cron(action: str, name=None):
    """cron 子命令：list 列出作业 / run <name> 手动触发一次（隔离会话真跑，进度到 stderr）。"""
    from src.scheduling import cron as _cron

    cwd = str(Path.cwd())
    if action == "list":
        jobs = _cron.load_jobs(cwd)
        if not jobs:
            print("（无 cron 作业；在 .vortoone/cron.yaml 里定义 jobs）")
            return
        state = _cron.CronState(cwd)
        for j in jobs:
            last = state.last_run(j.name)
            flag = "" if j.enabled else "（禁用）"
            print(
                f"· {j.name}{flag}  [{j.schedule.raw}]  announce={j.announce}  "
                f"上次={last.isoformat(timespec='minutes') if last else '从未'}"
            )
        return
    # action == "run"
    if not name:
        print("用法：vortoone-runtime cron run <name>", file=sys.stderr)
        sys.exit(2)
    if not any(j.name == name for j in _cron.load_jobs(cwd)):
        print(f"✗ 找不到 cron 作业 {name}（vortoone-runtime cron list 看有哪些）", file=sys.stderr)
        sys.exit(2)
    print(f"⏰ 手动触发 cron [{name}]（隔离会话）…", file=sys.stderr)
    result = await _cron.run_job_by_name(cwd, name)
    print((result or "（无输出）").strip())


async def run_heartbeat_cli():
    """heartbeat run：立刻值班一次（隔离会话、便宜模型）。

    原来还会从 BACKLOG 领活交给后台开发流水线并等它跑完；流水线已退役（ADR-015 W3），只值班。
    """
    from src.scheduling import heartbeat as _hb
    from src.gateway.process_lease import RuntimeLease
    from src.gateway.workspace_scope import current_workspace_scope

    cwd = str(Path.cwd())
    if current_workspace_scope() != "project":
        raise RuntimeError("Autonomous scheduling requires a Project workspace")
    with RuntimeLease(cwd):
        async def _notify(text):
            print(text)

        print("🫀 心跳值班一次…", file=sys.stderr)
        res = await _hb.run_heartbeat(cwd, notify=_notify)
        print(f"[heartbeat] action={res['action']}", file=sys.stderr)
