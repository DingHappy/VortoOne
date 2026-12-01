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

    p = sub.add_parser(
        "agent",
        help="headless 主 agent：一次性跑 agent loop（仿 claude -p；可管道、可脚本化、可出 JSON）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""\
            仿 claude -p：主 agent 与 TUI/网页同源（读码/grep/隔离 dev/受确认的 shell+开 PR），
            但无 UI、跑一回合就退，适合管道与脚本化。
            示例:
              %(prog)s "src 下有哪些模块、各做什么"          只读问答（默认 plan 模式）
              %(prog)s -b "给 foo.py 补上缺失的边界测试"      build 模式（可用 dev/写工具，隔离实现）
              %(prog)s -i shot.png "这个报错截图说明什么"     附图（mimo-v2.5 能读图）
              %(prog)s -a memo.mp3 "把这段语音转写并总结"     附音频（mimo-v2.5 能听音频）
              %(prog)s --speak "用一句话介绍这个项目"          回复合成语音 WAV（mimo-v2.5-tts）
              %(prog)s "/review src/cli.py"                  跑 .vortoone/commands/review.md 自定义命令
              %(prog)s "讲讲这个项目" && %(prog)s -c "那架构呢"   -c 续上一次对话（多轮）
              echo "审一下 cli.py 的健壮性" | %(prog)s        从 stdin 读 prompt（管道）
              %(prog)s --json "列出 src 模块" | jq .reply    JSON 输出，喂给脚本

            --yes 仅免除允许类别的确认；外发、不可逆及交互操作仍需主人确认，无人可问则拒绝。
        """),
    )
    p.add_argument("prompt", nargs="?",
                   help="交给 agent 的任务/问题；省略或写成 - 时从 stdin 读")
    p.add_argument("--image", "-i", action="append", metavar="路径/URL", dest="images",
                   help="给本轮附一张图（本地路径/URL/data URL）；可重复传多张（mimo-v2.5 能读图）")
    p.add_argument("--audio", "-a", action="append", metavar="路径", dest="audio",
                   help="给本轮附一段音频（本地路径/data URL，mp3/wav 等）；可重复（mimo-v2.5 能听音频）")
    p.add_argument("--build", "-b", action="store_true",
                   help="兼容参数：当前默认即按安全监管放行执行（写/执行动作仍由确认门逐个判定）")
    p.add_argument("--plan", action="store_true",
                   help="过渡兼容：显式以只读 plan 模式运行（默认统一走安全监管）")
    p.add_argument("--yes", "-y", action="store_true",
                   help="自动批准允许类别的写入/执行；外发、不可逆、交互仍需主人确认，无人可问则拒绝")
    p.add_argument("--speak", action="store_true",
                   help="把最终回复合成成语音（mimo-v2.5-tts），写 WAV；TTY 下best-effort 播放")
    p.add_argument("--voice", metavar="名称", help="--speak 的声音（可选，不同音色）")
    p.add_argument("--speak-out", metavar="路径", dest="speak_out",
                   help="语音 WAV 写到哪（默认 vorto-reply.wav）")
    p.add_argument("--model", metavar="名称",
                   help="本次用哪个模型（覆盖 .env 的 DEFAULT_MODEL），如 --model mimo-v2.5-pro")
    p.add_argument("--max-steps", type=int, metavar="N", help="覆盖单回合工具预算步数")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="以 JSON 输出 {reply, mode, tools, plan}（关闭流式）")
    p.add_argument("--continue", "-c", action="store_true", dest="continue_session",
                   help="续上一次 CLI 对话（仿 claude -c）；历史每轮落盘 .vortoone/cli_session.json"
                        "（--attach 下续的是 serve 侧的 cli 会话）")
    p.add_argument("--quiet", "-q", action="store_true",
                   help="不在 stderr 打印工具调用/进度，只留最终输出")
    p.add_argument("--mcp", action="store_true",
                   help="连接 config/mcp.yaml 里 enabled 的 MCP 服务器，把其工具接入本回合")
    p.add_argument("--capabilities", choices=["local", "external"], metavar="PROFILE",
                   help="会话能力：local=开发/凭据且禁 Web/MCP；external=外部内容且无宿主凭据（默认 local）")
    p.add_argument("--attach", nargs="?", const="", metavar="URL",
                   help="把回合交给常驻 serve 跑（协议客户端模式）：连 URL 的 /ws"
                        "（缺省 $VORTOONE_SERVE_URL 或 http://127.0.0.1:8080）；"
                        "serve 不在则自动回退进程内执行")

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

    if args.command == "agent":
        # argparse 的 --attach [URL]（nargs="?"）会把紧跟的任务文本吞成 URL：
        # `vc agent --attach "修个 bug"` → attach="修个 bug"、prompt 空。按"像不像 URL"消歧回来。
        args.prompt, args.attach = _disambiguate_attach(args.prompt, args.attach)
        prompt = _read_prompt_arg(args.prompt)
        prompt = _maybe_expand_command(prompt, str(Path.cwd()))   # /<名> → 展开 .vortoone/commands 模板
        images = args.images or []
        audio = args.audio or []
        if not prompt and not images and not audio:
            print("agent 需要 prompt（位置参数，或从 stdin 提供）或 --image/--audio。"
                  "例：vortocode agent \"列出 src 下有哪些模块\"", file=sys.stderr)
            sys.exit(2)
        bad_i = [im for im in images if not _valid_image_ref(im)]
        if bad_i:
            print(f"以下图片找不到或不是图片：{', '.join(bad_i)}", file=sys.stderr)
            sys.exit(2)
        bad_a = [au for au in audio if not _valid_audio_ref(au)]
        if bad_a:
            print(f"以下音频找不到或不是音频：{', '.join(bad_a)}", file=sys.stderr)
            sys.exit(2)
        if not prompt and (images or audio):           # 纯附件轮：给个温和的默认指令
            prompt = "请听这段音频并转写/回答。" if audio and not images else "请看图并描述/分析其中内容。"
        try:
            asyncio.run(run_agent_headless(
                prompt, build=not args.plan, auto_yes=args.yes, max_steps=args.max_steps,
                as_json=args.as_json, quiet=args.quiet, images=images, audio=audio,
                speak=args.speak, voice=args.voice, speak_out=args.speak_out,
                continue_session=args.continue_session, use_mcp=args.mcp, model=args.model,
                attach=args.attach, capability_profile=args.capabilities))
        except KeyboardInterrupt:              # Ctrl-C：WS 断开即中断 serve 侧回合（disconnect 兜底）
            sys.exit(130)

    elif args.command == "server":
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


def make_background_development_worker(root):
    from src.runtime_jobs import make_background_development_worker as make_worker
    return make_worker(root)


async def run_heartbeat_cli():
    from src.runtime_jobs import run_heartbeat_cli as run_heartbeat
    return await run_heartbeat(worker_factory=make_background_development_worker)


def _read_prompt_arg(raw):
    """取 headless agent 的 prompt：给了非 - 的位置参数就用它；为 - 或（省略且 stdin 是管道）则读 stdin。

    交互式终端下省略 prompt 不读 stdin（否则会挂住等输入）——交回上层报错指引。
    """
    if raw and raw != "-":
        return raw.strip()
    if raw == "-" or (raw is None and not _isatty(sys.stdin)):
        try:
            return sys.stdin.read().strip()
        except Exception:  # noqa: BLE001
            return ""
    return ""


def _valid_image_ref(ref: str) -> bool:
    """图片引用是否可用：URL/data 直接放行；本地路径须存在且像图片。"""
    from src.llm.content import is_image_ref
    r = (ref or "").strip()
    if r.startswith(("data:", "http://", "https://")):
        return True
    return Path(r).expanduser().is_file() and is_image_ref(r)


def _play_audio(path: str) -> bool:
    """best-effort 播放 WAV：找到的第一个系统播放器（afplay/aplay/ffplay）后台播；找不到返回 False。"""
    import shutil
    import subprocess
    for player, flags in (("afplay", []), ("aplay", ["-q"]), ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet"])):
        if shutil.which(player):
            try:
                subprocess.Popen([player, *flags, path],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except Exception:  # noqa: BLE001
                return False
    return False


async def _speak_reply(text, voice, out_path, llm, quiet):
    """把回复合成成语音写到 out_path（WAV）；TTY 下顺带 best-effort 播放。返回写出的路径或 None。"""
    text = (text or "").strip()
    if not text:
        return None
    out_path = out_path or "vorto-reply.wav"
    try:
        client = llm if llm is not None else _new_llm_client()
        wav = await client.tts(text, voice=voice)
    except Exception as e:  # noqa: BLE001
        if not quiet:
            print(f"\033[2m🔊 语音合成失败：{e}\033[0m", file=sys.stderr, flush=True)
        return None
    try:
        Path(out_path).write_bytes(wav)
    except OSError as e:
        if not quiet:
            print(f"\033[2m🔊 写语音文件失败：{e}\033[0m", file=sys.stderr, flush=True)
        return None
    played = _isatty(sys.stdout) and _play_audio(out_path)
    if not quiet:
        tail = "，已播放" if played else ""
        print(f"\033[2m🔊 语音已写入 {out_path}（{len(wav)} 字节{tail}）\033[0m", file=sys.stderr, flush=True)
    return out_path


def _new_llm_client():
    from src.llm.client import LLMClient
    return LLMClient()


def _valid_audio_ref(ref: str) -> bool:
    """音频引用是否可用：data:audio/ 直接放行；本地路径须存在且像音频（input_audio 不收 http URL）。"""
    from src.llm.content import is_audio_ref
    r = (ref or "").strip()
    if r.startswith("data:audio/"):
        return True
    return Path(r).expanduser().is_file() and is_audio_ref(r)


def _maybe_expand_command(prompt, cwd):
    """若 prompt 以 /<名> 开头且 <名> 是 .vortoone/commands 里的自定义命令，展开其模板；

    否则原样返回（不是命令就当普通输入）。与 TUI 的 /<名> 同源（user_commands）——
    自定义命令至此 CLI/TUI 通用，可脚本化：vortocode agent "/review src/foo.py"。
    """
    if not prompt or not prompt.startswith("/"):
        return prompt
    parts = prompt[1:].split(maxsplit=1)
    name = parts[0] if parts else ""
    cmd_args = parts[1] if len(parts) > 1 else ""
    try:
        from src.agents.user_commands import expand_command, load_commands
        uc = load_commands(cwd).get(name)
    except Exception:  # noqa: BLE001
        return prompt
    if uc is None:
        return prompt                       # 不是已知自定义命令 → 原样（当普通输入交给 agent）
    return expand_command(uc.template, cmd_args)


_MARKUP_RE = None


def _strip_markup(s: str) -> str:
    """去掉 say() 里的 rich 标记（[b]/[dim]/[/]/[#hex] 等），给纯终端 stderr 用。"""
    global _MARKUP_RE
    if _MARKUP_RE is None:
        import re
        _MARKUP_RE = re.compile(r"\[/?[a-zA-Z#][^\]]*\]|\[/\]")
    return _MARKUP_RE.sub("", s)


def _build_headless_agent(cwd, *, max_steps, on_tool, on_plan, confirm, llm=None, on_progress=None,
                          capability_profile="local", auto_approve=False, can_ask_human=False,
                          on_decision=None):
    """薄壳：装配走 gateway 的单一工厂（kind="cli"，无制品、读 .vortoone/hooks.yaml）。

    工具集与网页 /agent 同源（同一工厂），签名保持兼容供既有调用方/测试。
    on_progress：dev 流水线进度回调（长任务边跑边播到 stderr，免得对着静默 prompt 干等）。
    auto_approve / can_ask_human：交给内核的 confirm gate 判定（见 make_confirm_gate）——
    端只说"问不问得到人 / 有没有被授权自动放行"，不自己决定要不要问。
    """
    from src.gateway.agent_session import build_session
    return build_session(cwd, kind="cli", confirm=confirm, on_progress=on_progress,
                         on_tool=on_tool, on_plan=on_plan, llm=llm, max_steps=max_steps,
                         capability_profile=capability_profile,
                         auto_approve=auto_approve, can_ask_human=can_ask_human,
                         on_decision=on_decision)


def _looks_like_serve_url(s: str) -> bool:
    """s 像 --attach 的 URL 吗（scheme:// 或 host:port）——不像就是被 nargs="?" 误吞的任务文本。"""
    import re
    s = (s or "").strip()
    if s.startswith(("http://", "https://", "ws://", "wss://")):
        return True
    return re.fullmatch(r"[A-Za-z0-9.\-]+:\d{1,5}", s) is not None


def _disambiguate_attach(prompt, attach):
    """修 argparse `--attach [URL]` 吞任务文本：`vc agent --attach "修个 bug"` 里
    "修个 bug" 会被当成 URL、prompt 落空。若 prompt 空且 attach 值不像 URL，
    则它其实是任务文本——换回去（attach 用默认 URL）。"""
    if attach and prompt is None and not _looks_like_serve_url(attach):
        return attach, ""
    return prompt, attach


class ServeUnreachable(Exception):
    """attach 连接阶段失败（serve 不在/拒连/握手超时）——回合尚未发出，可安全回退进程内。"""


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


def _tty_can_ask_human() -> bool:
    """本进程问得到真人吗——需要 stdin 与 stderr 都是 TTY（拿不准 → 问不到，fail-closed）。"""
    return _isatty(sys.stdin) and _isatty(sys.stderr)


def _make_attach_confirm(auto_yes, say):
    """造 attach 端的确认门。**模块级**（不是闭包）是为了让三端契约表能直接驱动它——
    这一端此前手搓判定、又够不到测试，正是漂移最容易发生的角落。

    attach 是**跨进程**的：agent 在 serve 侧跑，污点状态（contextvar）传不过来。所以污点由协议的
    `agent_confirm.tainted` **结构化字段**下发（见 protocol.py）——绝不能靠匹配警示文案来猜：
    serve 换个版本/改个措辞，猜测就失效，`--yes` 又会在污点回合放行（fail-open）。老 serve 不发
    这个字段时，client 按 `tainted=True` 兜底（fail-closed）并置 `taint_known=False`。
    """
    async def confirm(text, *, tainted: bool = True, taint_known: bool = True,
                      operation_kind: str | None = None):
        # 取**模块属性** `gate.decide`（而非 `from ... import decide`）：这样无论导入写在哪，
        # 契约测试 monkeypatch 内核判定都能生效——测试不该被导入位置绑架。
        from src.agents import gate
        from src.agents.trust import FULL, KINDS, pre_authorized

        first = (text or "").splitlines()[0] if text else ""
        # **判定不在这里做**：跨进程也好、手搓也罢，排序都必须来自内核那一处（gate.decide）。
        # attach 只负责如实申报三个输入 + 执行结果。此前这里自己写了一遍
        # `if auto_yes and not tainted`，于是内核新加的规矩这一端收不到（审核记为漂移风险）。
        # 缺失或未知类别不借 --yes 猜成写入；真人仍可逐次核对。
        authorized = auto_yes and operation_kind in KINDS and pre_authorized(FULL, operation_kind)
        verdict = gate.decide(tainted=tainted, pre_authorized=authorized,
                              can_ask_human=_tty_can_ask_human())
        if verdict == gate.ALLOW:
            say(f"✓ 自动确认：{first}")
            return True
        if verdict == gate.ASK:                          # 交互终端：真问人（attach 有人守着）
            print(f"需要确认：{text}", file=sys.stderr, flush=True)
            ans = (await asyncio.to_thread(input, "允许吗？[y/N] ")).strip().lower()
            return ans in ("y", "yes")
        if not taint_known:
            # tainted 是"未知→兜底为真"，不是"确知有污点"：对端 serve 版本旧、报不了本回合污点状态。
            # 别谎称"摄入过外部内容"，也别静默拒绝——给出可执行出路。
            why = "对端未上报本回合污点状态（serve 可能较旧）；--yes 从严不放行，请升级 serve 或用交互终端确认"
        elif tainted:
            why = gate.TAINT_REFUSED_REASON              # 单一真相源（headless 那头用的是同一条）
        else:
            why = "非交互终端，本次操作未获免确认授权或需主人确认"
        say(f"✗ 拒绝（{why}）：{first}")
        return False

    return confirm


async def _run_agent_attached(prompt, url, *, build=True, auto_yes=False, as_json=False,
                              quiet=False, continue_session=False, images=None, audio=None,
                              speak=False, voice=None, speak_out=None, llm=None):
    """attach 模式：回合在常驻 serve 里跑，本进程只是协议客户端（渲染 + confirm 应答）。

    输出契约与进程内一致：emit → stdout（TTY 非 json 时按 stream 增量流式）、say → stderr、
    confirm → TTY 问询（--yes 只自动批准允许类别；外发等无人可问则拒绝）。退出码：done=0 /
    error=1 / cancelled=130。连接阶段失败抛 ServeUnreachable（调用方回退进程内）。
    """
    from src.gateway import protocol as gp
    from src.gateway.client import ProtocolClient, delete_session, local_ref_to_data_url
    from src.web.auth import get_api_token

    mode = "build" if build else "plan"
    # 语义对齐进程内（每轮都存、-c 才续）：attach 固定用 serve 侧 "cli" 会话；
    # 无 -c = 全新开始 → 先删掉旧会话（best-effort），有 -c 直接续上。
    sid = "cli"
    token = get_api_token() or None
    if not continue_session:
        await delete_session(url, sid, token=token)
    imgs = [local_ref_to_data_url(i) for i in (images or [])]
    auds = [local_ref_to_data_url(a, is_audio=True) for a in (audio or [])]

    def say(text):
        if not quiet:
            print(f"\033[2m{text}\033[0m", file=sys.stderr, flush=True)

    streaming = (not as_json) and _isatty(sys.stdout)
    seen = {"n": 0}                                # agent_stream 是累计文本，按长度算增量

    def on_stream(text):
        delta = text[seen["n"]:]
        if delta:
            sys.stdout.write(delta)
            sys.stdout.flush()
            seen["n"] = len(text)

    confirm = _make_attach_confirm(auto_yes, say)     # 判定走内核 gate.decide（见工厂 docstring）

    client = ProtocolClient(url, sid=sid, token=token)
    try:
        await client.__aenter__()
    except Exception as e:  # noqa: BLE001 —— 回合未发出，安全回退
        raise ServeUnreachable(str(e)[:200]) from e
    try:
        if client.server_version not in (None, gp.PROTOCOL_VERSION):
            say(f"⚠ serve 协议版本 v{client.server_version} ≠ 本客户端 v{gp.PROTOCOL_VERSION}，"
                f"事件面可能不齐")
        turn = asyncio.ensure_future(client.run_turn(
            prompt, mode=mode, images=imgs, audio=auds,
            on_say=say, on_stream=(on_stream if streaming else None), confirm=confirm))
        try:
            outcome = await asyncio.shield(turn)
        except asyncio.CancelledError:          # Ctrl-C：礼貌发 agent_cancel、等收尾再退
            await client.cancel()
            import contextlib as _ctx
            with _ctx.suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(turn, 5)
            sys.exit(130)
    finally:
        await client.__aexit__()

    if as_json:
        import json as _json
        print(_json.dumps({"reply": outcome.reply, "mode": mode, "status": outcome.status,
                           "attached": True}, ensure_ascii=False, indent=2))
    elif streaming:
        if seen["n"] == 0 and outcome.reply:
            print(outcome.reply)
        elif seen["n"] and not outcome.reply.endswith("\n"):
            print()
    elif outcome.reply:
        print(outcome.reply)
    if outcome.status == "error":
        print(f"回合出错：{outcome.error}", file=sys.stderr, flush=True)
        sys.exit(1)
    if outcome.status == "cancelled":
        sys.exit(130)
    if speak and outcome.reply:                    # 语音回复在本地合成（与进程内同一路径）
        await _speak_reply(outcome.reply, voice, speak_out, llm, quiet)
    return outcome.reply


async def run_agent_headless(prompt, *, build=True, auto_yes=False, max_steps=None,
                             as_json=False, quiet=False, llm=None, images=None, audio=None,
                             speak=False, voice=None, speak_out=None, continue_session=False,
                             use_mcp=False, model=None, attach=None, capability_profile=None):
    """headless 跑一回合主 agent loop（仿 claude -p）：无 UI、跑完即返回。

    输出契约：最终回复 → stdout；工具调用/进度 → stderr（--quiet 静默）。
    TTY 且非 --json 时把回复流式写 stdout；管道/重定向/--json 则一次性输出（利于脚本/jq）。
    --yes 仅放行允许类别的写入/执行；开 PR、发布、发送等外发及不可逆/交互动作无人可问时拒绝。
    images: 可选图片引用列表（路径/URL/data URL），挂到本轮 user 消息（mimo-v2.5 能读图）。
    audio:  可选音频引用列表（路径/data URL），挂到本轮 user 消息（mimo-v2.5 能听音频）。
    speak:  True 则把最终回复合成成语音写 WAV（speak_out，默认 vorto-reply.wav）、TTY 下试播。
    continue_session: True 则续上上一次 CLI 对话（仿 claude -c）——把存盘历史灌回 agent；
                每轮结束都把历史落盘（.vortoone/cli_session.json），所以下次 -c 能接上。
    attach: 非 None 则走协议客户端模式（回合交给常驻 serve；"" = 默认 URL）。连接失败
                自动回退进程内（提示一行），**回合发出后的错误不回退**（防重复执行）。
    """
    import os
    from src.agents.capabilities import normalize_profile
    cwd = os.getcwd()
    mode = "build" if build else "plan"
    profile = normalize_profile(capability_profile or "local")

    if attach is not None:                        # --attach：先试 serve，够不着再进程内
        url = attach or os.getenv("VORTOONE_SERVE_URL") or "http://127.0.0.1:8080"
        ignored = [n for n, v in (("--model", model), ("--max-steps", max_steps),
                                  ("--mcp", use_mcp), ("--capabilities", capability_profile)) if v]
        if ignored and not quiet:
            print(f"\033[2m⚠ attach 下由 serve 决定、本次忽略：{'、'.join(ignored)}\033[0m",
                  file=sys.stderr, flush=True)
        try:
            return await _run_agent_attached(
                prompt, url, build=build, auto_yes=auto_yes, as_json=as_json, quiet=quiet,
                continue_session=continue_session, images=images, audio=audio,
                speak=speak, voice=voice, speak_out=speak_out, llm=llm)
        except ServeUnreachable as e:
            if not quiet:
                print(f"\033[2m⚠ 未连上 serve（{url}：{e}），进程内执行\033[0m",
                      file=sys.stderr, flush=True)

    tools_log: list = []
    plan_holder = {"plan": []}

    def _on_tool(name, args, result):
        tools_log.append({"tool": name, "args": args})

    def _on_plan(plan):
        plan_holder["plan"] = plan

    # headless 没有交互终端 → 问不到人（can_ask_human=False）。--yes 是"已授权自动放行"。
    # **要不要问、能不能免，由内核的 confirm gate 判**（污点回合下 --yes 一律失效 → 拒绝）：
    # 让模型读了网页再自动放行写操作，正是提示注入最想要的路径。
    #
    # 不传 ask_human（传 None）：`can_ask_human=False` 时 gate 的 decide() 直接判 DENY、根本不会去问。
    # 此前这里塞了个"永远返回 False"的哨兵——**函数体永远执行不到**，正是本批次声称已删掉的
    # `deny_all` 维护陷阱换了个马甲又活了一遍（自审逮到）。fail-closed 只住在 gate 里，别处不设兜底。
    def _on_decision(operation, ok, tainted):
        """每个确认决定都过这里——自动放行也要留痕，自动拒绝要说清**拒的是什么**。

        注意用的是 `operation`（内核给的原始操作文案，不含污点警示横幅）：
        若直接取带横幅那份的首行，用户只会看到一大段警示、看不到被拒的究竟是哪条命令。
        """
        if quiet:
            return
        from src.agents.gate import TAINT_REFUSED_REASON

        first = (operation or "").splitlines()[0]
        if ok:
            print(f"\033[2m✓ 自动确认：{first}\033[0m", file=sys.stderr, flush=True)
        elif tainted:
            # 文案取自内核的单一真相源（attach 那头用的是同一条）——此前两处各写一份、已开始漂移。
            print(f"\033[2m✗ 拒绝（{TAINT_REFUSED_REASON}）：{first}\033[0m",
                  file=sys.stderr, flush=True)
        else:
            print(f"\033[2m✗ 自动拒绝（未获免确认授权或需主人确认）：{first}\033[0m", file=sys.stderr, flush=True)

    def _progress(msg):                           # dev 流水线进度 → stderr（--quiet 静默）
        if not quiet:
            print(f"\033[2m{msg}\033[0m", file=sys.stderr, flush=True)

    agent = _build_headless_agent(cwd, max_steps=max_steps, on_tool=_on_tool,
                                  on_plan=_on_plan, confirm=None, llm=llm,
                                  on_progress=_progress, capability_profile=profile,
                                  auto_approve=auto_yes, can_ask_human=False,
                                  on_decision=_on_decision)
    if model:                                     # --model：本次覆盖 .env 的 DEFAULT_MODEL
        try:
            agent.set_model(model)
            if not quiet:
                print(f"\033[2m🧠 用模型 {model}\033[0m", file=sys.stderr, flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"设置模型失败: {e}", file=sys.stderr)
    if continue_session:                          # 续上一次 CLI 对话（claude -c 式）
        saved = _load_cli_session(cwd)
        saved_profile = _cli_session_profile(saved)
        can_resume = saved_profile == profile
        hist = saved.get('history') if can_resume else []
        if not isinstance(hist, list):
            hist = []
        if not can_resume and not quiet:
            print(f"\033[2m⚠ 上次 CLI 会话是 {saved_profile}，不能把历史带进 {profile} 信任域；已新开上下文\033[0m",
                  file=sys.stderr, flush=True)
        if can_resume:
            from src.agents.conversation_state import restore_agent_compression
            restore_agent_compression(agent, saved.get('compression_state'))
        if hist:
            agent.history = hist
            if not quiet:
                print(f"\033[2m↩ 续上上次对话（{len(hist)} 条历史）\033[0m", file=sys.stderr, flush=True)

    mcp_mgr = None
    if use_mcp:                                   # --mcp：接 config/mcp.yaml 的 MCP 服务器工具
        from src.agents.mcp_tools import connect_mcp
        try:
            mcp_mgr, mcp_tools = await connect_mcp(cwd, capability_profile=profile,
                                                 confirm=agent.confirm_gate)
            if mcp_tools:
                agent.add_tools(mcp_tools)
                if not quiet:
                    print(f"\033[2m🔌 接入 {len(mcp_tools)} 个 MCP 工具\033[0m", file=sys.stderr, flush=True)
            elif not quiet:
                print("\033[2m🔌 无 MCP 工具（config/mcp.yaml 缺失或无 enabled 服务器）\033[0m",
                      file=sys.stderr, flush=True)
        except Exception as e:  # noqa: BLE001
            if not quiet:
                print(f"\033[2m🔌 MCP 连接失败: {e}\033[0m", file=sys.stderr, flush=True)

    def say(markup):
        if quiet:
            return
        print(f"\033[2m{_strip_markup(markup)}\033[0m", file=sys.stderr, flush=True)

    streaming = (not as_json) and _isatty(sys.stdout)
    seen = {"n": 0}                                # stream_cb 给的是累计文本，按长度算增量

    def stream_cb(text):
        delta = text[seen["n"]:]
        if delta:
            sys.stdout.write(delta)
            sys.stdout.flush()
            seen["n"] = len(text)

    def reason_cb(delta):                          # 思考呈现：思维链 → stderr(dim)，不进 stdout/json；--quiet 静默
        if quiet:
            return
        sys.stderr.write(f"\033[2m{delta}\033[0m")
        sys.stderr.flush()

    if not quiet and (images or audio):
        bits = []
        if images:
            bits.append(f"🖼 {len(images)} 张图")
        if audio:
            bits.append(f"🎧 {len(audio)} 段音频")
        print(f"\033[2m附带 {' · '.join(bits)}\033[0m", file=sys.stderr, flush=True)
    # emit 平时与最终回复同文（回复已走 stdout），但回合失败时它是唯一的死因（如「模型服务暂时无响应」）。
    # 此前直接丢掉 → 失败表现为「空输出 + 退出码 0」，人和脚本都以为什么也没发生。先收着，空回复时再报。
    notices: list = []

    def emit(message):
        notices.append(str(message))

    reply = await agent.run_turn(
        prompt, mode=mode, say=say, emit=emit,
        stream_cb=(stream_cb if streaming else None), images=images, audio=audio,
        reasoning_cb=reason_cb)

    failed = not (reply or "").strip() and any(n.strip() for n in notices)
    if failed:                                      # 回合没给出回复、只留下旁路提示：如实报失败（stderr，不进管道）
        print(next(n for n in reversed(notices) if n.strip()), file=sys.stderr, flush=True)
    if as_json:
        import json
        print(json.dumps({"reply": reply, "mode": mode, **({"error": next(n for n in reversed(notices) if n.strip())} if failed else {}),
                          "tools": tools_log, "plan": plan_holder["plan"]},
                         ensure_ascii=False, indent=2))
    elif streaming:
        if seen["n"] == 0:                         # 没流出任何东西（空回复/出错）→ 兜底打印
            print(reply)
        elif not reply.endswith("\n"):
            print()                                # 给流式文本补个换行
    else:
        print(reply)                               # 管道/重定向：一次性输出
    if speak and reply:                            # 语音回复：把最终文字合成成 WAV（mimo-v2.5-tts）
        await _speak_reply(reply, voice, speak_out, llm, quiet)
    from src.agents.conversation_state import agent_compression
    _save_cli_history(cwd, getattr(agent, "history", []), profile,
                      compression_state=agent_compression(agent))
    if mcp_mgr is not None:                        # 关掉 MCP 子进程，别残留
        try:
            await mcp_mgr.shutdown()
        except Exception:  # noqa: BLE001
            pass
    if failed:
        raise SystemExit(1)
    return reply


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


def _load_cli_session(cwd):
    """Read the persisted CLI session with backward-compatible defaults."""
    import json
    p = Path(cwd) / _CLI_SESSION
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _load_cli_history(cwd):
    """读回上次 CLI 对话历史（list）；不存在/坏文件 → []。"""
    data = _load_cli_session(cwd)
    return data.get("history", []) if isinstance(data.get("history"), list) else []


def _load_cli_capability_profile(cwd):
    return _cli_session_profile(_load_cli_session(cwd))


def _cli_session_profile(data):
    value = data.get('capability_profile')
    if value is None:
        return None                                  # legacy files are treated as local-only by the caller
    from src.agents.capabilities import normalize_profile
    return normalize_profile(str(value))             # corrupt/unknown values fail closed to external


def _save_cli_history(cwd, history, capability_profile="local", *, compression_state=None):
    """把 CLI 对话历史落盘（尾 40 条；多模态 content 折成纯文本，免 base64 撑爆文件）。失败安全吞。"""
    import json

    from src.llm.content import content_to_text
    from src.agents.taint import EXTERNAL_MARK
    out = []
    for m in list(history or [])[-40:]:
        c = m.get("content")
        out.append({"role": m.get("role", ""),
                    "content": c if isinstance(c, str) else content_to_text(c)})
        if m.get(EXTERNAL_MARK):
            out[-1][EXTERNAL_MARK] = True
    p = Path(cwd) / _CLI_SESSION
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        payload = {'history': out, 'capability_profile': capability_profile}
        if compression_state is None:
            previous = _load_cli_session(cwd)
            if _cli_session_profile(previous) == capability_profile:
                compression_state = previous.get('compression_state')
        if compression_state is not None:
            from src.agents.conversation_state import compression_state as normalize
            payload['compression_state'] = normalize(compression_state)
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        tmp.replace(p)
    except (OSError, TypeError, ValueError):
        pass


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
