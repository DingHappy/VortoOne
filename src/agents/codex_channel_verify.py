"""Read-only checks for an exact personal Codex channel commit.

Never run a project's verification profiles, package scripts, dependencies or hooks here.
The ordinary worktree sandbox allows host reads and networking. Channel tests need a
stricter sandbox even if the user disabled isolation for interactive commands.
"""
from __future__ import annotations

import base64
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading

from src.agents.worktree import personal_git

_SANDBOX = "/usr/bin/sandbox-exec"
MISSING_DEPENDENCY = "测试无法加载依赖。只读沙箱仅提供提交中的 JS、TS 源码和 Node 内置模块。"
_TIMEOUT = 20
_MAX_OUTPUT = 256 * 1024
_MAX_SOURCES = 2500
_MAX_BYTES = 24 * 1024 * 1024
_TEST = re.compile(r"frontend/tests/[\w-]+\.test\.(?:ts|mjs|js)", re.ASCII)
_SOURCE = re.compile(r"frontend/(?:[\w-]+/)*[\w.-]+\.(?:ts|mjs|js)", re.ASCII)
_PROFILE = """
(version 1)
(deny default)
(allow process-exec (literal (param "NODE")))
(allow sysctl-read)
(allow file-read* (literal (param "NODE")) (subpath (param "SRC"))
    (subpath "/usr/lib") (subpath "/System/Library") (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random"))
(allow file-read-metadata (path-ancestors (param "NODE")) (path-ancestors (param "SRC")))
(allow file-write-data (literal "/dev/null"))
(allow file-map-executable (literal (param "NODE")) (subpath "/usr/lib") (subpath "/System/Library"))
(import "dyld-support.sb")
(allow signal (target self))
"""
# Support relative imports written without the .ts suffix without loading tsx
# or any other package from the user's checkout.
_HOOK = """
import {registerHooks} from 'node:module';
registerHooks({
  resolve(specifier, context, next) {
    try { return next(specifier, context); }
    catch (err) {
      if (err.code !== 'ERR_MODULE_NOT_FOUND' || !specifier.startsWith('.')) throw err;
      return next(specifier + '.ts', context);
    }
  }
});
"""


def _node(repo: Path) -> Path | None:
    # The Mac desktop has no shell PATH. Ignore environment overrides and project-local bins.
    versions = Path.home() / ".nvm/versions/node"
    nodes = sorted((p for p in versions.glob("v*") if re.fullmatch(r"v\d+\.\d+\.\d+", p.name)),
                   key=lambda p: tuple(map(int, p.name[1:].split("."))), reverse=True)
    for candidate in [*(p / "bin/node" for p in nodes), Path("/opt/homebrew/bin/node"), Path("/usr/local/bin/node")]:
        node = candidate.resolve()
        if not node.is_relative_to(repo) and node.is_file() and os.access(node, os.X_OK):
            return node
    return None


def _select(changed: list[str], available: set[str]) -> list[str]:
    names = set()
    for path in changed:
        if _TEST.fullmatch(path):
            names.add(path)
        elif _SOURCE.fullmatch(path) and "/src/" in path:
            stem = Path(path).stem
            names.update(f"frontend/tests/{stem}.test.{suffix}" for suffix in ("ts", "mjs", "js"))
    return sorted(names & available)


def _snapshot(repo: Path, head: str, changed: list[str], root: Path) -> list[str]:
    """Materialize only ordinary source blobs. No checkout filters, links, .git or ignored files."""
    listing = personal_git(repo, "--no-replace-objects", "ls-tree", "-rzl", head, "--", "frontend").stdout
    sources = {}
    total = 0
    for line in listing.split("\0"):
        if not line:
            continue
        meta, path = line.split("\t", 1)
        mode, kind, oid, size = meta.split()
        if (mode not in {"100644", "100755"} or kind != "blob" or not _SOURCE.fullmatch(path)
                or "node_modules" in Path(path).parts):
            continue
        sources[path] = (oid, int(size))
        total += int(size)
        if len(sources) > _MAX_SOURCES or total > _MAX_BYTES:
            raise ValueError("source budget")
    tests = _select(changed, set(sources))
    if not tests or len(tests) > 8 or sum(map(len, tests)) > 650:
        return []
    request = "".join(oid + "\n" for oid, _ in sources.values())
    stream = io.BytesIO(personal_git(repo, "--no-replace-objects", "cat-file", "--batch",
                                     stdin=request, binary=True).stdout)
    for path, (oid, size) in sources.items():
        if stream.readline() != f"{oid} blob {size}\n".encode():
            raise ValueError("unexpected git object")
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as f:
            f.write(stream.read(size))
        if stream.read(1) != b"\n":
            raise ValueError("incomplete snapshot")
    return tests


def _run(root: Path, node: Path, args: list[str]) -> tuple[int, bytes]:
    argv = [_SANDBOX, "-D", f"NODE={node}", "-D", f"SRC={root}", "-p", _PROFILE, str(node),
            "--permission", f"--allow-fs-read={root}", "--no-addons", "--max-old-space-size=256",
            "--experimental-strip-types", "--test-isolation=none",
            "--import", "data:text/javascript;base64," + base64.b64encode(_HOOK.encode()).decode(), *args]
    with subprocess.Popen(argv, cwd=root, env={"PATH": "/usr/bin:/bin"}, start_new_session=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        # No child processes allowed. Cap output before buffering, including on timeout.
        timer = threading.Timer(_TIMEOUT, process.kill)
        timer.start()
        try:
            assert process.stdout is not None
            output = process.stdout.read(_MAX_OUTPUT + 1)
            if len(output) > _MAX_OUTPUT:
                process.kill()
                return -1, b""
            return process.wait(), output
        finally:
            timer.cancel()


def _result(verified: bool | None, message: str, command: str = "") -> dict:
    return {"verified": verified, "verify_cmd": command, "verify_output": message}


def _summary(tests: list[str], status: int, output: bytes) -> dict:
    # Neither stderr nor test-authored TAP descriptions are safe to echo into a shared channel.
    command = "node --test " + " ".join(tests)
    if status < 0:
        return _result(False, "隔离测试超时、输出超限或意外中止，请在本机检查。", command)
    matches = re.findall(rb"^# (tests|pass|fail|cancelled|skipped|todo) (\d{1,8})$", output, re.M)
    counts = dict(matches)
    if len(matches) != 6 or len(counts) != 6:
        return _result(False, "没有完整的测试摘要，请检查依赖和测试入口。", command)
    total, passed, failed, cancelled, skipped, todo = (int(counts[name]) for name in
                                                       (b"tests", b"pass", b"fail", b"cancelled", b"skipped", b"todo"))
    if status and (b"ERR_MODULE_NOT_FOUND" in output or b"ERR_UNKNOWN_FILE_EXTENSION" in output):
        return _result(False, MISSING_DEPENDENCY, command)
    if status == 0 and not passed and not failed and not cancelled:
        return _result(None, "所选文件没有实际执行的测试。", command)
    ok = status == 0 and total == passed > 0 and not (failed or cancelled or skipped or todo)
    summary = (f"只读沙箱运行 {len(tests)} 个测试文件，{passed} 项通过，{failed} 项失败，"
               f"{cancelled} 项中止，{skipped + todo} 项跳过。")
    return _result(ok, summary, command)


def verify_delivery(repo_root: str, head: str, base: str) -> dict:
    """Failure to obtain evidence never discards a landed branch or falls back to host execution."""
    try:
        repo = Path(repo_root).resolve()
        changed = personal_git(repo, "--no-replace-objects", "diff", "--no-ext-diff", "--no-textconv",
                               "--name-only", "-z", "--no-renames", base, head, "--").stdout.split("\0")
        if not any(_SOURCE.fullmatch(path) for path in changed):
            return _result(None, "本次改动没有匹配的前端单元测试，请手动验证。")
        if sys.platform != "darwin" or not os.access(_SANDBOX, os.X_OK):
            return _result(None, "当前系统不支持只读隔离测试，请手动验证。")
        node = _node(repo)
        if node is None:
            return _result(None, "未找到可用的本机 Node.js，请手动验证。")
        with tempfile.TemporaryDirectory(prefix="vorto-check-") as folder:
            root = Path(folder).resolve()
            tests = _snapshot(repo, head, changed, root)
            if not tests:
                return _result(None, "没有匹配的独立前端测试或超出自动检查范围，请手动验证。")
            if _run(root, node, ["-e", "process.stdout.write('ready')"]) != (0, b"ready"):
                return _result(None, "无法启动只读测试沙箱，请检查本机 Node.js 版本。")
            return _summary(tests, *_run(root, node, ["--test", "--test-reporter=tap", *tests]))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return _result(None, "无法安全读取提交快照或启动隔离测试，请手动验证。")
