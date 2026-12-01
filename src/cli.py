#!/usr/bin/env python3
"""VortoOne CLI 实现（既是 console_scripts 入口 vortocode/vc，也被根 main.py 复用）。"""

import argparse
import asyncio
import sys
import textwrap
from pathlib import Path

from src.runtime_bootstrap import resolve_log_level
# Temporary public wrappers share implementations with the internal service entry.
from src.runtime_entry import (
    run_server as run_server,
    run_im as run_im,
    run_doctor as run_doctor,
    run_canary_cli as run_canary_cli,
)


def _resolve_log_level(raw) -> int:
    return resolve_log_level(raw)


def _setup_logging() -> int:
    from src.runtime_bootstrap import setup_logging
    return setup_logging(Path(__file__).parent.parent / ".env")


def main():
    parser = argparse.ArgumentParser(
        description="VortoOne 旧命令兼容入口（迁移期间保留；日常使用请打开 Desktop）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""\
            迁移提示：
              日常对话与任务请使用 Desktop；本入口暂为旧服务和作业保持兼容。
              后台运维使用 vortoone-runtime；先盘点并核对旧依赖，再明确迁移。
              vortoone-runtime legacy-inventory --path <配置文件或目录> --output <新报告>
              vortoone-runtime legacy-verify <报告>
              预览和摘要不代表已迁移，也不授权删除兼容入口。
        """),
    )
    sub = parser.add_subparsers(dest="command", metavar="<命令>",
                                title="可用命令")

    p = sub.add_parser("server", help="启动 FastAPI Web 控制台")
    p.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本地 127.0.0.1）")
    p.add_argument("--port", type=int, default=8080, help="端口（默认 8080）")
    p.add_argument("--im", choices=["telegram", "dingtalk"], default="",
                   help="内嵌 IM 桥（单进程唯一状态所有者，共享任务池；凭证缺失拒启）")

    p = sub.add_parser("analyze", help="只分析一个任务的复杂度/拆解，不执行")
    p.add_argument("--task", "-t", required=True, help="要分析的任务")

    sub.add_parser("test", help="运行测试套件（pytest）")
    sub.add_parser("demo", help="演示模式：打印指引并启动 Web 服务")
    p = sub.add_parser("im", help="IM 通道桥：常驻长连，把主 agent 搬上 IM（手机发任务/确认/回报）")
    p.add_argument("channel", choices=["telegram", "dingtalk"], help="IM 通道（telegram / dingtalk）")
    p.add_argument("--mode", choices=["plan", "build"], default="build",
                   help="初始模式（默认 build，统一由安全监管与确认门判定；过渡期仍接受 --mode plan）")

    p = sub.add_parser("im-pair", help="Telegram 私聊一次性配对（输出短时配对码，不需预知用户 ID）")
    p.add_argument("channel", choices=["telegram"])

    from src.runtime_jobs import add_job_commands
    add_job_commands(sub)

    sub.add_parser("doctor", help="一键自检：git/凭证/中转站/serve/权限文件/gh/IM——常驻化后'用不了'大多是管道问题")

    p = sub.add_parser("workers", help="外部执行者（Codex / Claude Code CLI）：查看模式与状态，或在常驻电脑上登录专用账号")
    workers_sub = p.add_subparsers(dest="workers_command")
    workers_sub.add_parser("status", help="当前模式（本机 / 常驻）、角色分工、各 CLI 是否已装已登录、用哪个模型")
    wl = workers_sub.add_parser("login", help="登录外部 CLI；常驻模式下登录进 VORTOONE_WORKER_HOME 的专用目录")
    wl.add_argument("worker", choices=["codex", "claude"])

    sub.add_parser("canary", help="端到端交付验收：一句话进来→确认→结果送到出站面，六条链路逐条验"
                                  "（不触网/不烧 token/不碰真工作区；部署后的强制关卡）")

    p = sub.add_parser("runtime-acceptance", help="常驻运行验收：只读采样，不调用模型或提交任务")
    p.add_argument("--assistant-url")
    p.add_argument("--code-url")
    p.add_argument("--relay-url")
    p.add_argument("--require-im", action="store_true")
    p.add_argument("--duration", type=float, default=86400)
    p.add_argument("--interval", type=float, default=60)
    p.add_argument("--output")
    p.add_argument("--report", help="只读已有报告；没有完整结束记录时保持 incomplete")

    p = sub.add_parser("roster", help="多助手名册（每人一个专属小蜜）：list 看名单 / check 体检 / "
                                      "template 出 env 模板——起服务前先查出配错的地方")
    p.add_argument("action", choices=["list", "check", "template"],
                   help="list 列出名册 / check 体检（凭证复用、白名单漏人、权限过松…）/ "
                        "template <通道> 打印 env 模板")
    p.add_argument("arg", nargs="?", help="template 时的通道名（dingtalk / telegram）")
    p.add_argument("--file", dest="roster_file", default="",
                   help="名册路径（默认 .vortoone/assistants.yaml）")

    for command, help_text in (
            ("coverage-verify", "离线只读核验历史 JSON；不导入、不释放容量"),
            ("coverage-preserve", "显式同步/回读原文到既有本地目录；不释放历史"),
            ("coverage-preservation-verify", "只读回验明确目录内的保存凭据和原文"),
            ("coverage-retirement-verify", "只读核验扫描退役 JSON；不导入或释放历史")):
        p = sub.add_parser(command, help=help_text)
        p.add_argument("file", help="导出 JSON 路径；preservation-verify 时为保存凭据路径")
        if command in {"coverage-preserve", "coverage-preservation-verify"}:
            p.add_argument("--directory", required=True, help="明确选择的既有本地专用目录")
        fields = ("archive-id", "archive-digest", "workspace-id", "owner-session", "source-task-id")
        fields += ("scan-id", "retirement-digest") if command == "coverage-retirement-verify" else ("file-digest",)
        for field in fields:
            p.add_argument("--" + field, help="固定期望值；不提供时仅核验文件内部一致性")
        p.add_argument("--source-round", type=int, choices=(1, 2, 3), help="固定原轮次")

    p = sub.add_parser("home-export", help="搬家：把当前目录的家导出成搬家包（不带凭据与绑在这台电脑上的东西）")
    p.add_argument("output", help="新建的 .tar.gz 文件，不覆盖已有文件")
    p.add_argument("--move", action="store_true", help="搬走：导出后这里的家停用，服务不再启动")
    p = sub.add_parser("home-import", help="搬家：把搬家包导入到当前目录的家（先停掉服务）")
    p.add_argument("package")
    p.add_argument("--replace", action="store_true", help="这里已有数据时替换；原来的挪到旁边留着")
    p = sub.add_parser("home-backup", help="备份当前目录的家（含凭据，0600），只留最新几份")
    p.add_argument("--dir", required=True, help="备份放在哪个目录")
    p.add_argument("--keep", type=int, default=7, help="留几份（默认 7）")
    p.add_argument("--reason", default="daily", choices=["daily", "manual", "upgrade"])
    p = sub.add_parser("home-restore", help="把当前目录的家恢复成一份备份（先停服务；原来的挪到旁边）")
    p.add_argument("archive")
    p = sub.add_parser("owner-claim", help="开一个一次性的所有者认领链接（24 小时内有效，只能用一次）")
    p.add_argument("--url", default="", help="这个家对外的地址；不给就用 VORTOONE_PUBLIC_URL，再不行用本机地址")
    p.add_argument("--reset", action="store_true", help="忘了所有者密码：去掉现在的密码，重新认领")

    args = parser.parse_args()

    if args.command in {"home-export", "home-import"}:
        from src.runtime_entry import run_home_move
        raise SystemExit(run_home_move(args))
    if args.command == "owner-claim":
        from src.runtime_entry import run_owner_claim
        raise SystemExit(run_owner_claim(args))
    if args.command in {"home-backup", "home-restore"}:
        from src.runtime_entry import run_home_backup
        raise SystemExit(run_home_backup(args))

    # 无命令：给友好总览，而不是报错
    if not args.command:
        parser.print_help()
        sys.exit(0)

    if args.command in {"coverage-verify", "coverage-preserve", "coverage-preservation-verify", "coverage-retirement-verify"}:
        import json
        from src.workflow.tasks.task_scan import verify_file_path, preserve_file_path, verify_preservation_path, verify_retirement_path
        fields = ("archive_id", "archive_digest", "workspace_id", "owner_session", "source_task_id", "source_round",
                  "file_digest", "scan_id", "retirement_digest")
        try:
            expected = {key: getattr(args, key) for key in fields if getattr(args, key, None) is not None}
            if args.command in {"coverage-verify", "coverage-retirement-verify"}:
                action = verify_file_path if args.command == "coverage-verify" else verify_retirement_path
                report = action(args.file, expected=expected)
            else:
                action = preserve_file_path if args.command == "coverage-preserve" else verify_preservation_path
                report = action(args.file, args.directory, expected=expected)
        except (ValueError, OSError) as error:
            print(json.dumps({"verified": False, "state": "unknown", "error": str(error), "durable_copy_confirmed": False,
                              "capacity_released": False, "imported": False}, ensure_ascii=True))
            sys.exit(1)
        print(json.dumps(report, ensure_ascii=True))
        sys.exit(0)  # Deliberately before env/log/provider setup, including configured log-file writes.

    from src.env_compat import env_compat
    from src.runtime_bootstrap import prepare_runtime
    prepare_runtime(log_setup=_setup_logging)

    if args.command == "server":
        run_server(args.host, args.port, im=args.im)

    elif args.command == "analyze":
        asyncio.run(analyze_task(args.task))

    elif args.command == "test":
        run_tests()

    elif args.command == "demo":
        run_demo()

    elif args.command == "im":
        asyncio.run(run_im(args.channel, mode=args.mode))

    elif args.command == "im-pair":
        sys.exit(asyncio.run(run_im_pair(args.channel)))

    elif args.command == "cron":
        asyncio.run(run_cron(args.action, args.name))

    elif args.command == "collect":
        from src.workflow.pipeline.collect_cli import run_collect_cli
        sys.exit(run_collect_cli(quiet=args.quiet))

    elif args.command == "stats":
        from src.workflow.pipeline.collect_cli import run_stats_cli
        sys.exit(run_stats_cli(quiet=args.quiet))

    elif args.command == "digest":
        from src.workflow.pipeline.collect_cli import run_digest_cli
        sys.exit(run_digest_cli(limit=args.limit))

    elif args.command == "pipeline":
        from src.workflow.pipeline.pipeline_cli import run_pipeline_cli
        sys.exit(asyncio.run(run_pipeline_cli(
            args.action, args.name, verdict=args.verdict or "", comment=args.comment,
            rollback_to=args.rollback_to, max_stages=args.max_stages, yes=args.yes,
            if_idle=args.if_idle, review_token=args.review_token)))

    elif args.command == "heartbeat":
        asyncio.run(run_heartbeat_cli())

    elif args.command == "doctor":
        sys.exit(asyncio.run(run_doctor()))

    elif args.command == "workers":
        sys.exit(run_workers_cli(args.workers_command or "status", getattr(args, "worker", "")))

    elif args.command == "canary":
        sys.exit(asyncio.run(run_canary_cli()))

    elif args.command == "runtime-acceptance":
        import json
        from src.gateway.runtime_acceptance import Target, monitor, read_report
        try:
            if args.report:
                result = read_report(args.report)
                code = 0 if result["state"] == "passed" else 1
            else:
                if not args.assistant_url or not args.code_url or not args.output:
                    raise ValueError("Sampling requires assistant/code targets and output")
                from src.env_compat import load_env_file
                load_env_file(Path(__file__).parent.parent / ".env")
                targets = [Target("assistant", args.assistant_url, assistant=True), Target("code", args.code_url)]
                if args.relay_url:
                    targets.append(Target("relay", args.relay_url))
                result = monitor(targets, args.output, duration=args.duration, interval=args.interval,
                                 token=env_compat("VORTOONE_API_TOKEN", "AUTODEV_API_TOKEN", "").strip(),
                                 require_im=args.require_im)
                code = 0 if result["completed"] and result["coverage_complete"] and not result["unhealthy_samples"] else 1
        except (ValueError, OSError) as error:
            print(json.dumps({"state": "error", "error_type": type(error).__name__}))
            sys.exit(2)
        print(json.dumps(result, ensure_ascii=True))
        sys.exit(code)

    elif args.command == "roster":
        sys.exit(run_roster_cli(args.action, args.arg or "", args.roster_file))


def run_roster_cli(action: str, arg: str, roster_file: str) -> int:
    """多助手名册：看名单 / 体检 / 出 env 模板。**从不打印凭证值**，只报键名与"有没有撞车"。"""
    from src.gateway.roster import (check_roster, env_template, load_roster, roster_path,
                                    summarize, systemd_hint)
    cwd = str(Path.cwd())

    if action == "template":
        print(env_template(arg or "dingtalk"), end="")
        return 0

    roster = load_roster(cwd, roster_file)
    if action == "list":
        if not roster.assistants and not roster.errors:
            print(f"名册还是空的（{roster_path(cwd, roster_file)}）。\n"
                  "样例见 examples/systemd/vortocode-assistant@.service.example 顶部的安装三步；"
                  "env 模板：vc roster template dingtalk")
            return 0
        for a in roster.assistants:
            print(f"· {a.name}  {a.channel} · {a.mode} · {a.role}")
            print("  " + systemd_hint(a).replace("\n", "\n  "))
        for e in roster.errors:
            print(f"⛔ {e}")
        return 1 if roster.errors else 0

    findings = check_roster(roster)
    if not findings:
        print(f"名册是空的（{roster_path(cwd, roster_file)}）——没什么可查的。")
        return 0
    for f in findings:
        print(f"{f.glyph} {f.who:<16} {f.detail}")
    ok, text = summarize(findings)
    print(f"\n{'✅' if ok else '⛔'} {text}")
    return 0 if ok else 1


async def run_im_pair(channel: str) -> int:
    import os
    from src.im.telegram_pairing import PairingError, pair_telegram
    token = os.getenv("VORTOONE_TG_TOKEN", "").strip()
    if not token:
        print("✗ 先在私密环境配置 VORTOONE_TG_TOKEN", file=sys.stderr)
        return 2
    try:
        owner = await pair_telegram(token)
    except PairingError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - transport errors may contain token-bearing URL
        print(f"✗ Telegram 配对请求失败（{type(exc).__name__}）；检查网络和 Bot token。", file=sys.stderr)
        return 2
    print(f"✓ Telegram 主人已配对（ID {owner}）；启动时会自动读取安全配对记录。")
    return 0


from src.runtime_jobs import run_cron as run_cron


async def run_heartbeat_cli():
    from src.runtime_jobs import run_heartbeat_cli as run_heartbeat
    return await run_heartbeat()


_MARKUP_RE = None


class ServeUnreachable(Exception):
    """attach 连接阶段失败（serve 不在/拒连/握手超时）——回合尚未发出，可安全回退进程内。"""


def run_workers_cli(command, worker=""):
    """`vc workers status|login <cli>`：两种模式要分清，输出第一行永远先说明当前是哪种。"""
    import subprocess
    from src.agents import external_workers as ew
    from src.gateway.doctor import _check_external_workers
    home = ew.worker_home()
    if not ew.experimental_enabled():
        print(f"实验功能：关闭（设 {ew.EXPERIMENTAL_ENV}=1 才会把实现/审查分发给外部 CLI）")
    if home is None:
        print("模式：本机（CLI 使用你的个人登录与个人配置里的模型选择）")
    else:
        print(f"模式：常驻（CLI 只用专用目录 {home}，不碰个人配置）")
    if command == "status":
        check = _check_external_workers()
        print(f"{check.glyph} {check.detail}")
        return 1 if check.level == "fail" else 0
    if home is None:
        print(f"本机模式下按平时的方式登录即可（{' '.join(ew.login_argv(worker)[1:])}）；"
              "这里不替你改个人配置。常驻电脑请先在服务环境设 VORTOONE_WORKER_HOME。")
        return 2
    if not ew.worker_binary(worker):
        print(f"找不到 {worker} 命令：先安装，或设 VORTOONE_{worker.upper()}_BIN")
        return 1
    target = ew.codex_home() if worker == "codex" else ew.claude_config_dir()
    print(f"登录到 {target}（需要在真终端里交互完成）…")
    return subprocess.run(ew.login_argv(worker), env=ew.worker_env()).returncode


_CLI_SESSION = ".vortoone/cli_session.json"


def _isatty(stream) -> bool:
    """这个流是不是 TTY——**必须防 None**。

    从 launchd / systemd / cron 起的进程，关掉的标准流会被 CPython 设成 **None**（不是文件对象），
    直接 `.isatty()` 就是 AttributeError。而 attach 的接收循环用兜底 except 把异常吞成"拒绝"——
    结果是无人值守的 `--yes` **静默拒掉每一次确认**、什么也没干、也不说为什么（自审实机复现）。
    拿不准一律当"不是 TTY"。
    """
    try:
        return bool(stream is not None and stream.isatty())
    except Exception:  # noqa: BLE001 —— 关闭的/异常的流 → 当作非 TTY
        return False


async def _with_progress(coro, label: str = "运行中"):
    """跑 coro，运行期间在 stderr 单行刷新「⏳ label Ns…」，让人知道没卡死；结束即清行。

    长跑命令（开发流水线 / 自分析 / 自改进）此前打个标题就闷头跑，看不出是否在动。
    非 TTY（管道 / 重定向 / 日志）则完全静默、不污染输出。
    """
    import time as _time
    if not _isatty(sys.stderr):
        return await coro
    t0 = _time.monotonic()
    done = asyncio.Event()

    async def _ticker():
        while not done.is_set():
            el = int(_time.monotonic() - t0)
            print(f"\r\033[2m⏳ {label} {el}s…\033[0m", end="", file=sys.stderr, flush=True)
            try:
                await asyncio.wait_for(done.wait(), 1.0)
            except asyncio.TimeoutError:
                pass

    tick = asyncio.create_task(_ticker())
    try:
        return await coro
    finally:
        done.set()
        await tick
        print("\r\033[K", end="", file=sys.stderr, flush=True)   # 清掉计时行，给真正的结果让位


async def analyze_task(task: str):
    """分析任务"""
    from src.agents.task_analyzer import TaskAnalyzer
    
    analyzer = TaskAnalyzer()
    analysis = await _with_progress(analyzer.analyze(task), "分析任务")
    
    print(f"Task: {task}")
    print(f"Complexity: {analysis.complexity}")
    print(f"Effort: {analysis.estimated_effort}")
    print(f"Duration: {analysis.estimated_duration}s")
    print(f"Capabilities: {analysis.required_capabilities}")
    print(f"Agents: {analysis.suggested_agents}")


def run_tests():
    """运行测试"""
    import subprocess
    subprocess.run([sys.executable, "-m", "pytest", "tests/", "-v"])


def run_demo():
    """运行演示"""
    print("""
╔══════════════════════════════════════════════════════════════╗
║                 VortoOne 演示模式                        ║
╠══════════════════════════════════════════════════════════════╣
║                                                              ║
║  1. 启动 Web 服务器:                                         ║
║     python main.py server                                    ║
║                                                              ║
║  2. 打开浏览器访问:                                          ║
║     http://localhost:8000                                    ║
║                                                              ║
║  3. 输入开发目标，点击"开始执行"                              ║
║                                                              ║
║  4. 观察 Agent 协作完成任务                                  ║
║                                                              ║
╚══════════════════════════════════════════════════════════════╝
    """)
    
    # 自动启动服务器（默认仅绑本地；对外暴露请显式传 --host 并设置 VORTOONE_API_TOKEN）
    run_server("127.0.0.1", 8000)


if __name__ == "__main__":
    main()
