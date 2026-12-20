"""个人 Mac / NAT 内网远程访问配置与受控隧道管理（ADR-036 / P1 #5）。

零带宽成本设计：
- 团队 VPS 场景直接使用公网 HTTPS 域名；
- 个人 Mac / Mac mini 内网场景支持三种零官方带宽中转方式：
  1. ``cloudflare``：托管本机已安装的 ``cloudflared``（Quick Tunnel 零配置秒开，或 Named Tunnel 绑定自有域名）；
  2. ``tailscale``：自动检测或手填 Tailscale Funnel HTTPS 域名（``https://<host>.ts.net``）；
  3. ``custom``：自建反代（Caddy / Nginx / FRP）HTTPS 入口。

安全边界：
- 仅接受公开可路由的 HTTPS origin（拒绝明文 HTTP、回环地址、内网/未指定 IP、凭据或路径）；
- 托管 ``cloudflared`` 时严格只转发到本机 ``http://127.0.0.1:<port>``，禁用 ``shell=True``，Named Tunnel
  令牌仅以 0600 落盘并通过子进程环境变量传入（绝不出现在命令行参数、接口回显或日志中）；
- 本模块不导入 ``src.web`` / ``src.llm``，可供主服务与独立手机网关安全共享。
"""
from __future__ import annotations

import contextlib
from contextlib import contextmanager
from datetime import datetime, timezone
from ipaddress import IPv6Address, ip_address
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, Iterator, Literal, Optional
from urllib.parse import urlsplit

from src.gateway.account_access import account_origin
from src.utils.state_dir import state_dir
from src.utils.file_lock import exclusive_file_lock

logger = logging.getLogger(__name__)

RemoteAccessMode = Literal["off", "custom", "tailscale", "cloudflare"]
_MODES = frozenset({"off", "custom", "tailscale", "cloudflare"})
_STORE_LOCK = threading.RLock()
_RUNNER_LOCK = threading.RLock()
_QUICK_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com\b")
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def preview_hostname(host: str) -> bool:
    """An isolated local DDNS experiment must never become a shareable address."""
    return ("." + host.lower().rstrip(".")).endswith(".home.vortoone.test")


def validate_public_https_origin(raw: str) -> str:
    """校验公开 HTTPS origin：禁止明文 HTTP、回环、本地域名、私网/未指定 IP、凭据与路径。"""
    cleaned = str(raw or "").strip().rstrip("/")
    if not cleaned or len(cleaned) > 300:
        raise ValueError("远程访问地址不能为空，且须为合法的 HTTPS 地址")
    try:
        origin = account_origin(cleaned)
    except ValueError:
        raise ValueError("远程访问地址必须是完整的 HTTPS 地址（例如 https://home.example.com）") from None
    parts = urlsplit(origin)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("远程访问地址必须使用 HTTPS")
    host = parts.hostname.lower().rstrip(".")
    if preview_hostname(host):
        raise ValueError("本机体验域名不能用于对外邀请")
    try:
        addr = ip_address(host)
    except ValueError:
        if host in {"localhost", "local"} or host.endswith((".localhost", ".local", ".internal", ".lan")):
            raise ValueError("远程访问地址不能是本机或局域网域名")
        if "." not in host or not all(_LABEL_RE.fullmatch(label) for label in host.split(".")):
            raise ValueError("远程访问域名格式无效")
    else:
        if isinstance(addr, IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        if addr.is_loopback or addr.is_unspecified or addr.is_private or addr.is_link_local:
            raise ValueError("远程访问地址不能是本机或内网 IP")
    return origin


class RemoteAccessStore:
    """持久化当前 Home 的远程访问模式、公网 HTTPS 地址与可选 Cloudflare Named Tunnel 令牌（0600）。"""

    def __init__(self, root: str) -> None:
        self.root = str(Path(root).resolve())
        self._dir = state_dir(self.root) / "mobile-v2"
        self._path = self._dir / "remote_access.json"
        self._token_path = self._dir / "cloudflare_tunnel.token"
        self._lock_path = self._dir / ".remote_access.lock"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self._dir, 0o700)
        with _STORE_LOCK:
            with exclusive_file_lock(self._lock_path):
                yield

    def _atomic_write(self, path: Path, content: str) -> None:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=str(self._dir))
        try:
            os.chmod(tmp, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def read(self) -> Dict[str, Any]:
        if not self._path.exists() and not self._token_path.exists():
            return {
                "schema_version": 1,
                "mode": "off",
                "sync_directory": True,
                "public_origin": "",
                "has_cloudflare_token": False,
                "updated_at": None,
            }
        with self._locked():
            data: Dict[str, Any] = {}
            if self._path.exists():
                try:
                    parsed = json.loads(self._path.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict):
                        data = parsed
                except (OSError, ValueError):
                    data = {}
            mode = str(data.get("mode") or "off").strip().lower()
            if mode not in _MODES:
                mode = "off"
            public_origin = str(data.get("public_origin") or "").strip().rstrip("/")
            if public_origin:
                try:
                    public_origin = validate_public_https_origin(public_origin)
                except ValueError:
                    public_origin = ""
            has_token = self._token_path.exists() and self._token_path.stat().st_size > 0
            return {
                "schema_version": 1,
                "mode": mode,
                "sync_directory": data.get("sync_directory", True) is True,
                "public_origin": public_origin,
                "has_cloudflare_token": has_token,
                "updated_at": data.get("updated_at"),
            }

    def save(
        self,
        *,
        mode: RemoteAccessMode,
        public_origin: str = "",
        cloudflare_token: Optional[str] = None,
        clear_cloudflare_token: bool = False,
        sync_directory: bool | None = None,
    ) -> Dict[str, Any]:
        clean_mode = str(mode or "off").strip().lower()
        if clean_mode not in _MODES:
            raise ValueError("不支持的远程访问模式")
        clean_origin = ""
        if clean_mode in {"custom", "tailscale"}:
            clean_origin = validate_public_https_origin(public_origin)
        elif clean_mode == "cloudflare" and str(public_origin or "").strip():
            clean_origin = validate_public_https_origin(public_origin)

        with self._locked():
            # Older clients must not silently re-enable an existing binding.
            if sync_directory is None:
                sync_directory = self._directory_enabled()
            if clear_cloudflare_token:
                with contextlib.suppress(OSError):
                    self._token_path.unlink()
            elif cloudflare_token is not None:
                tok = str(cloudflare_token).strip()
                if tok:
                    if len(tok) < 16 or len(tok) > 2048 or any(ch.isspace() for ch in tok):
                        raise ValueError("Cloudflare Tunnel 令牌格式无效")
                    self._atomic_write(self._token_path, tok)

            record = {
                "schema_version": 1,
                "mode": clean_mode,
                "sync_directory": sync_directory,
                "public_origin": clean_origin,
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            self._atomic_write(self._path, json.dumps(record, ensure_ascii=False, indent=2))
            has_token = self._token_path.exists() and self._token_path.stat().st_size > 0
            return {**record, "has_cloudflare_token": has_token}

    def _directory_enabled(self) -> bool:
        # Atomic replacement guarantees a complete snapshot for background tasks.
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return isinstance(data, dict) and data.get("sync_directory", True) is True
        except FileNotFoundError:
            return True
        except (OSError, ValueError):
            return False

    def read_cloudflare_token(self) -> str:
        with self._locked():
            if not self._token_path.exists() or self._token_path.is_symlink():
                return ""
            try:
                return self._token_path.read_text(encoding="utf-8").strip()
            except OSError:
                return ""


def directory_sync_enabled(root: str) -> bool:
    """Honor the opt-out even when a platform token comes from the environment."""
    return RemoteAccessStore(root)._directory_enabled()


def detect_remote_tools(*, probe_tailscale: bool = True) -> Dict[str, Any]:
    """检测本机是否安装了 cloudflared / tailscale，并按需读取 Tailscale MagicDNS 主机名。"""
    cf_bin = shutil.which("cloudflared")
    ts_bin = shutil.which("tailscale")
    ts_origin: Optional[str] = None
    if ts_bin and probe_tailscale:
        try:
            proc = subprocess.run(
                [ts_bin, "status", "--json"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                info = json.loads(proc.stdout)
                self_node = info.get("Self") if isinstance(info, dict) else None
                dns_name = str((self_node or {}).get("DNSName") or "").strip().rstrip(".")
                if dns_name and "." in dns_name:
                    candidate = f"https://{dns_name}"
                    try:
                        ts_origin = validate_public_https_origin(candidate)
                    except ValueError:
                        ts_origin = None
        except (OSError, ValueError, subprocess.SubprocessError):
            ts_origin = None
    return {
        "cloudflared": bool(cf_bin),
        "tailscale": bool(ts_bin),
        "tailscaleOrigin": ts_origin,
    }


class ManagedTunnelRunner:
    """单个 Home 的受控 Cloudflare Tunnel 进程管理器（只允许指向本机回环端口）。"""

    def __init__(self, root: str) -> None:
        self.root = str(Path(root).resolve())
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._status: str = "stopped"
        self._live_url: Optional[str] = None
        self._error: Optional[str] = None
        self._reader: Optional[threading.Thread] = None

    def status(self) -> Dict[str, Any]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is not None:
                code = self._proc.returncode
                self._proc = None
                if self._status == "running":
                    self._status = "error" if code not in (0, None) else "stopped"
                    if code not in (0, None) and not self._error:
                        self._error = f"cloudflared 意外退出（退出码 {code}）"
                    self._live_url = None
            return {
                "running": self._proc is not None and self._proc.poll() is None,
                "status": self._status,
                "url": self._live_url,
                "error": self._error,
            }

    def start_cloudflare(
        self,
        *,
        local_port: int,
        tunnel_token: str = "",
        named_origin: str = "",
        startup_timeout: float = 15.0,
    ) -> Dict[str, Any]:
        if type(local_port) is not int or not (1 <= local_port <= 65535):
            raise ValueError("本地监听端口无效")
        cf_bin = shutil.which("cloudflared")
        if not cf_bin:
            raise RuntimeError("本机尚未安装 cloudflared（macOS 可运行 brew install cloudflared）")

        self.stop()
        use_named = bool(tunnel_token.strip())
        if use_named:
            valid_named = validate_public_https_origin(named_origin) if named_origin.strip() else ""
            argv = [cf_bin, "tunnel", "--no-autoupdate", "run"]
            env = {**os.environ, "TUNNEL_TOKEN": tunnel_token.strip()}
        else:
            valid_named = ""
            argv = [cf_bin, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{local_port}"]
            env = dict(os.environ)

        ready = threading.Event()
        with self._lock:
            self._status = "starting"
            self._live_url = valid_named or None
            self._error = None
            try:
                proc = subprocess.Popen(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    env=env,
                    start_new_session=True,
                )
            except OSError as error:
                self._status = "error"
                self._error = f"无法启动 cloudflared：{error}"
                raise RuntimeError(self._error) from error
            self._proc = proc

        def _pump() -> None:
            assert proc.stdout is not None
            try:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not use_named:
                        match = _QUICK_URL_RE.search(line)
                        if match:
                            try:
                                found_url = validate_public_https_origin(match.group(0))
                            except ValueError:
                                continue
                            with self._lock:
                                self._live_url = found_url
                                self._status = "running"
                            ready.set()
                    elif "Registered tunnel connection" in line or "Connected to" in line:
                        with self._lock:
                            self._status = "running"
                        ready.set()
            except OSError:
                pass
            finally:
                ready.set()

        reader = threading.Thread(target=_pump, name="vorto-cloudflared", daemon=True)
        reader.start()
        with self._lock:
            self._reader = reader

        deadline = time.monotonic() + max(1.0, float(startup_timeout))
        while time.monotonic() < deadline:
            if ready.wait(timeout=0.25):
                break
            if proc.poll() is not None:
                break

        with self._lock:
            if proc.poll() is not None:
                code = proc.returncode
                self._proc = None
                self._status = "error"
                self._live_url = None
                self._error = f"cloudflared 启动失败（退出码 {code}），请检查网络或隧道令牌"
                raise RuntimeError(self._error)
            if use_named:
                self._status = "running"
                self._live_url = valid_named or None
            elif not self._live_url:
                self.stop()
                self._status = "error"
                self._error = "等待 Cloudflare Quick Tunnel 分配公网 HTTPS 地址超时，请检查网络连接"
                raise RuntimeError(self._error)
            return self.status()

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._status = "stopped"
            self._live_url = None
            self._error = None
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                    proc.wait(timeout=2.0)


_RUNNERS: Dict[str, ManagedTunnelRunner] = {}


def tunnel_runner(root: str) -> ManagedTunnelRunner:
    key = str(Path(root).resolve())
    with _RUNNER_LOCK:
        runner = _RUNNERS.get(key)
        if runner is None:
            runner = ManagedTunnelRunner(key)
            _RUNNERS[key] = runner
        return runner


def stop_all_tunnels() -> None:
    with _RUNNER_LOCK:
        runners = list(_RUNNERS.values())
    for runner in runners:
        with contextlib.suppress(Exception):
            runner.stop()


def active_public_origin(root: str) -> str:
    """返回当前生效的远程访问公网 HTTPS origin（活跃托管隧道优先，其次持久化配置；未开启返回空串）。"""
    key = str(Path(root).resolve())
    with _RUNNER_LOCK:
        runner = _RUNNERS.get(key)
    if runner is not None:
        st = runner.status()
        if st.get("running") and st.get("url"):
            return str(st["url"])
    cfg = RemoteAccessStore(root).read()
    if cfg.get("mode") in {"custom", "tailscale", "cloudflare"} and cfg.get("public_origin"):
        return str(cfg["public_origin"])
    return ""
