"""Internal service and diagnostics entry. Public interactive commands live in src.cli during migration."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from collections.abc import Sequence

from src.runtime_bootstrap import prepare_runtime
from src.runtime_jobs import JOB_COMMANDS, add_job_commands, validate_job_args, run_job_command


def add_home_move_commands(commands) -> None:
    export = commands.add_parser("home-export", help="把当前目录的家导出成搬家包（不带凭据与绑在这台电脑上的东西）")
    export.add_argument("output", help="新建的 .tar.gz 文件，不覆盖已有文件")
    export.add_argument("--move", action="store_true", help="搬走：导出后这里的家停用，服务不再启动")
    load = commands.add_parser("home-import", help="把搬家包导入到当前目录的家（先停掉服务）")
    load.add_argument("package")
    load.add_argument("--replace", action="store_true", help="这里已有数据时替换；原来的挪到旁边留着")


def add_desktop_backup_commands(commands) -> None:
    backup = commands.add_parser("desktop-home-backup", help="write a private native Desktop home backup")
    restore = commands.add_parser("desktop-home-restore", help="restore native Desktop home data without reviving computer trust")
    for command in (backup, restore):
        command.add_argument("--data-dir", required=True)
        command.add_argument("--archive", required=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vortoone-runtime", description="VortoOne internal service runner"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("computer-connector", help="native-managed outbound computer control worker")
    commands.add_parser("computer-folder-settings", help="manage local folder grants through the native settings pipe")
    commands.add_parser("computer-file-action", help=argparse.SUPPRESS)
    add_desktop_backup_commands(commands)
    server = commands.add_parser("server", help="start the existing Gateway service")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8080)
    server.add_argument("--im", choices=["telegram", "dingtalk"], default="")
    server.add_argument("--native-computer-control", action="store_true", help="read a native launch ticket from private stdin")
    im = commands.add_parser("im", help="start the existing standalone IM bridge")
    im.add_argument("channel", choices=["telegram", "dingtalk"])
    im.add_argument("--mode", choices=["plan", "build"], default="plan")
    commands.add_parser("doctor", help="run existing diagnostics (may contact configured services)")
    commands.add_parser("canary", help="run offline delivery checks")
    inventory = commands.add_parser("legacy-inventory", help="read explicitly selected legacy launch/job files; never migrate them")
    inventory.add_argument("--path", action="append", required=True, help="explicit file or bounded launch/job directory")
    inventory.add_argument("--output", help="create a new private report; never overwrite an existing file")
    verify = commands.add_parser("legacy-verify", help="re-read declared inventory sources; never authorize removal")
    verify.add_argument("report")
    add_home_move_commands(commands)
    saved = commands.add_parser("home-backup", help="备份当前目录的家（含凭据，0600），只留最新几份")
    saved.add_argument("--dir", required=True, help="备份放在哪个目录")
    saved.add_argument("--keep", type=int, default=7, help="留几份（默认 7）")
    saved.add_argument("--reason", default="daily", choices=["daily", "manual", "upgrade"])
    back = commands.add_parser("home-restore", help="把当前目录的家恢复成一份备份（先停服务；原来的挪到旁边）")
    back.add_argument("archive")
    commands.add_parser("secrets-status", help="凭据加密的状态：主密钥在不在、对不对，各凭据文件是不是密文")
    reset = commands.add_parser("secrets-reset", help="主密钥找不回来时：把解不开的凭据挪开（不删），之后重新填")
    reset.add_argument("--yes", action="store_true", help="确认挪开（不带就只列出会挪哪些）")
    # 异地备份（docs/OFFSITE_BACKUP.md）：默认不开，服务器环境文件里配了存储和公钥才开
    keygen = commands.add_parser("offsite-keygen", help="生成异地备份的钥匙：私钥存到你指定的新文件（拿走，别留在服务器上），打印公钥")
    keygen.add_argument("--private", required=True, help="私钥写到哪个还不存在的文件")
    commands.add_parser("offsite-status", help="异地备份配成什么样、上次备份和演练的结果")
    commands.add_parser("offsite-backup", help="现在做一份异地备份（平时每天自动一份）")
    listed = commands.add_parser("offsite-list", help="列出存储里的异地备份")
    listed.add_argument("--home", default="", help="别的家的 id；* 列出所有家的")
    drill = commands.add_parser("offsite-drill", help="恢复演练：不带 --private 只核对存储里那份完整；带上就下载、解开、逐项核对")
    drill.add_argument("--private", default="", help="私钥文件：带上就做完整演练（只核对，不动这台机器上的家）")
    drill.add_argument("--name", default="", help="哪一份；默认最新一份")
    drill.add_argument("--home", default="", help="别的家的 id（在新机器上演练坏掉那台的备份时用）")
    fetched = commands.add_parser("offsite-fetch", help="下载并解开一份异地备份，存成普通的家备份，再用 home-restore 恢复")
    fetched.add_argument("--private", required=True, help="私钥文件")
    fetched.add_argument("--into", required=True, help="存到哪个还不存在的 .tar.gz 文件")
    fetched.add_argument("--name", default="", help="哪一份；默认最新一份")
    fetched.add_argument("--home", default="", help="别的家的 id（在新装的服务器上恢复坏掉那台时用）")
    claim = commands.add_parser("owner-claim", help="开一个一次性的所有者认领链接（24 小时内有效，只能用一次）")
    claim.add_argument("--url", default="", help="这个家对外的地址；不给就用 VORTOONE_PUBLIC_URL，再不行用本机地址")
    claim.add_argument("--reset", action="store_true",
                       help="忘了所有者密码：去掉现在的密码，重新认领。只给同一个人用；换人用 owner-handover")
    handover = commands.add_parser("owner-handover", help="把所有者交给另一个人（ADR-039 第 3 步）。先停服务；先跑 --dry-run")
    handover.add_argument("--check", action="store_true", help="只列出还在以所有者身份跑的事，什么都不改")
    handover.add_argument("--dry-run", action="store_true", help="演练：列出会带走、删掉、作废什么，什么都不改")
    handover.add_argument("--export", default="", help="前任的私人东西导出到哪个 .tar.gz（还不存在的文件）")
    handover.add_argument("--backup-dir", default="", help="转让前整个家备份到哪个目录")
    handover.add_argument("--url", default="", help="这个家对外的地址；不给就用 VORTOONE_PUBLIC_URL，再不行用本机地址")
    handover.add_argument("--yes", action="store_true", help="确认转让。不加就只报会做什么")
    add_job_commands(commands)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    validate_job_args(parser, args)
    if args.command == "computer-connector":
        from src.gateway.computer_connector import main as connector_main
        return connector_main()
    if args.command == "computer-folder-settings":
        from src.gateway.computer_folder_settings import main as folder_settings
        return folder_settings()
    if args.command == "computer-file-action":
        from src.gateway.computer_file_process import main as file_action
        return file_action()
    if args.command == "desktop-home-backup":
        return run_desktop_backup(args.data_dir, args.archive)
    if args.command == "desktop-home-restore":
        return run_desktop_restore(args.data_dir, args.archive)
    if args.command in {"legacy-inventory", "legacy-verify"}:
        import json
        from src.cli_migration import inventory, verify_report, write_report

        try:
            if args.command == "legacy-verify":
                report = verify_report(args.report)
                code = 2 if not report["complete_for_declared_inputs"] else 0 if report["unchanged"] else 1
            else:
                report = inventory(args.path)
                code = 0 if report["complete_for_declared_inputs"] else 2
                if args.output:
                    write_report(args.output, report)
                    report = {key: report[key] for key in ("schema_version", "review_digest", "legacy_references", "manual_reviews", "complete_for_declared_inputs", "retirement_authorized", "runtime_migration_verified")}
            print(json.dumps(report, ensure_ascii=False, sort_keys=True))
            return code
        except (OSError, ValueError, TypeError, RecursionError):
            print(json.dumps({"schema_version": 1, "error": "inventory_or_report_unavailable", "retirement_authorized": False, "runtime_migration_verified": False}))
            return 2
    if args.command in {"home-export", "home-import"}:
        return run_home_move(args)
    if args.command == "owner-claim":
        return run_owner_claim(args)
    if args.command == "owner-handover":
        return run_owner_handover(args)
    if args.command in {"home-backup", "home-restore"}:
        return run_home_backup(args)
    prepare_runtime()
    if args.command == "secrets-status":
        import json
        from src.utils import secret_box
        state = secret_box.status(str(Path.cwd()))
        print(json.dumps({"ok": state["state"] in ("off", "on"), **state}, ensure_ascii=False))
        return 0 if state["state"] in ("off", "on") else 2
    if args.command == "secrets-reset":
        import json
        from src.utils import secret_box
        root = str(Path.cwd())
        if not args.yes:
            names = secret_box.unreadable(root)
            print(json.dumps({"ok": True, "wouldSetAside": names, **secret_box.status(root)}, ensure_ascii=False))
            return 0
        state = secret_box.set_aside(root)
        print(json.dumps({"ok": state["state"] in ("off", "on"), **state}, ensure_ascii=False))
        return 0 if state["state"] in ("off", "on") else 2
    if args.command.startswith("offsite-"):
        return run_offsite(args)
    if args.command in JOB_COMMANDS:
        return run_job_command(args)
    if args.command == "server":
        native = {"native_control": True} if args.native_computer_control else {}
        run_server(args.host, args.port, im=args.im, **native)
        return 0
    if args.command == "im":
        asyncio.run(run_im(args.channel, mode=args.mode))
        return 0
    if args.command == "doctor":
        return asyncio.run(run_doctor())
    if args.command == "canary":
        return asyncio.run(run_canary_cli())
    raise AssertionError(f"unsupported internal command: {args.command}")


def run_desktop_backup(data_dir: str, archive: str) -> int:
    import json
    from src.utils.home_maintenance import HomeMaintenanceError
    from src.workflow.desktop_backup import write_desktop_backup
    try:
        write_desktop_backup(data_dir, archive)
    except (HomeMaintenanceError, OSError, ValueError):
        print(json.dumps({"ok": False, "error": "desktop_backup_unavailable"}))
        return 2
    print(json.dumps({"ok": True}))
    return 0


def run_desktop_restore(data_dir: str, archive: str) -> int:
    """Native maintenance only: no home/env setup before validating the archive."""
    import json
    from src.workflow.desktop_backup import DesktopRestoreError, restore_desktop
    try:
        restore_desktop(data_dir, archive)
    except (DesktopRestoreError, OSError, ValueError):
        print(json.dumps({"ok": False, "error": "desktop_restore_unavailable"}))
        return 2
    print(json.dumps({"ok": True}))
    return 0


async def run_doctor() -> int:
    """一键自检：逐项查管道（git/凭证/中转站/serve/权限/gh/IM），返回退出码（硬伤=1）。"""
    from src.gateway.doctor import run_checks, summarize

    print("VortoOne doctor · 自检中…\n", file=sys.stderr)
    checks = await run_checks(str(Path.cwd()))
    text, code = summarize(checks)
    print(text)
    return code


async def run_canary_cli() -> int:
    """端到端交付验收：逐条报告哪条交付链路通、哪条断。有断的返回 1（部署脚本据此拦住上线）。"""
    from src.gateway.canary import run_canary, summarize

    print("VortoOne canary · 端到端交付验收（假通道 + 脚本模型，不触网）…\n", file=sys.stderr)
    lanes = await run_canary()
    for ln in lanes:
        print(f"{ln.glyph} {ln.name:<12} {ln.detail}")
    ok, text = summarize(lanes)
    print(f"\n{'✅' if ok else '⛔'} {text}")
    return 0 if ok else 1


async def run_im(channel: str, *, mode: str = "build"):
    """IM 通道桥入口：常驻长轮询，把主 agent 搬上 IM。fail-closed：缺配对凭证直接拒启。"""
    cwd = str(Path.cwd())
    from src.gateway.im_service import (
        IMConfigError,
        build_adapter,
        load_allow_from,
        load_conversation,
        load_session_role,
    )

    try:
        adapter, owner = build_adapter(channel)  # 凭证解析/fail-closed 与 serve 内嵌同源，不抄两份
        conversation = load_conversation()
        session_role = load_session_role()
    except IMConfigError as e:
        print(f"✗ {e}", file=sys.stderr)
        sys.exit(2)
    from src.im.bridge import IMBridge

    bridge = IMBridge(
        cwd,
        adapter,
        owner,
        channel=channel,
        mode=mode,  # standalone：自己的 runner
        allow_from=load_allow_from(channel),
        conversation=conversation,
        session_role=session_role,
    )
    who = "、".join(sorted(bridge.allow_from)) if bridge.allow_from else "空 → 拒绝一切入站"
    print(
        f"🌉 {channel} 桥启动（仓库 {Path(cwd).name}，{mode} 模式）。入站白名单：{who}；"
        f"群聊须显式 @ 本机器人。Ctrl-C 退出。",
        file=sys.stderr,
    )
    warn = bridge.allow_from_warning()  # 白名单配错（空 / 漏了 owner）→ 开机就在终端讲清楚：
    if warn:  # 不是坏了，是配置把你自己也挡在门外了
        print(warn, file=sys.stderr)
    from src.gateway.process_lease import RuntimeLease

    try:
        with RuntimeLease(cwd):
            try:
                await bridge.run()
            finally:
                if bridge._runner is not None:
                    await bridge._runner.shutdown()
    finally:
        await adapter.close()


def run_home_move(args) -> int:
    """搬家的导出与导入；结果以一行 JSON 打出（Desktop 读它），失败退出码 2。"""
    import json
    from src.workflow.home_move import MoveError, export_home, import_home
    try:
        if args.command == "home-export":
            result = export_home(str(Path.cwd()), args.output, moving=args.move)
        else:
            result = import_home(str(Path.cwd()), args.package, replace=args.replace)
    except (MoveError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps({"ok": True, **result}, ensure_ascii=False))
    return 0


def run_home_backup(args) -> int:
    """备份与恢复；结果以一行 JSON 打出，失败退出码 2。"""
    import json
    from src.workflow.home_backup import BackupError, backup, restore
    try:
        if args.command == "home-backup":
            result = backup(str(Path.cwd()), args.dir, keep=args.keep, reason=args.reason)
        else:
            result = restore(str(Path.cwd()), args.archive)
    except (BackupError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps({"ok": True, **result}, ensure_ascii=False))
    return 0


def run_offsite(args) -> int:
    """异地备份的命令；结果以一行 JSON 打出，失败退出码 2。私钥只从文件读，不打印、不进日志。"""
    import json
    import os
    from src.utils.backup_crypto import BackupCryptoError, generate_keypair
    from src.utils.s3_client import S3Error
    from src.workflow import offsite_backup as offsite
    from src.workflow.home_backup import BackupError
    root = str(Path.cwd())
    try:
        if args.command == "offsite-keygen":
            pem, public = generate_keypair()
            fd = os.open(args.private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(pem)
            result = {"private": args.private, "public_key": public,
                      "next": "把 public_key 填进服务器环境文件的 VORTOONE_BACKUP_PUBLIC_KEY；"
                              "私钥文件拿到你自己的电脑或密码管理器里保管，然后从服务器上删掉。丢了它，备份就解不开"}
        elif args.command == "offsite-status":
            result = offsite.status(root)
        elif args.command == "offsite-backup":
            result = offsite.backup(root)
        elif args.command == "offsite-list":
            result = {"backups": offsite.listing(root, home=args.home)}
        elif args.command == "offsite-drill" and not args.private:
            result = offsite.drill(root)
        else:
            pem = Path(args.private).read_bytes()
            if args.command == "offsite-drill":
                result = offsite.full_drill(root, pem, name=args.name, home=args.home)
            else:
                result = offsite.fetch(root, pem, args.into, name=args.name, home=args.home)
    except FileExistsError:
        print(json.dumps({"ok": False, "error": "那个文件已经存在，换一个名字"}, ensure_ascii=False))
        return 2
    except (offsite.OffsiteError, BackupCryptoError, BackupError, S3Error, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)[:300]}, ensure_ascii=False))
        return 2
    print(json.dumps({"ok": True, **result}, ensure_ascii=False))
    return 0


def run_owner_claim(args) -> int:
    """打印一次性的所有者认领链接（一行 JSON：link、expires）。已经有所有者账号时退出码 2。
    链接只该出现在安装者自己的终端里：它能让第一个打开的人成为所有者。"""
    import json
    import os
    from src.workflow.members.owner_account import OwnerAccount, Taken
    from src.workflow.home_identity import HomeIdentityError
    from src.utils.home_maintenance import HomeMaintenanceError
    base = (args.url or os.getenv("VORTOONE_PUBLIC_URL", "") or "http://127.0.0.1:8080").strip().rstrip("/")
    if not base.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        print(json.dumps({"ok": False, "error": "地址要是 https，或这台电脑上的 http"}, ensure_ascii=False))
        return 2
    try:
        token, expires = OwnerAccount(str(Path.cwd())).claim_link(reset=bool(getattr(args, "reset", False)))
    except (HomeIdentityError, HomeMaintenanceError):
        print(json.dumps({"ok": False, "error": "认领状态正在维护或暂时无法保存，请稍后重试"}, ensure_ascii=False))
        return 2
    except (Taken, OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps({"ok": True, "link": f"{base}/owner#claim={token}", "expires": expires}, ensure_ascii=False))
    return 0


def run_owner_handover(args) -> int:
    """所有者转让（docs/MULTI_ADMIN_TRANSFER_DESIGN.md）。输出一行 JSON。

    --check 只做预检；--dry-run 演练；真转让要 --export、--backup-dir 和 --yes。认领链接、新令牌、给前任的邀请链接
    是密钥，只打在这个终端里：把认领链接交给新所有者，邀请链接交给前任，新令牌由管服务器的人换进环境文件后重启。"""
    import json
    import os
    from src.workflow.owner_handover import running_as_owner
    from src.workflow.owner_transfer import HandoverError, hand_over, plan

    root = str(Path.cwd())
    if getattr(args, "check", False):
        found = running_as_owner(root)
        print(json.dumps({"ok": found["clear"], **found}, ensure_ascii=False))
        return 0 if found["clear"] else 2
    if getattr(args, "dry_run", False) or not getattr(args, "yes", False):
        found = plan(root)
        hint = None if getattr(args, "dry_run", False) else "这是演练结果；确认无误后加 --export、--backup-dir 和 --yes 真正转让"
        print(json.dumps({"ok": found["ready"], "dry_run": True, **found, **({"hint": hint} if hint else {})},
                         ensure_ascii=False))
        return 0 if found["ready"] else 2
    if not args.export or not args.backup_dir:
        print(json.dumps({"ok": False, "error": "转让要给 --export 和 --backup-dir"}, ensure_ascii=False))
        return 2
    base = (args.url or os.getenv("VORTOONE_PUBLIC_URL", "") or "http://127.0.0.1:8080").strip().rstrip("/")
    if not base.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        print(json.dumps({"ok": False, "error": "地址要是 https，或这台电脑上的 http"}, ensure_ascii=False))
        return 2
    try:
        done = hand_over(root, export_to=args.export, backup_dir=args.backup_dir)
    except HandoverError as error:
        print(json.dumps({"ok": False, "error": str(error), **error.details}, ensure_ascii=False))
        return 2
    print(json.dumps({
        "ok": True,
        "claim_link": f"{base}/owner#claim={done['claim']['token']}", "claim_expires": done["claim"]["expires"],
        "former_owner_invite": f"{base}/invite/{done['invite']}" if done["invite"] else None,
        "invite_error": done["invite_error"],
        "new_owner_token": done["token"],
        "next": "把 new_owner_token 换进服务器的 VORTOONE_API_TOKEN 后重启服务；认领链接交给新所有者，邀请链接交给前任",
        "backup": done["backup"], "export": done["export"], "exported_files": done["exported_files"],
        "cleared": done["cleared"], "history": done["history"],
        "phones_revoked": done["phones_revoked"], "audit_recorded": done["audit_recorded"],
    }, ensure_ascii=False))
    return 0


def refuse_if_moved(root: str) -> None:
    """搬走了的家不再启动服务：同一个空间不能在两个地方同时接活。"""
    from src.workflow.home_move import moved
    found = moved(root)
    if found is not None:
        print(f"这个家已经搬走了（{found.get('at') or '时间不详'}），这里不再启动服务。"
              f"要在这里继续用，把搬家包导入回来，或删除 .vortoone/moved.json。", file=sys.stderr)
        raise SystemExit(3)


def run_server(host: str, port: int, im: str = "", *, native_control: bool = False):
    """运行服务器（im 非空 = 内嵌 IM 桥，见 gateway/im_service）"""
    from src.web.server import start_server
    refuse_if_moved(str(Path.cwd()))
    from src.runtime_bootstrap import prepare_server_ownership
    prepare_server_ownership(Path.cwd())
    if native_control:
        from src.gateway.computer_native import ComputerNativeDenied, ComputerNativeUnavailable, read_bootstrap
        try:
            read_bootstrap(Path.cwd())
        except (ComputerNativeDenied, ComputerNativeUnavailable, OSError, ValueError):
            raise SystemExit("本机启动票据不可用，服务未启动") from None
    from src.scheduling.upgrade_notice import report
    report(str(Path.cwd()))                     # 安装命令记下的升级结果（成功或退回）进通知，只报一次
    start_server(host, port, im=im)


if __name__ == "__main__":
    raise SystemExit(main())
