"""Bounded, repository-relative import hints. Never load or evaluate source modules."""
from __future__ import annotations

import ast
import posixpath
import re
from pathlib import PurePosixPath

_MAX_BYTES = 96 * 1024
_JS_EXTENSIONS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".mts"}


def _python(target, caller, text):
    module = target.with_suffix("").parts
    if module[-1] == "__init__":
        module = module[:-1]
    if not module or not all(part.isidentifier() for part in module):
        return
    package = caller.parent.parts
    tree = ast.parse(text)
    nodes = (node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)))
    for node in sorted(nodes, key=lambda n: (n.lineno, n.col_offset)):
        if isinstance(node, ast.Import):
            if any(tuple(alias.name.split(".")) == module for alias in node.names):
                yield node.lineno, module[-1]
            continue
        if node.level > len(package):
            continue
        base = package[:len(package) + 1 - node.level] if node.level else ()
        if node.module:
            base += tuple(node.module.split("."))
        for alias in node.names:
            if alias.name != "*" and (base == module or base + (alias.name,) == module):
                yield node.lineno, alias.name


# Only scan the leading static import block. Stop at code, including templates,
# instead of guessing whether a later line is inside a string or a comment.
_JS_TRIVIA = re.compile(r"""\s+|//[^\r\n]*|/\*.*?\*/|['"]use (?:strict|client|server)['"];?""", re.S)
_JS_IMPORT = re.compile(
    r"""import\b\s*(?:type\s+)?(?:(?:(?P<default>[\w$]+)\s*,\s*)?"""
    r"""(?P<bindings>[\w$]+|\*\s+as\s+[\w$]+|\{[\w$\s,]*\})"""
    r"""\s*from\s*)?(?P<quote>['"])(?P<path>[^'"\r\n\\]+)(?P=quote)[ \t]*;?"""
)


def _javascript(target, caller, text):
    pos, line = 0, 1
    while pos < len(text):
        token = _JS_TRIVIA.match(text, pos) or _JS_IMPORT.match(text, pos)
        if not token:
            return
        start = line
        line += text.count("\n", pos, token.end())
        pos = token.end()
        if token.re is _JS_TRIVIA or not token["bindings"] or not token["path"].startswith(("./", "../")):
            continue
        path = posixpath.normpath(posixpath.join(str(caller.parent), token["path"]))
        if path not in (str(target), str(target.with_suffix(""))):
            continue
        bindings = token["bindings"]
        if token["default"] or not bindings.startswith("{"):
            yield start, target.stem
        if not bindings.startswith("{"):
            continue
        for item in bindings[1:-1].split(","):
            match = re.fullmatch(r"(?:type\s+)?([\w$]+)(?:\s+as\s+[\w$]+)?", item.strip())
            if match:
                yield start, match[1]


def imported_names(target: str, caller: str, text: str) -> list[tuple[int, str]]:
    """Return at most six (import statement line, original symbol or module) hints."""
    if len(text) > _MAX_BYTES or "import" not in text:
        return []
    source, dest = PurePosixPath(caller), PurePosixPath(target)
    if source == dest or any(path.is_absolute() or ".." in path.parts for path in (source, dest)):
        return []
    if source.suffix == dest.suffix == ".py":
        scan = _python
    elif source.suffix in _JS_EXTENSIONS and dest.suffix in _JS_EXTENSIONS:
        scan = _javascript
    else:
        return []
    result = []
    try:
        if len(text.encode("utf-8")) > _MAX_BYTES:
            return []
        for item in scan(dest, source, text):
            if len(item[1]) <= 128 and item not in result:
                result.append(item)
            if len(result) == 6:
                break
    except (SyntaxError, ValueError, RecursionError):
        return []
    return result
