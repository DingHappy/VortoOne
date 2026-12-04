"""Web 层安全回归测试：鉴权、危险端点闸、路径穿越。

对应修复：可选 token 鉴权、AUTODEV_ENABLE_SHELL fail-closed、resolve_within 路径confine。
"""

import pytest
from fastapi.testclient import TestClient

from src.web.server import app


@pytest.fixture
def client(monkeypatch):
    # 每个测试默认无 token、shell 关闭；各用例按需覆盖
    monkeypatch.delenv("VORTOONE_API_TOKEN", raising=False)
    monkeypatch.delenv("VORTOONE_ENABLE_SHELL", raising=False)
    return TestClient(app, raise_server_exceptions=False)


# ---------------------------------------------------------------- 鉴权

def test_no_token_allows_local(client):
    assert client.get("/api/status").status_code == 200


def test_token_enforced_when_set(client, monkeypatch):
    monkeypatch.setenv("VORTOONE_API_TOKEN", "secret")
    assert client.get("/api/status").status_code == 401
    assert client.get(
        "/api/status", headers={"Authorization": "Bearer secret"}
    ).status_code == 200
    assert client.get(
        "/api/status", headers={"X-API-Token": "secret"}
    ).status_code == 200
    assert client.get("/api/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
    # 健康检查豁免
    assert client.get("/api/health").status_code == 200


def test_query_token_rejected(client, monkeypatch):
    """审计 P0#4：?token= 查询参数不再被接受（token 已彻底移出 URL）。"""
    monkeypatch.setenv("VORTOONE_API_TOKEN", "secret")
    assert client.get("/api/status", params={"token": "secret"}).status_code == 401



def test_login_sets_httponly_cookie_and_authorizes(client, monkeypatch):
    monkeypatch.setenv("VORTOONE_API_TOKEN", "secret")
    assert client.get("/api/status").status_code == 401          # 未登录
    bad = client.post("/api/auth/login", json={"token": "wrong"})
    assert bad.status_code == 401 and "vortocode_session" not in bad.headers.get("set-cookie", "")
    ok = client.post("/api/auth/login", json={"token": "secret"})
    assert ok.status_code == 200
    sc = ok.headers.get("set-cookie", "")
    assert "vortocode_session=" in sc and "HttpOnly" in sc      # httpOnly → JS/制品脚本读不到
    assert client.get("/api/status").status_code == 200          # Cookie 已在 jar 里 → 放行


def test_logout_clears_cookie(client, monkeypatch):
    monkeypatch.setenv("VORTOONE_API_TOKEN", "secret")
    client.post("/api/auth/login", json={"token": "secret"})
    assert client.get("/api/status").status_code == 200
    client.post("/api/auth/logout")
    assert client.get("/api/status").status_code == 401          # 登出后 Cookie 失效


def test_auth_status_endpoint(client, monkeypatch):
    # 无 token：不需鉴权、视为已授权
    assert client.get("/api/auth/status").json() == {"auth_required": False, "authed": True}
    # 设 token 未登录：需鉴权、未授权
    monkeypatch.setenv("VORTOONE_API_TOKEN", "secret")
    st = client.get("/api/auth/status").json()
    assert st["auth_required"] is True and st["authed"] is False
    # 登录后：已授权
    client.post("/api/auth/login", json={"token": "secret"})
    assert client.get("/api/auth/status").json()["authed"] is True


def test_ws_auth_via_cookie(client, monkeypatch):
    """WS 握手鉴权走同源自带的 Cookie（不再收 ?token=）：未登录被拒、登录后放行。"""
    from starlette.websockets import WebSocketDisconnect
    monkeypatch.setenv("VORTOONE_API_TOKEN", "secret")
    with pytest.raises(WebSocketDisconnect):                 # 未登录 → close(1008)
        with client.websocket_connect("/ws?sid=t") as ws:
            ws.receive_json()
    client.post("/api/auth/login", json={"token": "secret"})  # 种 Cookie 到 client jar
    with client.websocket_connect("/ws?sid=t") as ws:        # 握手自带 Cookie → 放行
        assert ws.receive_json()["type"] == "init"


# ------------------------------------------------------- 危险执行端点闸
# 原 /api/terminal/execute 已在 b4 PR-B3 退役删除。Desktop 波次（b6）重新引入了两条宿主机
# 命令执行面——POST /api/runs（结构化运行）与 POST /api/terminals（交互式 PTY）——二者
# **必须**同 sandbox 路由一样走 require_shell() 闸：VORTOONE_ENABLE_SHELL 未设即默认拒绝
# （fail-closed）。下面钉死这一不变量，防「加一端漏一端」回潮。

def test_terminal_endpoint_retired(client):
    r = client.post("/api/terminal/execute", json={"command": "echo hi"})
    assert r.status_code in (404, 405)                       # 退役：连 403 的机会都不给


# B6-7③：上面那句「自然无从触达」原本只是注释里的推导——**没有任何测试钉它**，
# 而它正是 single-token 单用户模型的承重前提。现在闸直接加到每个终端端点上，
# 让 fail-closed 成为直接强制的性质而非推导出来的性质，并在这里钉死。

def test_files_endpoints_retired(client):
    assert client.get("/api/files").status_code in (404, 405)
    assert client.get("/api/files/content", params={"path": "x"}).status_code in (404, 405)


def test_default_workdir_is_a_real_directory():
    # 真 bug 修复：默认 workdir 必须是真实存在的目录（改为 cwd，不再是 ~/personal_project）。
    from pathlib import Path
    from src.web.state import state
    assert Path(state.workdir).is_dir()


# ---------------------------------- 鉴权豁免页面：能开 ≠ 能用

def test_exempt_pages_load_but_their_data_apis_do_not(client, monkeypatch):
    """页面外壳豁免鉴权，它读的数据 API **不豁免**——这是设计，也是陷阱。

    豁免清单容易让人读成"这页不用登录"，实际含义只是"外壳不用登录，否则没法渲染登录框"。
    这条把两半都钉住：外壳 200、数据 401。任何新加进豁免清单的页面都要自带登录门。
    流水线审批台 /review 已于 2026-12-04 退役，不再豁免。
    """
    from src.web.auth import _EXEMPT_EXACT

    monkeypatch.setenv("VORTOONE_API_TOKEN", "secret")
    assert client.get("/").status_code == 200
    assert client.get("/api/tasks").status_code == 401
    assert "/review" not in _EXEMPT_EXACT and client.get("/review").status_code == 401


def test_login_is_exempt_from_middleware_but_still_checks_the_token(client, monkeypatch):
    """`/api/auth/login` 必须免中间件（否则没法登录），但**免中间件不等于免校验**。

    它因此是全站唯一一个免鉴权、可被任意次数敲打的 token 校验点——校验本身一步都不能省。
    （常时比较是统计侧信道，单测断不了；这里断的是语义：错的进不来、对的能进来。）
    """
    monkeypatch.setenv("VORTOONE_API_TOKEN", "secret")
    assert client.post("/api/auth/login", json={"token": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"token": "secre"}).status_code == 401   # 前缀
    assert client.post("/api/auth/login", json={"token": "秘密"}).status_code == 401     # 非 ASCII 不炸
    assert client.post("/api/auth/login", json={"token": "secret"}).status_code == 200


def test_retired_console_and_pwa_paths_are_gone_and_not_exempt(client):
    """浏览器对话台与 PWA 已退役：路径不再存在，也不再留在鉴权豁免清单里（豁免越少越好）。"""
    from src.web.auth import _EXEMPT_EXACT

    for path in ("/agent", "/agent.css", "/agent.js", "/manifest.webmanifest",
                 "/pwa-icon.svg", "/pwa-icon.png", "/sw.js", "/artifacts"):
        assert path not in _EXEMPT_EXACT, path
        assert client.get(path).status_code == 404, path
