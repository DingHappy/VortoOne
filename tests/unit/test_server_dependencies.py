"""服务器安装包（install.sh 与 Docker 都只装 ``llm,mcp`` 两组）直接声明了服务端加密要用的第三方包。

凭据加密存储（utils/secret_box）和异地备份加密（utils/backup_crypto）用的 ``cryptography`` 原来只列在
``mobile`` 组里，靠 mcp → PyJWT[crypto] 间接装上；那条链一断，配了主密钥的服务存凭据就会失败。
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

if sys.version_info >= (3, 11):
    import tomllib
else:                                           # CI 也跑 3.10；tomli 是 3.10 上的核心依赖
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[2]
SERVER_EXTRAS = ("llm", "mcp")


def _name(requirement: str) -> str:
    return re.split(r"[\s\[<>=!~;]", requirement.strip(), maxsplit=1)[0].lower().replace("_", "-")


def _server_requirements() -> set[str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names = {_name(item) for item in project["dependencies"]}
    for extra in SERVER_EXTRAS:
        names |= {_name(item) for item in project["optional-dependencies"][extra]}
    return names


def _third_party_imports(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return {name for name in found if name not in sys.stdlib_module_names and name not in ("src", "__future__")}


def test_the_install_scripts_use_the_extras_this_test_checks():
    assert re.search(r"\bEXTRAS=llm,mcp\b", (ROOT / "deploy/install.sh").read_text())
    assert ".whl[llm,mcp]" in (ROOT / "deploy/Dockerfile").read_text()


@pytest.mark.parametrize("module", ["src/utils/secret_box.py", "src/utils/backup_crypto.py"])
def test_server_side_encryption_needs_only_declared_packages(module):
    imports = _third_party_imports(ROOT / module)
    assert imports, "这个模块应当用到第三方加密库"
    missing = {name for name in imports if name.lower().replace("_", "-") not in _server_requirements()}
    assert not missing, f"{module} 用到 {sorted(missing)}，但服务器安装包没有直接声明它"
