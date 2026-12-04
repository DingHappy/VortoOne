"""Private archives of regular home files that never replace an existing destination."""
from __future__ import annotations

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import shutil
import tarfile
import tempfile


@contextmanager
def private_archive(target: Path):
    if os.path.lexists(target):
        raise FileExistsError(target)
    descriptor, name = tempfile.mkstemp(prefix=".vortoone-", suffix=".part", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w+b") as output:
            if os.name != "nt":
                os.fchmod(output.fileno(), 0o600)
            yield output
            output.flush()
            os.fsync(output.fileno())
        if os.name == "nt":
            os.rename(temporary, target)  # Windows rename refuses an existing destination.
        else:
            try:
                os.link(temporary, target)
            except OSError as error:
                if error.errno not in {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}:
                    raise
                # Removable filesystems may not support hard links. Exclusively create the target.
                descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(descriptor, "wb") as output, temporary.open("rb") as source:
                        os.fchmod(output.fileno(), 0o600)
                        shutil.copyfileobj(source, output, length=1024 * 1024)
                        output.flush()
                        os.fsync(output.fileno())
                except BaseException:
                    target.unlink(missing_ok=True)
                    raise
    finally:
        temporary.unlink(missing_ok=True)


def add_regular_file(archive: tarfile.TarFile, path: Path, name: str) -> None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        info = archive.gettarinfo(fileobj=source, arcname=name)
        if info is None or not info.isfile():
            raise ValueError(f"不是普通的归档文件：{name[:120]}")
        info.mode = 0o600
        archive.addfile(info, source)
