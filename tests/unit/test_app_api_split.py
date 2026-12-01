"""src/web/routers/app_api/ 按领域拆分后的结构守门单测（星形 DAG、无领域间互相导入、对外契约完整）。"""
from __future__ import annotations

import ast
from pathlib import Path

from src.web.routers import app_api

DOMAINS = (
    "auth",
    "workspace",
    "chat",
    "approvals",
    "knowledge",
    "missions",
    "resources",
    "agents",
    "realtime",
)


def test_app_api_is_domain_split_package_with_zero_cross_domain_imports():
    pkg_dir = Path(app_api.__file__).resolve().parent
    assert (pkg_dir / "__init__.py").is_file()
    assert (pkg_dir / "_common.py").is_file()

    domain_set = set(DOMAINS)
    for name in DOMAINS:
        mod_path = pkg_dir / f"{name}.py"
        assert mod_path.is_file(), f"缺少领域路由模块 {name}.py"
        tree = ast.parse(mod_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
                assert node.module not in domain_set, f"{name}.py 不应直接依赖同级领域模块 {node.module}.py"
            elif isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None:
                for alias in node.names:
                    assert alias.name not in domain_set, f"{name}.py 不应直接导入同级领域模块 {alias.name}"


def test_app_api_facade_preserves_public_and_hook_exports():
    for attr in (
        "router",
        "install_error_handler",
        "API_CONTRACT",
        "MIN_API",
        "_ORG",
        "_EMPTY",
        "_HANDOVERS",
        "_MAX_VOICE_BODY",
        "_MAX_WIKI_IMPORT_BYTES",
        "_error",
        "_origin",
        "_root",
        "_who",
        "_call_channel_agents",
        "_dispatch_ready",
        "existing_bridge",
        "main_chat_bridge",
        "views",
    ):
        assert hasattr(app_api, attr), f"app_api 门面缺少导出 {attr}"
