"""所有者判断只许减少（ADR-039 决定 3）。

服务端问「能不能做」应该问权限项：``app_members.may(root, who, "<权限项>")``。直接判断所有者的写法
（``.is_owner``、所有者证明、``owner_connection()``、``kind == "owner"``）按「文件::函数」记在
``owner_checks_baseline.json`` 里，只许减少、不许新增。这条测试只管「别再新增」；迁好的接口是否真的放行、拒绝，
由各自的行为测试证明。

新增一处时先看 docs/MULTI_ADMIN_INVENTORY.md 的分类：A 类（管理动作）改用 may()；确实属于 B（认证强度）、
C（所有者发起才放行）、D（资源的主人）、E（身份分流）、V（所有者看得到全部）的，在 PR 里写明属于哪一类，再更新基准：

    python tests/unit/test_owner_checks_ratchet.py --update
"""
from __future__ import annotations

import ast
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Dict

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
BASELINE = Path(__file__).with_name("owner_checks_baseline.json")
PROOFS = frozenset({"owner_proof", "has_computer_owner_proof", "has_local_owner_browser_session",
                    "_require_owner_proof"})
UPDATE = "python tests/unit/test_owner_checks_ratchet.py --update"


def _called(node: ast.Call) -> str:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _is_owner_literal(node: ast.AST) -> bool:
    return (isinstance(node, ast.Constant) and node.value == "owner") or (
        isinstance(node, ast.Name) and node.id == "OWNER")


def _kind(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute) and node.attr == "is_owner":
        return "is_owner"
    if isinstance(node, ast.Call):
        name = _called(node)
        if name in PROOFS:
            return "proof"
        if name == "owner_connection":
            return "owner_connection"
    if isinstance(node, ast.Compare) and len(node.comparators) == 1:
        left, right = node.left, node.comparators[0]
        for side, other in ((left, right), (right, left)):
            if isinstance(side, ast.Attribute) and side.attr in {"kind", "role"} and _is_owner_literal(other):
                return "owner_compare"
    return None


def scan(src: Path = SRC) -> Dict[str, Dict[str, int]]:
    """{"src/…/file.py::函数限定名": {种类: 次数}}。不记行号，挪动代码不会让基准变化。"""
    found: Dict[str, Counter] = {}
    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src.parent).as_posix()

        def visit(node: ast.AST, chain: tuple) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                chain = chain + (node.name,)
            kind = _kind(node)
            if kind:
                found.setdefault(f"{rel}::{'.'.join(chain) or '<module>'}", Counter())[kind] += 1
            for child in ast.iter_child_nodes(node):
                visit(child, chain)

        visit(ast.parse(path.read_text(encoding="utf-8")), ())
    return {key: dict(sorted(counts.items())) for key, counts in sorted(found.items())}


def _baseline() -> Dict[str, Dict[str, int]]:
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def test_no_new_owner_checks():
    baseline, now = _baseline(), scan()
    grown = [f"{key} {kind}: {count}（基准 {baseline.get(key, {}).get(kind, 0)}）"
             for key, counts in now.items() for kind, count in counts.items()
             if count > baseline.get(key, {}).get(kind, 0)]
    assert not grown, (
        "新增了直接判断所有者的写法。管理动作请改用 app_members.may(root, who, \"<权限项>\")；"
        "确属 B/C/D/E/V 类的，在 PR 里写明类别后运行 " + UPDATE + "（分类见 docs/MULTI_ADMIN_INVENTORY.md）：\n"
        + "\n".join(grown))


def test_the_baseline_only_shrinks_and_stays_tight():
    """删掉或改掉的判断要从基准里去掉，否则以后能悄悄加回来。"""
    baseline, now = _baseline(), scan()
    loose = [f"{key} {kind}: 基准 {count}，现在 {now.get(key, {}).get(kind, 0)}"
             for key, counts in baseline.items() for kind, count in counts.items()
             if count > now.get(key, {}).get(kind, 0)]
    assert not loose, "所有者判断减少了，请运行 " + UPDATE + " 收紧基准：\n" + "\n".join(loose)


def test_items_asked_through_may_are_no_longer_marked_not_enforced():
    """接口改成用 may() 问某个权限项后，界面就不该再把它标成「尚未生效」。"""
    from src.web.app_members import NOT_ENFORCED
    asked = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and _called(node) == "may" and len(node.args) >= 3:
                item = node.args[2]
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    asked.add(item.value)
    stale = sorted(asked & NOT_ENFORCED)
    assert not stale, f"这些权限项已经有接口按它放行，请从 app_members.NOT_ENFORCED 里删掉：{stale}"


def test_the_scan_sees_every_kind_of_owner_check(tmp_path):
    """扫描本身要认得出四种写法，否则基准形同虚设。"""
    pkg = tmp_path / "src"
    pkg.mkdir()
    (pkg / "sample.py").write_text(
        "def route(who, request):\n"
        "    if not who.is_owner or not owner_proof(request):\n"
        "        return 403\n"
        "    if views.owner_connection() and who.kind == 'owner':\n"
        "        return 1\n"
        "class Box:\n"
        "    def check(self, p):\n"
        "        return p.role == OWNER\n",
        encoding="utf-8")
    assert scan(pkg) == {
        "src/sample.py::route": {"is_owner": 1, "owner_compare": 1, "owner_connection": 1, "proof": 1},
        "src/sample.py::Box.check": {"owner_compare": 1},
    }


if __name__ == "__main__":
    if sys.argv[1:] != ["--update"]:
        sys.exit("用法：" + UPDATE)
    BASELINE.write_text(json.dumps(scan(), ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"已写入 {BASELINE.relative_to(REPO)}")
