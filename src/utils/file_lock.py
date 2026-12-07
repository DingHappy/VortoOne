"""跨进程独占文件锁：POSIX 用 flock，Windows 用 msvcrt 锁文件的第一个字节。

`fcntl` 在 Windows 上不存在：模块顶层 `import fcntl` 会让 Windows 版 Desktop 的内置服务一启动就崩
（ModuleNotFoundError）。要锁一个文件的地方用这里的 `exclusive_file_lock`，别再各自导入 fcntl。
"""
from __future__ import annotations

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import sys
from typing import Iterator, Union

# msvcrt.LK_LOCK 自己重试约 10 秒后才报这两种错：表示还被别的进程占着，接着等（和 flock 的阻塞语义一致）。
_WINDOWS_BUSY = {getattr(errno, "EDEADLOCK", errno.EDEADLK), errno.EDEADLK, errno.EACCES}


@contextmanager
def exclusive_file_lock(path: Union[str, Path]) -> Iterator[None]:
    """拿到 `path` 上的独占锁再进入，等到别的进程放开为止；退出时放开。锁文件不存在就建一个。"""
    with open(path, "a+b") as handle:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:          # 锁住的那个字节要真的存在
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError as error:
                    if error.errno not in _WINDOWS_BUSY:
                        raise
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
