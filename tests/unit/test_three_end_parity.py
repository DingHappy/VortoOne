"""端间 parity 契约——把"各端一致"从口头约定变成会红的测试。

三端漂移曾犯两次：#115（native_default 没接上，只 TUI 读 env）、#117（TUI dev_parallel 漏传
test_cmd → 集成校验静默退化成假绿）。TUI（2026-10-17）与无头 CLI（`vc agent`，ADR-015 W3；
内核 kind="cli" 于 2026-12-04 删除）都已退役，现存的交互端是 Desktop/App（web）与 IM。

下面的白名单把"当前已知的端间差异"逐条登记 + 注明理由：说得出理由 = 有意设计。
"""

from types import SimpleNamespace

from src.gateway.turn_bindings import TurnBindings


# ------------------------------------------------------------ 各端 agent 构造器
def _web_agent():
    from src.web.routers.realtime import _new_agent   # 用 os.getcwd() 作 cwd，调用方须先 chdir
    return _new_agent()


def _im_agent(tmp_path):
    from src.im.bridge import IMBridge
    stub = SimpleNamespace(workspace_scope="project", repo_root=str(tmp_path), _llm=None,
                           _bindings=TurnBindings(session="im"),
                           _restore_session=lambda agent: None)
    return IMBridge._build_agent(stub)


def _names(agent):
    return set(agent.tools)


# ------------------------------------------------------------ 已登记的端间差异白名单
#
# Web 相对 IM 多出的制品工具（with_artifacts=True）——有意。
WEB_ONLY_ARTIFACTS = {"publish_artifact", "list_artifacts", "delete_artifact"}


# ------------------------------------------------------------ 契约 A：工具集冻结
def test_contract_A_im_subset_of_web_registered_differences(monkeypatch, tmp_path):
    """IM ⊂ Web，差异精确为制品工具。"""
    monkeypatch.chdir(tmp_path)
    im, web = _names(_im_agent(tmp_path)), _names(_web_agent())
    assert im <= web, f"IM 有 Web 没有的工具（不该）：{im - web}"
    assert web - im == WEB_ONLY_ARTIFACTS, f"IM/Web 差异漂移：{web - im}"


# ------------------------------------------------------------ 契约 C：native 开关各端一致
def test_contract_C_native_default_honored_by_every_end(monkeypatch, tmp_path):
    """VORTOONE_NATIVE_TOOLS 必须被 Web 与 IM 遵从（#115：此前只 TUI 读，其它端硬写 False）。"""
    monkeypatch.chdir(tmp_path)

    monkeypatch.setenv("VORTOONE_NATIVE_TOOLS", "1")
    assert _im_agent(tmp_path)._native is True
    assert _web_agent()._native is True

    monkeypatch.setenv("VORTOONE_NATIVE_TOOLS", "0")
    assert _im_agent(tmp_path)._native is False
    assert _web_agent()._native is False


# ------------------------------------------------------------ 契约 E：各端装配出自同一工厂（PR-2 · D1）
def test_contract_E_all_shells_delegate_to_gateway_factory(monkeypatch, tmp_path):
    """Web/IM 的装配薄壳必须都路由到 gateway.agent_session.build_session（各自 kind 正确）。

    这是"装配单一事实源"的守门：谁在某端重新手写装配串（漂移温床），这里就红。
    """
    import src.gateway.agent_session as fac
    monkeypatch.chdir(tmp_path)

    calls = []
    real = fac.build_session

    def spy(repo_root, **kw):
        calls.append(kw.get("kind"))
        return real(repo_root, **kw)

    monkeypatch.setattr(fac, "build_session", spy)

    _web_agent()
    _im_agent(tmp_path)

    assert calls == ["web", "im"], f"各端装配没有全走工厂（或 kind 错了）: {calls}"


def test_retired_cli_kind_is_rejected(tmp_path):
    import pytest

    from src.gateway.agent_session import build_session
    with pytest.raises(ValueError, match="未知装配端"):
        build_session(str(tmp_path), kind="cli")
