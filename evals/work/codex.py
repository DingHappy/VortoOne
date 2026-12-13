"""Opt-in Work Eval against personal Codex. No CLI, login or project access by default."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

CASES = {"L01": "单次交付", "L02": "引用消息中的要求", "L03": "同一工作继续修改并拒绝旧版验收",
         "L04": "跨文件调用与公开入口兼容性", "L05": "同文件两轮修改与稳定的调用关系"}
TWO_TURNS = frozenset({"L03", "L05"})
LIFECYCLE = "L06"  # Excluded from the seven paid turns of --case all.
DEVELOPMENT = "L07"
STRATEGIES = ("continue", "rotate", "compact")
BACKGROUNDS = ("auto", "full", "off", "cache-full", "cache-auto", "cache-session")
MILESTONES = (5, 10, 20)
SESSION_EXPECTATIONS = ("auto", "fresh", "resume")
PREFERRED = "gpt-6.2-sol"
REPO = Path(__file__).resolve().parents[2]


def selection(catalog, default, model, effort):
    """Never guess unsupported settings or silently switch an explicit choice."""
    choices = {entry["id"]: entry for entry in catalog}
    if not model:
        model = PREFERRED if "xhigh" in choices.get(PREFERRED, {}).get("efforts", []) else default.get("model")
    if model not in choices:
        return None
    choice = choices[model]
    if not effort:
        effort = ("xhigh" if model == PREFERRED and "xhigh" in choice["efforts"] else
                  (default.get("effort") if default.get("model") == model else "") or choice["defaultEffort"])
    if effort and effort not in choice["efforts"]:
        return None
    return {"model": model, "effort": effort}


def _environment(tmp):
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "USER", "LOGNAME") if k in os.environ}
    env.update(HOME=tmp, TMPDIR=tmp, XDG_CONFIG_HOME=tmp, PYTHON_DOTENV_DISABLED="1",
               PYTHONNOUSERSITE="1", VORTOONE_STATE_DIR_MIGRATION="off", GIT_TERMINAL_PROMPT="0",
               CODEX_HOME=str(Path(os.getenv("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()))
    return env


def _run(args, case):
    """Only the structured result crosses this boundary, never CLI logs or exception text."""
    with tempfile.TemporaryDirectory(prefix="work-codex-") as tmp:
        output = Path(tmp, "result.json")
        try:
            run = subprocess.run([
                sys.executable, "-B", "-m", "tests.unit.work_eval.live_codex",
                "--live" if args.live else "--check", tmp, case, args.model, args.effort, str(args.timeout),
                args.expect_session, str(args.rounds), str(args.rotate_after),
                *([args.strategy, args.background] if case == DEVELOPMENT else []),
            ], cwd=REPO, env=_environment(tmp), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=args.timeout + 60)
            if not run.returncode and output.exists():
                return json.loads(output.read_text(encoding="utf-8"))
            stage = "process"
        except subprocess.TimeoutExpired:
            stage = "process_timeout"
        progress = Path(tmp, "progress.json")
        failure = {"status": "error", "stage": stage, "accepted": False}
        if case in (LIFECYCLE, DEVELOPMENT) and progress.is_file() and not progress.is_symlink():
            try:
                saved = json.loads(progress.read_text(encoding="utf-8"))
                if isinstance(saved, dict) and isinstance(saved.get("turns"), list):
                    return {**saved, **failure}
            except (ValueError, OSError):
                pass
        return failure


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="调用个人 Codex，使用订阅额度，创建新会话")
    mode.add_argument("--check", action="store_true", help="仅检查本机 CLI、登录、隔离和模型支持")
    parser.add_argument("--model", default="")
    parser.add_argument("--effort", default="")
    parser.add_argument("--case", choices=[*CASES, LIFECYCLE, DEVELOPMENT, "all"], default="L01")
    parser.add_argument("--expect-session", choices=SESSION_EXPECTATIONS, default="auto",
                        help="核验后续轮次的实际会话模式，指定换会话的轮次除外")
    parser.add_argument("--rounds", type=int, choices=MILESTONES, default=0, help="L06 必填，限定实际开发轮数")
    parser.add_argument("--rotate-after", type=int, choices=MILESTONES[:-1], default=0,
                        help="仅 L06 对照实验，在指定轮后启动一次新会话，保留原 Work 和交付")
    parser.add_argument("--strategy", choices=STRATEGIES, help="仅 L07，六轮跨文件开发，第四轮续用、换会话或原生压缩")
    parser.add_argument("--background", choices=BACKGROUNDS, default="auto",
                        help="仅 L07，auto 按生产策略复用，full 每轮发送完整可用资料，off 关闭副本背景，cache-* 用同一合成团队记忆做对照")
    parser.add_argument("--timeout", type=int, default=240, help="每例最多执行秒数，含全部轮次")
    parser.add_argument("--out", type=Path, help="创建新的 JSON 文件，不覆盖已有文件")
    args = parser.parse_args(argv)
    if not args.live and not args.check:
        print("仅列出任务。--check 检查环境，--live 才会调用个人 Codex。")
        for key, label in CASES.items():
            print(key, label)
        print(LIFECYCLE, "连续开发，需单独指定 --rounds，不包含在 all 中")
        print(DEVELOPMENT, "六轮结算回归，需单独指定 --strategy，不包含在 all 中")
        return 0
    if args.live and args.case == DEVELOPMENT:
        if not args.strategy or args.expect_session == "fresh":
            parser.error("L07 需明确指定 --strategy，每组仅在预定轮次干预")
        args.expect_session = "resume"
    elif args.strategy or args.background != "auto":
        parser.error("--strategy 和非默认 --background 仅适用于 --live --case L07")
    if args.case == LIFECYCLE and args.live:
        if not args.rounds or args.rotate_after >= args.rounds or args.expect_session == "fresh":
            parser.error("L06 需指定 --rounds，仅支持 auto 或 resume，换会话须早于最后一轮")
    elif args.rounds or args.rotate_after:
        parser.error("轮数与换会话仅适用于 --live --case L06")
    if args.live and args.expect_session == "resume" and args.case not in ("all", LIFECYCLE, DEVELOPMENT, *TWO_TURNS):
        parser.error("续用核验只适用于 L03、L05、L06、L07 或 all")
    if not 10 <= args.timeout <= 1800:
        parser.error("--timeout 需在 10 至 1800 秒之间")
    if sys.platform != "darwin" or os.getenv("VORTOONE_WORKER_HOME", "").strip():
        parser.error("需要本机 Mac 上的个人 Codex")
    import fcntl

    # Lock across checkouts. The file holds no data and must not be unlinked while in use.
    lock = Path(tempfile.gettempdir(), f"vortoone-work-codex-{os.getuid()}.lock")
    with os.fdopen(os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("已有个人 Codex Work Eval 正在运行")
        selected = ["check"] if args.check else list(CASES) if args.case == "all" else [args.case]
        results = {}
        if args.out:
            args.out.touch(exist_ok=False, mode=0o600)
        for key in selected:
            start = time.monotonic()
            row = _run(args, key)
            if key in (LIFECYCLE, DEVELOPMENT):
                from evals.work.lifecycle import summarize
                row["lifecycle"] = summarize(row.get("turns", []), 6 if key == DEVELOPMENT else args.rounds)
            row["elapsed_seconds"] = round(time.monotonic() - start, 2)
            results[key] = row
            print(key, json.dumps(row, ensure_ascii=False), flush=True)
            if args.out:
                args.out.write_text(json.dumps({"selected": selected, "results": results}, indent=2) + "\n")
            if row["status"] == "error":  # No repeated charges on environmental failures.
                break
        return int(any(row["status"] not in ("pass", "ready") for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
