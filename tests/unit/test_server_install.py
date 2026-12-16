"""Execute installer shell functions against isolated processes and service managers."""
import json
import os
import shlex
import shutil
import socketserver
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest


INSTALLER = Path(__file__).resolve().parents[2] / "deploy" / "install.sh"


def _executable(path, body):
    path.write_text(f"#!{sys.executable}\n" + body)
    path.chmod(0o700)


def _home(tmp_path, *, mock_curl=True):
    root = tmp_path / "install"
    commands = tmp_path / "commands"
    commands.mkdir()
    (root / "home").mkdir(parents=True)
    (root / "home" / "data").write_text("before upgrade")
    for version in ("1", "2"):
        target = root / "versions" / version
        (target / "bin").mkdir(parents=True)
        (target / "bin" / "python").symlink_to(sys.executable)
        (target / ".complete").write_text(version)
        _executable(target / "bin" / "vc", """
import json, os, shutil, sys
from pathlib import Path
root = Path(os.environ['INSTALL_ROOT'])
if sys.argv[1] == 'home-backup':
    folder = root / 'backups'
    folder.mkdir(exist_ok=True)
    backup = folder / 'before upgrade'
    shutil.copyfile(root / 'home' / 'data', backup)
    print(json.dumps({'path': str(backup)}))
elif sys.argv[1] == 'home-restore':
    with (root / 'events').open('a') as out:
        out.write('restore\\n')
    if os.environ.get('FAIL_RESTORE'):
        sys.exit(1)
    shutil.copyfile(sys.argv[2], root / 'home' / 'data')
""")
    (root / "current").symlink_to("versions/1")
    _executable(commands / "uname", "print('Linux')\n")
    _executable(commands / "loginctl", "print('yes')\n")
    _executable(commands / "systemctl", """
import os, sys
from pathlib import Path
root = Path(os.environ['INSTALL_ROOT'])
args = sys.argv[1:]
version = (root / 'current').readlink().name
with (root / 'events').open('a') as out:
    out.write(' '.join(args) + ' version=' + version + '\\n')
if 'stop' in args:
    if os.environ.get('FAIL_STOP_' + ('OLD' if version == '1' else 'NEW')):
        sys.exit(1)
elif 'show' in args:
    if 'ActiveState' in args:
        print('active' if os.environ.get('STOP_RETURN_ACTIVE') else 'inactive')
    else:
        print('0')
elif version == '1' and 'restart' in args and os.environ.get('FAIL_OLD_START'):
    sys.exit(1)
elif version == '2':
    operation = os.environ.get('FAIL_OPERATION', 'restart')
    matches = (operation == 'restart' and 'restart' in args or
               operation == 'reload' and 'daemon-reload' in args or
               operation == 'timer' and 'vortoone-backup.timer' in args or
               operation == 'enable' and 'enable' in args and 'vortoone.service' in args)
    if matches:
        (root / 'home' / 'data').write_text('new version touched data')
        sys.exit(1)
""")
    if mock_curl:
        _executable(commands / "curl", """
import json, os, sys
from pathlib import Path
root = Path(os.environ['INSTALL_ROOT'])
version = (root / 'current').readlink().name
if version == '1' and os.environ.get('FAIL_OLD_CHECK'):
    sys.exit(7)
with (root / 'events').open('a') as out:
    out.write('probe ' + sys.argv[-1] + ' version=' + version + '\\n')
print(json.dumps({'version': version}))
""")
    library = tmp_path / "installer-functions.sh"
    # Source the actual functions without invoking the package-download entry point.
    library.write_text(INSTALLER.read_text().rsplit('\nmain "$@"', 1)[0] + "\n")
    env = os.environ.copy()
    env.update(INSTALL_ROOT=str(root), HOME=str(tmp_path / "fake-home"),
               XDG_CONFIG_HOME=str(tmp_path / "fake-config"),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost",
               PATH=str(commands) + os.pathsep + env["PATH"])
    return root, library, env


def _shell(root, library, env, command, *, service=1, port=18888, ready_timeout=10, stop_timeout=5):
    script = f""". {shlex.quote(str(library))}
set -eu
DIR={shlex.quote(str(root))}
TARGET="$DIR/versions/2"
VERSION=2 SERVICE={service} PORT={port} STOP_TIMEOUT={stop_timeout} READY_TIMEOUT={ready_timeout}
{command}
"""
    return subprocess.run(["sh", "-c", script], env=env, capture_output=True,
                          text=True, timeout=20)


@pytest.mark.parametrize("operation", ["restart", "reload", "timer", "enable"])
def test_manager_start_failures_restore_old_version_and_data(tmp_path, operation):
    root, library, env = _home(tmp_path)
    env["FAIL_OPERATION"] = operation
    result = _shell(root, library, env, "upgrade 1")
    assert result.returncode == 1
    assert (root / "current").readlink() == Path("versions/1")
    assert (root / "home" / "data").read_text() == "before upgrade"
    record = json.loads((root / "upgrade.json").read_text())
    assert record["stage"] == "rolled_back" and record["failure_stage"] == "start_failed"
    assert record["ok"] is False and "启动失败" in record["reason"]
    events = (root / "events").read_text()
    assert "restore\n" in events and "restart vortoone.service version=1" in events
    assert "/api/instance version=1" in events


@pytest.mark.parametrize("condition", ["FAIL_STOP_OLD", "STOP_RETURN_ACTIVE"])
def test_upgrade_does_not_backup_or_switch_before_confirmed_stop(tmp_path, condition):
    root, library, env = _home(tmp_path)
    env[condition] = "1"
    result = _shell(root, library, env, "upgrade 1")
    assert result.returncode == 1
    assert (root / "current").readlink() == Path("versions/1")
    assert not (root / "backups").exists()
    assert json.loads((root / "upgrade.json").read_text())["stage"] == "stop_old_failed"


@pytest.mark.parametrize("failure,stage", [
    ("FAIL_STOP_NEW", "rollback_stop_failed"),
    ("FAIL_RESTORE", "rollback_restore_failed"),
])
def test_incomplete_rollback_stays_stopped_and_records_failed_stage(tmp_path, failure, stage):
    root, library, env = _home(tmp_path)
    env[failure] = "1"
    result = _shell(root, library, env, "upgrade 1")
    assert result.returncode == 1
    assert json.loads((root / "upgrade.json").read_text())["stage"] == stage
    assert (root / "home" / "data").read_text() == "new version touched data"
    events = (root / "events").read_text()
    assert "restart vortoone.service version=1" not in events
    assert "已退回" not in result.stdout + result.stderr
    if failure == "FAIL_STOP_NEW":
        assert "restore\n" not in events
        assert (root / "current").readlink() == Path("versions/2")


@pytest.mark.parametrize("failure,stage", [
    ("FAIL_OLD_START", "rollback_start_failed"), ("FAIL_OLD_CHECK", "rollback_check_failed"),
])
def test_old_service_must_restart_and_pass_check_before_claiming_rollback(tmp_path, failure, stage):
    root, library, env = _home(tmp_path)
    env[failure] = "1"
    result = _shell(root, library, env, "upgrade 1", ready_timeout=2)
    assert result.returncode == 1
    assert json.loads((root / "upgrade.json").read_text())["stage"] == stage
    assert (root / "home" / "data").read_text() == "before upgrade"
    assert "已退回" not in result.stdout + result.stderr


@pytest.mark.parametrize("failure", ["server", "backup", "stop", "query"])
def test_launchd_failure_uses_same_safe_rollback_path(tmp_path, failure):
    root, library, env = _home(tmp_path)
    commands = tmp_path / "commands"
    _executable(commands / "uname", "print('Darwin')\n")
    jobs = root / "jobs"
    jobs.mkdir()
    (jobs / "server").touch()
    _executable(commands / "launchctl", """
import os, sys
from pathlib import Path
root = Path(os.environ['INSTALL_ROOT'])
version = (root / 'current').readlink().name
args = sys.argv[1:]
operation = args[0]
name = args[-1].split('/')[-1].removesuffix('.plist').split('.')[-1]
job = root / 'jobs' / name
failure = os.environ['FAIL_LAUNCH']
if operation == 'print':
    if args[1].count('/') == 1:
        print('user domain')
    elif failure == 'query':
        sys.exit(5)
    elif job.exists():
        print('state = waiting')
    else:
        sys.exit(113)
elif operation == 'bootout':
    if failure == 'stop':
        sys.exit(1)
    job.unlink(missing_ok=True)
elif operation == 'bootstrap':
    if version == '2' and failure == name:
        (root / 'home' / 'data').write_text('new version touched data')
        sys.exit(1)
    job.touch()
""")
    env["FAIL_LAUNCH"] = failure
    result = _shell(root, library, env, "upgrade 1")
    assert result.returncode == 1
    assert (root / "current").readlink() == Path("versions/1")
    assert (root / "home" / "data").read_text() == "before upgrade"
    record = json.loads((root / "upgrade.json").read_text())
    assert record["stage"] == ("stop_old_failed" if failure in ("stop", "query") else "rolled_back")
    if failure == "query":
        assert not (root / "backups").exists()
        assert "查询退出码 5" in record["reason"]


@pytest.mark.parametrize("query_status,expected_return", [(113, 0), (5, 1)])
def test_launchd_only_treats_explicit_unregistered_status_as_absent(tmp_path, query_status, expected_return):
    root, library, env = _home(tmp_path)
    _executable(tmp_path / "commands" / "launchctl", f"""
import sys
if sys.argv[1] != 'print':
    raise RuntimeError('must not unload an unverified job')
sys.exit(0 if sys.argv[2].count('/') == 1 else {query_status})
""")
    result = _shell(root, library, env, "if bootout_job com.vorto.vortoone.server; then exit 0; else echo \"$WHY\"; exit 1; fi")
    assert result.returncode == expected_return
    if query_status == 5:
        assert "查询退出码 5" in result.stdout


@pytest.mark.parametrize("ignore_term", [False, True])
def test_background_stop_keeps_pid_when_process_refuses_to_exit(tmp_path, ignore_term):
    root, library, env = _home(tmp_path)
    worker = subprocess.Popen([sys.executable, "-c", f"""
import signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN if {ignore_term!r} else signal.SIG_DFL)
print('ready', flush=True)
time.sleep(60)
"""], stdout=subprocess.PIPE, text=True)
    try:
        assert worker.stdout.readline().strip() == "ready"
        (root / "server.pid").write_text(str(worker.pid))
        result = _shell(root, library, env, "stop_server", service=2,
                        stop_timeout=1 if ignore_term else 5)
        if ignore_term:
            assert result.returncode != 0 and worker.poll() is None
            assert (root / "server.pid").read_text() == str(worker.pid)
        else:
            assert result.returncode == 0
            assert not (root / "server.pid").exists()
            worker.wait(timeout=2)
    finally:
        if worker.poll() is None:
            worker.kill()
        worker.wait()
        worker.stdout.close()


@contextmanager
def _health_server(hang_path, delay_health=0):
    finish = threading.Event()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            path = self.rfile.readline().decode().split()[1]
            if path == hang_path:
                finish.wait(8)
                return
            if path == "/api/health/quick":
                finish.wait(delay_health)
            body = b'{"version":"2"}'
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode()
                             + b"\r\nConnection: close\r\n\r\n" + body)

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True

    with Server(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            finish.set()
            server.shutdown()
            thread.join(timeout=2)


@pytest.mark.parametrize("hang_path,delay_health", [
    ("/api/health/quick", 0), ("/api/instance", 0), ("/api/instance", 1.2),
])
def test_self_check_bounds_silent_health_and_version_requests(tmp_path, hang_path, delay_health):
    if not shutil.which("curl"):
        pytest.skip("curl is required by the installer")
    root, library, env = _home(tmp_path, mock_curl=False)
    with _health_server(hang_path, delay_health) as port:
        started = time.monotonic()
        result = _shell(root, library, env, "if self_check; then exit 0; else echo \"$WHY\"; exit 1; fi",
                        service=0, port=port, ready_timeout=2)
        elapsed = time.monotonic() - started
    assert result.returncode == 1
    assert elapsed < 4.5
    assert "应答" in result.stdout or "版本自检请求" in result.stdout


def test_loopback_self_check_does_not_use_users_http_proxy(tmp_path):
    if not shutil.which("curl"):
        pytest.skip("curl is required by the installer")
    root, library, env = _home(tmp_path, mock_curl=False)
    env.update(NO_PROXY="", no_proxy="", http_proxy="http://127.0.0.1:1",
               ALL_PROXY="http://127.0.0.1:1", all_proxy="http://127.0.0.1:1")
    with _health_server("") as port:
        result = _shell(root, library, env, "self_check", service=0, port=port)
    assert result.returncode == 0, result.stdout + result.stderr


def test_fresh_server_env_runs_routines_by_default(tmp_path):
    """常开的电脑装好就跑例行工作；心跳要额度，留给用户自己开。"""
    root, library, env = _home(tmp_path)
    seen = tmp_path / "service-env.json"
    _executable(root / "versions" / "1" / "bin" / "vc", f"""
import json, os, sys
keys = ('VORTOONE_CRON', 'VORTOONE_HEARTBEAT', 'VORTOONE_API_TOKEN', 'VORTOONE_WORKSPACE_SCOPE')
with open({str(seen)!r}, 'w') as out:
    json.dump({{'argv': sys.argv[1:], 'env': {{k: os.environ.get(k) for k in keys}}}}, out)
""")
    env.pop("VORTOONE_CRON", None)
    env.pop("VORTOONE_HEARTBEAT", None)
    env["VORTOONE_WORKSPACE_SCOPE"] = "project"          # 调用方环境里带着别的范围也不算数
    result = _shell(root, library, env, 'write_server_env\nwrite_scripts\nsh "$DIR/run.sh"')
    assert result.returncode == 0, result.stdout + result.stderr
    assert oct((root / "server.env").stat().st_mode & 0o777) == "0o600"
    started = json.loads(seen.read_text())
    assert started["argv"][0] == "server"
    assert started["env"]["VORTOONE_CRON"] == "1"
    assert started["env"]["VORTOONE_HEARTBEAT"] == "0"
    assert len(started["env"]["VORTOONE_API_TOKEN"]) == 64
    # 团队工作空间按通用范围跑，和 Desktop 一样：不然 agent 派活、频道接续和话题目标都没有执行池
    assert started["env"]["VORTOONE_WORKSPACE_SCOPE"] == "general"



@pytest.mark.parametrize("own", [None, "/srv/keys/vortoone.key"])
def test_the_service_keeps_its_master_key_outside_the_home(tmp_path, own):
    """凭据加密的主密钥在家目录外（docs/CREDENTIAL_ENCRYPTION.md）：默认 <安装目录>/master.key，不在家里、
    不进家备份；server.env 里自己指定了位置的照它。升级时 run.sh 重写，老安装也就有了。"""
    root, library, env = _home(tmp_path)
    seen = tmp_path / "service-env.json"
    _executable(root / "versions" / "1" / "bin" / "vc", f"""
import json, os
with open({str(seen)!r}, 'w') as out:
    json.dump({{'key': os.environ.get('VORTOONE_MASTER_KEY_FILE'), 'cwd': os.getcwd()}}, out)
""")
    env.pop("VORTOONE_MASTER_KEY_FILE", None)
    script = 'write_server_env\n'
    if own:
        script += f'echo "VORTOONE_MASTER_KEY_FILE={own}" >> "$DIR/server.env"\n'
    result = _shell(root, library, env, script + 'write_scripts\nsh "$DIR/run.sh"')
    assert result.returncode == 0, result.stdout + result.stderr
    started = json.loads(seen.read_text())
    assert started["key"] == (own or str(root / "master.key"))
    assert not Path(started["key"]).resolve().is_relative_to(Path(started["cwd"]).resolve())

# ── 别的设备怎么连进来：--tailscale / --domain ──

_FAKE_TAILSCALE = """
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ['TS_LOG'], 'a') as out:
    out.write(' '.join(args) + '\\n')
mode = os.environ.get('TS_MODE', 'ok')
if args[:2] == ['status', '--json']:
    running = mode != 'offline'
    print(json.dumps({'BackendState': 'Running' if running else 'NeedsLogin',
                      'Self': {'DNSName': 'Box.tail1.ts.net.' if running else ''}}))
elif args[:3] == ['serve', 'status', '--json']:
    print(os.environ.get('TS_SERVE', '{}'))
elif args[:2] == ['serve', '--bg']:
    if mode == 'approve':
        print('Serve is not enabled on your tailnet. To enable, visit:', flush=True)
        print('', flush=True)
        print('         https://login.tailscale.com/f/serve?node=abc123', flush=True)
        time.sleep(2)
    elif mode == 'denied':
        print('Access denied: serve config denied', file=sys.stderr)
        sys.exit(1)
"""


def _access_home(tmp_path, *, tailscale=True, mode="ok", serve=None):
    root, library, env = _home(tmp_path)
    commands = tmp_path / "commands"
    if tailscale:
        _executable(commands / "tailscale", _FAKE_TAILSCALE)
    # 只留桩命令和系统工具：本机真装的 Tailscale 不能混进来
    env.update(PATH=f"{commands}{os.pathsep}/usr/bin{os.pathsep}/bin",
               TS_LOG=str(tmp_path / "tailscale.log"), TS_MODE=mode)
    if serve is not None:
        env["TS_SERVE"] = json.dumps(serve)
    return root, library, env


def _share(root, library, env):
    return _shell(root, library, env, 'TS_APP=/nonexistent\nwrite_server_env\n'
                  'if tailscale_share; then echo "SHARED=$SHARED"; else echo "WHY=$WHY"; exit 3; fi')


def _public_url(root):
    lines = (root / "server.env").read_text().splitlines()
    return [line.split("=", 1)[1] for line in lines if line.startswith("VORTOONE_PUBLIC_URL=")]


@pytest.mark.parametrize("serve,port", [
    (None, 443),
    ({"Web": {"box.tail1.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:18888"}}}}}, 443),
    ({"Web": {"box.tail1.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}, 8443),
    ({"TCP": {"443": {"HTTPS": True}}}, 8443),
])
def test_tailscale_share_writes_the_tailnet_address(tmp_path, serve, port):
    root, library, env = _access_home(tmp_path, serve=serve)
    result = _share(root, library, env)
    assert result.returncode == 0, result.stdout + result.stderr
    expected = "https://box.tail1.ts.net" + ("" if port == 443 else f":{port}")
    assert f"SHARED={expected}" in result.stdout
    assert _public_url(root) == [expected]
    assert oct((root / "server.env").stat().st_mode & 0o777) == "0o600"
    calls = (tmp_path / "tailscale.log").read_text()
    assert f"serve --bg --https={port} http://127.0.0.1:18888" in calls


def test_tailscale_share_relays_the_https_approval_page_and_waits(tmp_path):
    root, library, env = _access_home(tmp_path, mode="approve")
    result = _share(root, library, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "https://login.tailscale.com/f/serve?node=abc123" in result.stdout
    assert _public_url(root) == ["https://box.tail1.ts.net"]


@pytest.mark.parametrize("tailscale,mode,why", [
    (False, "ok", "https://tailscale.com/download"),
    (True, "offline", "没连上"),
    (True, "denied", "--operator="),
])
def test_tailscale_share_explains_what_to_do_and_leaves_the_address_alone(tmp_path, tailscale, mode, why):
    root, library, env = _access_home(tmp_path, tailscale=tailscale, mode=mode)
    result = _share(root, library, env)
    assert result.returncode == 3, result.stdout + result.stderr
    assert why in result.stdout
    assert _public_url(root) == [""]


def test_domain_writes_the_address_and_a_caddy_config(tmp_path):
    root, library, env = _access_home(tmp_path, tailscale=False)
    result = _shell(root, library, env, "write_server_env\nDOMAIN=chat.example.com\nuse_domain\naccess_help")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _public_url(root) == ["https://chat.example.com"]
    caddy = (root / "Caddyfile").read_text()
    assert "chat.example.com {" in caddy
    assert "reverse_proxy 127.0.0.1:18888" in caddy
    assert "caddyserver.com" in result.stdout


@pytest.mark.parametrize("domain,ok", [
    ("chat.example.com", True), ("a-b.example.co", True),
    ("localhost", False), ("-bad.example.com", False), ("bad-.example.com", False),
    ("a..b.com", False), ("chat.example.com/path", False), ("x" * 64 + ".com", False), ("", False),
])
def test_domain_check(tmp_path, domain, ok):
    root, library, env = _home(tmp_path)
    result = _shell(root, library, env, f"domain_ok {shlex.quote(domain)}")
    assert (result.returncode == 0) is ok


def test_without_remote_access_the_installer_suggests_both_ways(tmp_path):
    root, library, env = _access_home(tmp_path, tailscale=False)
    result = _shell(root, library, env, "TS_APP=/nonexistent\nwrite_server_env\naccess_help")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "https://tailscale.com/download" in result.stdout
    assert "--tailscale" in result.stdout and "--domain" in result.stdout


@pytest.mark.parametrize("args,message", [
    (["--tailscale", "--domain", "chat.example.com"], "只能选一个"),
    (["--domain", "chat.example.com", "--tailscale"], "只能选一个"),
    (["--domain", "not a domain"], "域名不对"),
])
def test_access_options_are_checked_before_anything_happens(tmp_path, args, message):
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    result = subprocess.run(["sh", str(INSTALLER), *args, "--plan"], env=env,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert message in result.stderr
    assert not (tmp_path / ".local").exists()
