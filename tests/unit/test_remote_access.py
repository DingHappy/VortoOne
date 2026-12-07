"""个人 Mac / NAT 远程访问（P1 #5）存储、托管隧道与 Owner 接口测试。"""
from __future__ import annotations

import io
import json
import os
import stat
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from src.gateway.platform_client import PlatformBindingStore, ThinPlatformClient
from src.gateway.remote_access import (
    ManagedTunnelRunner,
    RemoteAccessStore,
    active_public_origin,
    stop_all_tunnels,
    validate_public_https_origin,
)
from src.workflow.home_identity import ensure_home_identity


def test_validate_public_https_origin_strict_guards():
    assert validate_public_https_origin("https://home.vortotech.com/") == "https://home.vortotech.com"
    assert validate_public_https_origin("https://my-mac.tail1234.ts.net") == "https://my-mac.tail1234.ts.net"
    assert validate_public_https_origin("https://home.example.com:8443") == "https://home.example.com:8443"

    for bad in (
        "",
        "http://home.example.com",
        "https://localhost:8443",
        "https://127.0.0.1:8443",
        "https://192.168.1.20:8443",
        "https://my-mac.local",
        "https://user:pass@home.example.com",
        "https://home.example.com/path",
        "https://home.example.com?a=1",
    ):
        with pytest.raises(ValueError):
            validate_public_https_origin(bad)


def test_remote_access_store_permissions_and_token_secrecy(tmp_path):
    store = RemoteAccessStore(str(tmp_path))
    assert store.read()["mode"] == "off"
    assert active_public_origin(str(tmp_path)) == ""

    saved = store.save(
        mode="cloudflare",
        public_origin="https://home.vortotech.com",
        cloudflare_token="eyJ_super_secret_tunnel_token_value",
    )
    assert saved["mode"] == "cloudflare"
    assert saved["public_origin"] == "https://home.vortotech.com"
    assert saved["has_cloudflare_token"] is True
    assert "eyJ_super_secret" not in json.dumps(saved)
    assert stat.S_IMODE(os.stat(store._path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(store._token_path).st_mode) == 0o600
    assert store.read_cloudflare_token() == "eyJ_super_secret_tunnel_token_value"
    assert active_public_origin(str(tmp_path)) == "https://home.vortotech.com"

    cleared = store.save(mode="off", clear_cloudflare_token=True)
    assert cleared["has_cloudflare_token"] is False
    assert store.read_cloudflare_token() == ""
    assert active_public_origin(str(tmp_path)) == ""


def test_managed_tunnel_quick_and_named_security_invariants(tmp_path, monkeypatch):
    monkeypatch.setattr("src.gateway.remote_access.shutil.which", lambda name: "/opt/homebrew/bin/cloudflared" if name == "cloudflared" else None)

    spawned: list[dict] = []

    class FakeProc:
        def __init__(self, argv, env, lines):
            self.argv = argv
            self.env = env
            self.stdout = io.StringIO("\n".join(lines) + "\n")
            self.returncode = None
            self.terminated = False

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = 0

        def wait(self, timeout=None):
            self.returncode = 0
            return 0

        def kill(self):
            self.returncode = -9

    # 1. Quick Tunnel：严格只指向 127.0.0.1:<port>，自动解析 trycloudflare.com URL
    def fake_popen_quick(argv, **kwargs):
        proc = FakeProc(
            argv,
            kwargs.get("env") or {},
            [
                "INF Requesting new quick Tunnel on trycloudflare.com...",
                "INF |  https://quiet-river-42.trycloudflare.com  |",
            ],
        )
        spawned.append({"argv": argv, "env": kwargs.get("env") or {}, "proc": proc})
        return proc

    monkeypatch.setattr("src.gateway.remote_access.subprocess.Popen", fake_popen_quick)
    runner = ManagedTunnelRunner(str(tmp_path))
    st = runner.start_cloudflare(local_port=18080, startup_timeout=3.0)
    assert st["running"] is True
    assert st["status"] == "running"
    assert st["url"] == "https://quiet-river-42.trycloudflare.com"
    assert spawned[-1]["argv"] == ["/opt/homebrew/bin/cloudflared", "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:18080"]
    runner.stop()
    assert spawned[-1]["proc"].terminated is True

    # 2. Named Tunnel：令牌只能经环境变量传入，绝不出现在命令行参数
    def fake_popen_named(argv, **kwargs):
        proc = FakeProc(argv, kwargs.get("env") or {}, ["INF Registered tunnel connection connIndex=0"])
        spawned.append({"argv": argv, "env": kwargs.get("env") or {}, "proc": proc})
        return proc

    monkeypatch.setattr("src.gateway.remote_access.subprocess.Popen", fake_popen_named)
    secret_tok = "eyJ_named_tunnel_secret_token_999"
    st2 = runner.start_cloudflare(
        local_port=18080,
        tunnel_token=secret_tok,
        named_origin="https://mac.vortotech.com",
        startup_timeout=3.0,
    )
    assert st2["running"] is True
    assert st2["url"] == "https://mac.vortotech.com"
    assert all(secret_tok not in part for part in spawned[-1]["argv"])
    assert spawned[-1]["env"].get("TUNNEL_TOKEN") == secret_tok
    runner.stop()


def test_remote_access_owner_api_updates_platform_and_phone_sign_in(tmp_path, monkeypatch):
    from src.web import app_views as views
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-remote-test-token")
    monkeypatch.delenv("VORTOONE_PUBLIC_URL", raising=False)
    monkeypatch.delenv("VORTOONE_MOBILE_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(
        "src.gateway.remote_access.detect_remote_tools",
        lambda probe_tailscale=True: {
            "cloudflared": True,
            "tailscale": True,
            "tailscaleOrigin": "https://studio-mac.tail1234.ts.net",
        },
    )

    home_id = ensure_home_identity(str(tmp_path))["home_instance_id"]
    org_id = views.home_id(str(tmp_path))
    PlatformBindingStore(str(tmp_path)).save(
        base_url="https://account.vortotech.com",
        home_id=home_id,
        home_token="vth_remote_access_test_secret",
        endpoint="https://old.vortotech.com",
        name="Studio Mac",
    )

    captured: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        captured.append((request.method, request.url.path, body))
        return httpx.Response(200, json={"ok": True})

    plat = ThinPlatformClient(
        base_url="https://account.vortotech.com",
        home_token="vth_remote_access_test_secret",
        transport=httpx.MockTransport(handler),
    )
    monkeypatch.setattr("src.gateway.platform_client.platform_client_from_root", lambda _root: plat)

    client = TestClient(app)
    owner_h = {"Authorization": "Bearer owner-remote-test-token", "Origin": "http://testserver"}

    # 未认证请求被拒
    assert client.get(f"/api/app/organizations/{org_id}/remote-access").status_code == 401

    # Owner 可查询状态与本机工具
    r0 = client.get(f"/api/app/organizations/{org_id}/remote-access", headers=owner_h)
    assert r0.status_code == 200, r0.text
    assert r0.json()["mode"] == "off"
    assert r0.json()["tools"]["tailscaleOrigin"] == "https://studio-mac.tail1234.ts.net"

    # 跨源 PUT 被拒
    cross = client.put(
        f"/api/app/organizations/{org_id}/remote-access",
        headers={"Authorization": "Bearer owner-remote-test-token", "Origin": "https://evil.example"},
        json={"mode": "tailscale", "publicOrigin": "https://studio-mac.tail1234.ts.net"},
    )
    assert cross.status_code == 403

    # 非法 HTTP 地址被拒
    bad = client.put(
        f"/api/app/organizations/{org_id}/remote-access",
        headers=owner_h,
        json={"mode": "custom", "publicOrigin": "http://127.0.0.1:8080"},
    )
    assert bad.status_code == 400

    # Owner 保存 Tailscale Funnel HTTPS 地址 -> 立刻更新持久化绑定、触发心跳上报，并让 phone-sign-in 返回新公网地址
    ok = client.put(
        f"/api/app/organizations/{org_id}/remote-access",
        headers=owner_h,
        json={"mode": "tailscale", "publicOrigin": "https://studio-mac.tail1234.ts.net"},
    )
    assert ok.status_code == 200, ok.text
    data = ok.json()
    assert data["mode"] == "tailscale"
    assert data["effectiveOrigin"] == "https://studio-mac.tail1234.ts.net"
    assert PlatformBindingStore(str(tmp_path)).read()["endpoint"] == "https://studio-mac.tail1234.ts.net"
    hb = [b for m, p, b in captured if m == "POST" and p == f"/v1/homes/{home_id}/heartbeat"]
    assert len(hb) == 1 and hb[0]["endpoint"] == "https://studio-mac.tail1234.ts.net"

    # 「在手机上打开」立刻使用新的远程 HTTPS 地址而非 http://testserver / 127.0.0.1
    phone = client.post("/api/app/phone-sign-in", headers=owner_h, json={})
    assert phone.status_code == 200, phone.text
    assert phone.json()["server"] == "https://studio-mac.tail1234.ts.net"

    # 关闭远程访问
    off = client.put(
        f"/api/app/organizations/{org_id}/remote-access",
        headers=owner_h,
        json={"mode": "off"},
    )
    assert off.status_code == 200 and off.json()["mode"] == "off"
    assert off.json()["effectiveOrigin"] is None
    stop_all_tunnels()
    assert SimpleNamespace(ok=True).ok
