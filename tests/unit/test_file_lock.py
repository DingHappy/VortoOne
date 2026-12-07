"""跨进程独占文件锁，和「服务在没有 fcntl 的系统（Windows）上也能起来」。"""
import subprocess
import sys
import textwrap
import time
from pathlib import Path

from src.utils.file_lock import exclusive_file_lock

ROOT = Path(__file__).resolve().parents[2]


def test_server_imports_where_posix_only_modules_do_not_exist():
    # Windows 上没有这些模块：服务启动时导入的任何模块都不能在顶层直接导入它们
    code = textwrap.dedent("""
        import sys
        for name in ("fcntl", "pwd", "grp", "termios", "resource"):
            sys.modules[name] = None
        import src.web.server, src.web.mobile_server, src.runtime_entry
        print("ok")
    """)
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().endswith("ok")


def test_lock_blocks_another_process_until_released(tmp_path):
    lock = tmp_path / "store.lock"
    marks = tmp_path / "marks"
    waiter = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import time
        from src.utils.file_lock import exclusive_file_lock
        with exclusive_file_lock({str(lock)!r}):
            open({str(marks)!r}, "a").write("got %f\\n" % time.time())
    """)], cwd=ROOT)
    with exclusive_file_lock(lock):
        time.sleep(1.0)                     # 子进程这时应该在等
        assert not marks.exists()
        released = time.time()
    assert waiter.wait(timeout=30) == 0
    got = float(marks.read_text().split()[1])
    assert got >= released


def test_lock_creates_the_file_and_can_be_taken_again(tmp_path):
    lock = tmp_path / "nested" / "x.lock"
    lock.parent.mkdir()
    with exclusive_file_lock(lock):
        assert lock.exists()
    with exclusive_file_lock(lock):
        pass
