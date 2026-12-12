"""Drive the repository's test teams in a clean process. Do not start a user's server."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .bank import ROOT

REPO = ROOT.parents[1]
ADAPTERS = REPO / "tests" / "unit" / "work_eval"


class Observations:
    """Require exactly one result per selected case, including successful teardown."""

    def __init__(self, selected):
        self.selected = set(selected)
        self.rows = {}

    def pytest_collection_modifyitems(self, config, items):
        keep, drop, seen = [], [], set()
        for item in items:
            key = item.callspec.params["case"]["case_id"]
            if key in seen:
                raise ValueError(f"重复适配器 {key}")
            seen.add(key)
            (keep if key in self.selected else drop).append(item)
        config.hook.pytest_deselected(items=drop)
        items[:] = keep

    def pytest_runtest_makereport(self, item, call):
        case = item.callspec.params["case"]
        key = case["case_id"]
        if call.excinfo:
            self.rows[key] = dict(status="error", reason=f"{call.when} / {call.excinfo.typename}", facts={})
        elif call.when == "call" and "_result" in case:
            self.rows[key] = case["_result"]

    def results(self):
        missing = dict(status="error", reason="没有收到回放结果", facts={})
        return {key: self.rows.get(key, missing) for key in sorted(self.selected)}


def run(selected):
    """No dotenv, user credentials, personal Git configuration or auto-loaded test plugins."""
    with tempfile.TemporaryDirectory(prefix="work-eval-") as tmp:
        target = Path(tmp) / "trace.json"
        env = {name: value for name, value in os.environ.items() if name in {
            "PATH", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
        }}
        env.update(HOME=tmp, USERPROFILE=tmp, XDG_CONFIG_HOME=tmp, GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                   PYTHONUTF8="1", PYTHON_DOTENV_DISABLED="1", VORTOONE_LIVE_TESTS="0", OPENAI_API_KEY="", VORTOONE_API_TOKEN="")
        completed = subprocess.run(
            [sys.executable, "-B", "-m", "evals.work.runner", str(target), *selected],
            cwd=REPO, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=600,
        )
        if completed.returncode or not target.exists():
            print((completed.stdout + completed.stderr)[-4000:], file=sys.stderr)
            raise RuntimeError("回放进程异常退出")
        rows = json.loads(target.read_text(encoding="utf-8"))
        if any(row["status"] == "error" for row in rows.values()):
            print((completed.stdout + completed.stderr)[-4000:], file=sys.stderr)
        return rows


def _main():
    import pytest

    result = Observations(sys.argv[2:])
    paths = sorted(ADAPTERS.glob("replay_*.py"))
    if not paths:
        raise ValueError("没有回放适配器")
    code = pytest.main(["-p", "pytest_asyncio.plugin", "-p", "no:cacheprovider", "-q", "--tb=short",
                        *map(str, paths)], plugins=[result])
    rows = result.results()
    if code and not (code == 1 and any(r["status"] == "error" for r in rows.values())):
        return code
    Path(sys.argv[1]).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
