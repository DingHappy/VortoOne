"""个人工具聚合空间底层 PTY 子进程运行器（ADR-043 Phase 1 PR-2）。

分层与安全边界（由 ``tests/unit/test_layering.py`` 钉住）：
- 仅依赖标准库与 ``src.sandbox.policy``，绝不导入 ``workflow`` / ``gateway`` / ``scheduling`` / ``web`` / ``im``。
- 宿主机命令执行唯一经由 ``src.sandbox.policy.shell_enabled()`` 判定（fail-closed）。
- 子进程环境变量一律通过 ``src.sandbox.policy.child_env()`` 剥离 VortoOne 操作密钥。
- 支持 OS 沙箱包装（Seatbelt / bubblewrap）、终端尺寸调整（TIOCSWINSZ）、进程组中断（SIGINT）
  与确定性进程组终止（SIGTERM → 超时 SIGKILL），防止孤儿进程泄漏。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
from typing import Awaitable, Callable, Mapping, Optional, Sequence

from src.sandbox import policy as sandbox_policy

try:
    import fcntl
    import pty
    import termios

    _POSIX_PTY = True
except ImportError:  # pragma: no cover - Windows fallback
    _POSIX_PTY = False

PtyOutputCallback = Callable[[bytes], Awaitable[None] | None]


class PtyError(RuntimeError):
    """PTY 进程创建、写入或沙箱策略错误。"""


class PtyDisabledError(PtyError):
    """宿主机命令执行开关关闭或沙箱策略拒绝执行。"""


@dataclass(frozen=True)
class PtySpawnConfig:
    argv: tuple[str, ...]
    cwd: str
    cols: int = 120
    rows: int = 36
    require_isolation: bool = False
    use_sandbox: bool = True
    extra_env: Mapping[str, str] | None = None


def _build_env(extra_env: Optional[Mapping[str, str]]) -> dict[str, str]:
    env = sandbox_policy.child_env()
    env.setdefault("TERM", "xterm-256color")
    env.setdefault("COLORTERM", "truecolor")
    if extra_env:
        for key, value in extra_env.items():
            # 额外注入的环境也不能把已剥离的 VortoOne 宿主机密钥放回去
            if not sandbox_policy.is_stripped_env(key):
                env[str(key)] = str(value)
    return env


def _set_winsize(fd: int, cols: int, rows: int) -> None:
    if not _POSIX_PTY:
        return
    c = max(20, min(int(cols), 500))
    r = max(5, min(int(rows), 200))
    packed = struct.pack("HHHH", r, c, 0, 0)
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, packed)
    except OSError:
        pass


class PtyProcess:
    """运行中的 PTY 子进程句柄，支持异步字节流回调、写入、改尺寸、中断与清理。"""

    def __init__(
        self,
        *,
        proc: subprocess.Popen[bytes],
        master_fd: Optional[int],
        argv: tuple[str, ...],
        cwd: str,
        isolated: bool,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> None:
        self._proc = proc
        self._master_fd = master_fd
        self.argv = argv
        self.cwd = cwd
        self.isolated = isolated
        self._on_output = on_output
        self._closed = False
        self._exit_code: Optional[int] = None
        self._done = asyncio.Event()
        self._reader_task: Optional[asyncio.Task[None]] = None
        self._loop = asyncio.get_running_loop()

    @property
    def pid(self) -> int:
        return int(self._proc.pid)

    @property
    def returncode(self) -> Optional[int]:
        if self._exit_code is not None:
            return self._exit_code
        return self._proc.poll()

    @property
    def running(self) -> bool:
        return self.returncode is None and not self._closed

    def start_reading(self) -> None:
        if self._reader_task is None:
            self._reader_task = self._loop.create_task(self._pump())

    async def _emit(self, chunk: bytes) -> None:
        if not chunk or self._on_output is None:
            return
        res = self._on_output(chunk)
        if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
            await res

    async def _pump(self) -> None:
        try:
            if self._master_fd is not None:
                await self._pump_posix_fd(self._master_fd)
            else:
                await self._pump_pipe()
        finally:
            self._exit_code = await asyncio.to_thread(self._proc.wait)
            self._close_fd()
            self._done.set()

    async def _pump_posix_fd(self, fd: int) -> None:
        os.set_blocking(fd, False)
        queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue(maxsize=256)

        def _on_readable() -> None:
            try:
                data = os.read(fd, 8192)
            except BlockingIOError:
                return
            except OSError:
                data = b""
            if not data:
                self._loop.remove_reader(fd)
            # 高频刷屏时丢弃最旧一块，结束标记也必须能入队，否则回收会卡住。
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(data or None)

        self._loop.add_reader(fd, _on_readable)
        try:
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                await self._emit(chunk)
        finally:
            try:
                self._loop.remove_reader(fd)
            except Exception:
                pass

    async def _pump_pipe(self) -> None:
        stdout = self._proc.stdout
        if stdout is None:
            return
        while True:
            data = await asyncio.to_thread(stdout.read, 4096)
            if not data:
                break
            await self._emit(data)

    def _close_fd(self) -> None:
        if self._master_fd is not None:
            fd = self._master_fd
            self._master_fd = None
            try:
                os.close(fd)
            except OSError:
                pass
        if self._proc.stdin is not None:
            try:
                self._proc.stdin.close()
            except OSError:
                pass
        if self._proc.stdout is not None:
            try:
                self._proc.stdout.close()
            except OSError:
                pass

    async def write(self, data: bytes) -> None:
        if self._closed or self.returncode is not None:
            raise PtyError("终端进程已结束，无法写入输入")
        if not data:
            return
        if self._master_fd is not None:
            fd = self._master_fd
            await asyncio.to_thread(os.write, fd, data)
            return
        if self._proc.stdin is not None:
            stdin = self._proc.stdin

            def _write_pipe() -> None:
                stdin.write(data)
                stdin.flush()

            await asyncio.to_thread(_write_pipe)
            return
        raise PtyError("当前终端句柄不支持输入写入")

    def resize(self, cols: int, rows: int) -> None:
        if self._master_fd is not None and not self._closed:
            _set_winsize(self._master_fd, cols, rows)
            if sys.platform != "win32" and self._proc.poll() is None:
                try:
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGWINCH)
                except OSError:
                    pass

    def interrupt(self) -> None:
        """向子进程组发送 SIGINT（等价终端 Ctrl-C）。"""
        if self._proc.poll() is not None:
            return
        if sys.platform != "win32":
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGINT)
                return
            except OSError:
                pass
        try:
            self._proc.send_signal(signal.SIGINT)
        except OSError:
            pass

    async def terminate(self, *, grace_seconds: float = 2.0) -> int:
        """优雅终止子进程组，超时强杀 SIGKILL，避免孤儿进程残留。"""
        self._closed = True
        if self._done.is_set():
            return await self.wait()
        # start_new_session=True 保证组号就是初始 PID。组长可能已被回收，
        # 但后代仍持有 PTY，从已退出的组长查询 getpgid 会漏掉整个进程组。
        if _POSIX_PTY:
            try:
                os.killpg(self.pid, signal.SIGTERM)
            except OSError:
                self._proc.terminate()
        else:
            self._proc.terminate()
        try:
            return await asyncio.wait_for(self.wait(), timeout=max(0.2, grace_seconds))
        except asyncio.TimeoutError:
            if _POSIX_PTY:
                try:
                    os.killpg(self.pid, signal.SIGKILL)
                except OSError:
                    self._proc.kill()
            else:
                self._proc.kill()
            return await self.wait()

    async def wait(self) -> int:
        await self._done.wait()
        return int(self._exit_code if self._exit_code is not None else -1)


async def spawn_pty(
    config: PtySpawnConfig,
    *,
    on_output: Optional[PtyOutputCallback] = None,
) -> PtyProcess:
    """在统一安全闸与 OS 沙箱约束下启动一个 PTY 子进程。"""
    if not sandbox_policy.shell_enabled():
        raise PtyDisabledError("宿主机命令执行开关未开启（VORTOONE_ENABLE_SHELL=1 后可用）")
    if not config.argv:
        raise PtyError("启动命令不能为空")
    cwd_path = Path(config.cwd).resolve()
    if not cwd_path.is_dir():
        raise PtyError(f"工作目录不存在：{cwd_path}")

    decision = sandbox_policy.resolve_sandbox(require_isolation=config.require_isolation)
    if not decision.allowed:
        raise PtyDisabledError(decision.reason)

    use_isolated = bool(config.use_sandbox and decision.isolated and decision.backend)
    final_argv: Sequence[str] = (
        sandbox_policy.sandboxed_exec_argv(str(cwd_path), config.argv, backend=decision.backend)
        if use_isolated
        else config.argv
    )
    env = _build_env(config.extra_env)

    if _POSIX_PTY:
        master_fd, slave_fd = pty.openpty()
        _set_winsize(slave_fd, config.cols, config.rows)
        try:
            proc = subprocess.Popen(
                list(final_argv),
                cwd=str(cwd_path),
                env=env,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                start_new_session=True,
                close_fds=True,
            )
        except Exception:
            os.close(master_fd)
            os.close(slave_fd)
            raise
        os.close(slave_fd)
        handle = PtyProcess(
            proc=proc,
            master_fd=master_fd,
            argv=tuple(final_argv),
            cwd=str(cwd_path),
            isolated=use_isolated,
            on_output=on_output,
        )
        handle.start_reading()
        return handle

    # 非 POSIX 退化路径（如 Windows 无 ConPTY 时）
    proc = subprocess.Popen(
        list(final_argv),
        cwd=str(cwd_path),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        close_fds=True,
    )
    handle = PtyProcess(
        proc=proc,
        master_fd=None,
        argv=tuple(final_argv),
        cwd=str(cwd_path),
        isolated=use_isolated,
        on_output=on_output,
    )
    handle.start_reading()
    return handle


StructuredLineCallback = Callable[[str], Awaitable[None] | None]


class StructuredProcess:
    """管道化非交互子进程句柄（专供 CLI JSONL 流式回合，避免 PTY 120 列折行破坏长 JSON 行）。"""

    def __init__(
        self,
        *,
        proc: asyncio.subprocess.Process,
        argv: tuple[str, ...],
        cwd: str,
        isolated: bool,
    ) -> None:
        self._proc = proc
        self.argv = argv
        self.cwd = cwd
        self.isolated = isolated

    @property
    def pid(self) -> int:
        return int(self._proc.pid or 0)

    @property
    def returncode(self) -> Optional[int]:
        return self._proc.returncode

    async def stream_lines(
        self,
        *,
        on_stdout_line: Optional[StructuredLineCallback] = None,
        on_stderr_line: Optional[StructuredLineCallback] = None,
        on_raw_chunk: Optional[PtyOutputCallback] = None,
    ) -> int:
        async def _emit_line(cb: Optional[StructuredLineCallback], line: str) -> None:
            if cb is None:
                return
            res = cb(line)
            if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
                await res

        async def _emit_raw(chunk: bytes) -> None:
            if not chunk or on_raw_chunk is None:
                return
            res = on_raw_chunk(chunk)
            if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
                await res

        async def _drain(
            stream: Optional[asyncio.StreamReader],
            cb: Optional[StructuredLineCallback],
        ) -> None:
            if stream is None:
                return
            while True:
                raw = await stream.readline()
                if not raw:
                    break
                await _emit_raw(raw)
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                await _emit_line(cb, text)

        await asyncio.gather(
            _drain(self._proc.stdout, on_stdout_line),
            _drain(self._proc.stderr, on_stderr_line),
        )
        return int(await self._proc.wait())

    async def terminate(self, *, grace_seconds: float = 2.0) -> int:
        if self._proc.returncode is None:
            if sys.platform != "win32" and self._proc.pid:
                try:
                    os.killpg(self._proc.pid, signal.SIGTERM)
                except OSError:
                    self._proc.terminate()
            else:
                self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=max(0.2, grace_seconds))
            except asyncio.TimeoutError:
                if sys.platform != "win32" and self._proc.pid:
                    try:
                        os.killpg(self._proc.pid, signal.SIGKILL)
                    except OSError:
                        self._proc.kill()
                else:
                    self._proc.kill()
                await self._proc.wait()
        return int(self._proc.returncode if self._proc.returncode is not None else -1)


async def spawn_structured_process(config: PtySpawnConfig) -> StructuredProcess:
    """在统一安全闸与 OS 沙箱约束下启动管道化 CLI 进程（4MB 行缓冲，不折行、不注入控制符）。"""
    if not sandbox_policy.shell_enabled():
        raise PtyDisabledError("宿主机命令执行开关未开启（VORTOONE_ENABLE_SHELL=1 后可用）")
    if not config.argv:
        raise PtyError("启动命令不能为空")
    cwd_path = Path(config.cwd).resolve()
    if not cwd_path.is_dir():
        raise PtyError(f"工作目录不存在：{cwd_path}")

    decision = sandbox_policy.resolve_sandbox(require_isolation=config.require_isolation)
    if not decision.allowed:
        raise PtyDisabledError(decision.reason)

    use_isolated = bool(config.use_sandbox and decision.isolated and decision.backend)
    final_argv: Sequence[str] = (
        sandbox_policy.sandboxed_exec_argv(str(cwd_path), config.argv, backend=decision.backend)
        if use_isolated
        else config.argv
    )
    env = _build_env(config.extra_env)
    proc = await asyncio.create_subprocess_exec(
        *final_argv,
        cwd=str(cwd_path),
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=4 * 1024 * 1024,
        start_new_session=(sys.platform != "win32"),
    )
    return StructuredProcess(
        proc=proc,
        argv=tuple(final_argv),
        cwd=str(cwd_path),
        isolated=use_isolated,
    )
