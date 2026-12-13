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
                args.expect_session,
            ], cwd=REPO, env=_environment(tmp), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=args.timeout + 60)
        except subprocess.TimeoutExpired:
            return {"status": "error", "stage": "process_timeout"}
        if run.returncode or not output.exists():
            return {"status": "error", "stage": "process"}
        return json.loads(output.read_text(encoding="utf-8"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="调用个人 Codex，使用订阅额度，创建新会话")
    mode.add_argument("--check", action="store_true", help="仅检查本机 CLI、登录、隔离和模型支持")
    parser.add_argument("--model", default="")
    parser.add_argument("--effort", default="")
    parser.add_argument("--case", choices=[*CASES, "all"], default="L01")
    parser.add_argument("--expect-session", choices=SESSION_EXPECTATIONS, default="auto",
                        help="只核验 L03/L05 第二轮实际会话模式，不改变生产决策")
    parser.add_argument("--timeout", type=int, default=240, help="每例最多执行秒数，含全部轮次")
    parser.add_argument("--out", type=Path, help="创建新的 JSON 文件，不覆盖已有文件")
    args = parser.parse_args(argv)
    if not args.live and not args.check:
        print("仅列出任务。--check 检查环境，--live 才会调用个人 Codex。")
        for key, label in CASES.items():
            print(key, label)
        return 0
    if args.live and args.expect_session == "resume" and args.case != "all" and args.case not in TWO_TURNS:
        parser.error("续用核验只适用于 L03、L05 或 all")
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
