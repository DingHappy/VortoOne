"""评测 CLI：`python -m evals --suite assistant [--list | --live …]`。

私人助手题集的入口（实现在 ``evals/assistant``）；公开标准集见 ``python -m evals.standard``。
原来的开发交付题集（跑 dev_auto 隔离流水线）已随流水线退役（ADR-015 W3，2026-12-01）。
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """best-effort 载入仓库根 .env（与主程序一致；缺 python-dotenv 就手动解析）。"""
    env = _ROOT / ".env"
    if not env.is_file():
        return
    try:
        from dotenv import load_dotenv
        load_dotenv(env)
        return
    except Exception:  # noqa: BLE001
        pass
    for ln in env.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#") and "=" in ln:
            k, v = ln.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals", description="VortoOne 私人助手评测")
    p.add_argument("--suite", choices=["assistant"], default="assistant", help="题集（只剩私人助手题集）")
    p.add_argument("--live", action="store_true", help="显式运行私人助手真实模型评测")
    p.add_argument("--candidate", metavar="FILE", help="离线复查助手报告并与基线比较，不调用模型")
    p.add_argument("--scenario", default="all", help="场景名或 all（默认 all）")
    p.add_argument("--model", help="覆盖模型")
    p.add_argument("--repeat", type=int, default=1, help="每个场景重复次数")
    p.add_argument("--protocol", choices=["native", "prompt"], help="覆盖协议（默认跟随环境）")
    p.add_argument("--out", help="报告输出目录")
    p.add_argument("--list", action="store_true", help="只列出场景后退出")
    p.add_argument("--baseline", action="store_true", help="把本次报告存成基线")
    p.add_argument("--compare", metavar="FILE", help="与一个基线报告对比")
    p.add_argument("--compare-latest", action="store_true", help="与最新的同模型同协议基线对比")
    p.add_argument("--baseline-on-green", action="store_true", help="没有回归时把本次报告存成新基线")
    p.add_argument("--matrix", metavar="SPEC", help="模型×协议矩阵")
    args = p.parse_args(argv)
    _load_dotenv()
    from .assistant.cli import main as assistant_main
    try:
        return assistant_main(args)
    except ValueError as error:
        p.error(str(error))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
